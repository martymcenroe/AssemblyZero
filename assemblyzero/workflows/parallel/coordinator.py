"""Parallel workflow coordinator with graceful shutdown and progress tracking."""

from __future__ import annotations

import logging
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from assemblyzero.core.alert import alert_operator
from assemblyzero.core.errors import APIError, classify_agy_error

logger = logging.getLogger(__name__)

# Cooldown for a credential whose rate-limit error names no retry_after (#2960).
DEFAULT_RATE_LIMIT_BACKOFF_SECONDS = 60.0

_SHUTDOWN_SIGNALS = (signal.SIGINT, signal.SIGTERM)


def rate_limit_backoff(exc: BaseException) -> float | None:
    """Seconds to cool a credential down for after ``exc``, or None (#2960).

    The worker's own error decides. An ``APIError`` is read as raised; any
    other exception is read through ``classify_agy_error``, the way a Gemini
    failure's text is classified everywhere else. A 429 cools the credential
    for the error's ``retry_after`` when it gives one, else for
    ``DEFAULT_RATE_LIMIT_BACKOFF_SECONDS``. Nothing here reads the environment.
    """
    classified = exc if isinstance(exc, APIError) else classify_agy_error(exc)
    if classified.status_code != 429:
        return None
    if classified.retry_after is not None and classified.retry_after > 0:
        return float(classified.retry_after)
    return DEFAULT_RATE_LIMIT_BACKOFF_SECONDS


@dataclass
class WorkflowResult:
    """Result from a single workflow execution."""

    item_id: str
    success: bool
    error: str | None = None
    duration: float | None = None


@dataclass
class ProgressStats:
    """Progress statistics for parallel execution."""

    total: int
    completed: int = 0
    failed: int = 0
    success_count: int = 0


class ParallelInterruptedError(RuntimeError):
    """Raised when a parallel batch is stopped early by a shutdown signal."""

    def __init__(
        self,
        message: str,
        *,
        checkpoints: list[str],
        stats: ProgressStats,
        results: list[WorkflowResult],
    ) -> None:
        super().__init__(message)
        self.checkpoints = checkpoints
        self.stats = stats
        self.results = results


class ParallelCoordinator:
    """Coordinator for parallel workflow execution."""

    DEFAULT_PARALLELISM = 3
    MAX_PARALLELISM = 10

    def __init__(
        self,
        max_workers: int | None = None,
        credential_coordinator: Any | None = None,
    ):
        """Initialize coordinator.

        Args:
            max_workers: Maximum number of parallel workers (default: 3, max: 10)
            credential_coordinator: Optional credential coordinator for API key management
        """
        if max_workers is None:
            max_workers = self.DEFAULT_PARALLELISM

        if max_workers > self.MAX_PARALLELISM:
            print(
                f"Warning: Requested parallelism {max_workers} exceeds maximum "
                f"{self.MAX_PARALLELISM}, capping to {self.MAX_PARALLELISM}"
            )
            max_workers = self.MAX_PARALLELISM

        self.max_workers = max_workers
        self.credential_coordinator = credential_coordinator
        self._shutdown_event = threading.Event()
        self._checkpoints: list[str] = []
        self._lock = threading.Lock()
        # No signal handler is installed here: signal state belongs to the
        # process's owner, who opts in with signal_handlers() (#2961).

    @contextmanager
    def signal_handlers(self) -> Iterator[bool]:
        """Route SIGINT and SIGTERM to graceful shutdown inside a with-block (#2961).

        On enter, on the main thread, the previous handlers are saved with
        ``signal.getsignal`` and this coordinator's handler is installed; on
        exit, however the block ends, the saved handlers are put back. Off the
        main thread, or when a previous handler was not installed from Python
        and so cannot be put back, nothing is installed and the block runs
        without it: the reason goes to stderr and the log, and nothing raises.

        Yields:
            True when the handlers were installed, False when they were not.
        """
        if threading.current_thread() is not threading.main_thread():
            reason = "signal handlers are only installed from the main thread"
        else:
            previous = {sig: signal.getsignal(sig) for sig in _SHUTDOWN_SIGNALS}
            unrestorable = [sig for sig, handler in previous.items() if handler is None]
            if not unrestorable:
                for sig in _SHUTDOWN_SIGNALS:
                    signal.signal(sig, self._handle_shutdown_signal)
                try:
                    yield True
                finally:
                    for sig, handler in previous.items():
                        signal.signal(sig, handler)
                return
            reason = (
                f"signals {unrestorable} have a handler not installed from Python, "
                "which could not be restored"
            )
        msg = f"[COORDINATOR] Graceful-shutdown handlers not installed: {reason}"
        logger.warning(msg)
        print(f"WARNING: {msg}", file=sys.stderr)
        yield False

    def _handle_shutdown_signal(self, signum, frame):
        """Handle shutdown signals gracefully."""
        print(f"\n[COORDINATOR] Received signal {signum}, initiating graceful shutdown...")
        self._shutdown_event.set()

    def get_checkpoints(self) -> list[str]:
        """Get list of checkpointed items."""
        with self._lock:
            return self._checkpoints.copy()

    def _record_checkpoints(self, item_ids: list[str]) -> None:
        """Append unique checkpointed item IDs while preserving order."""
        with self._lock:
            existing = set(self._checkpoints)
            for item_id in item_ids:
                if item_id not in existing:
                    self._checkpoints.append(item_id)
                    existing.add(item_id)

    def execute_parallel(
        self,
        items: list[Any],
        worker_func: Callable[[Any, str | None], None],
        item_id_func: Callable[[Any], str],
        dry_run: bool = False,
    ) -> tuple[ProgressStats, list[WorkflowResult]]:
        """Execute workflows in parallel.

        Args:
            items: List of items to process
            worker_func: Function to execute for each item (takes item and credential)
            item_id_func: Function to extract item ID for logging
            dry_run: If True, only list items without executing

        Returns:
            Tuple of (ProgressStats, list[WorkflowResult])

        Raises:
            ParallelInterruptedError: If a shutdown signal interrupts submission
                or result collection before all items complete.
        """
        stats = ProgressStats(total=len(items))
        results: list[WorkflowResult] = []

        if dry_run:
            print(f"[COORDINATOR] Dry run mode - would process {len(items)} items:")
            for item in items:
                print(f"  - {item_id_func(item)}")
            return stats, results

        interrupted = False
        collected: set[Any] = set()

        # Execute in parallel
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {}

            for idx, item in enumerate(items):
                if self._shutdown_event.is_set():
                    unsubmitted = [item_id_func(rem) for rem in items[idx:]]
                    self._record_checkpoints(unsubmitted)
                    interrupted = True
                    break

                future = executor.submit(self._execute_item, item, worker_func, item_id_func)
                futures[future] = item

            # Collect results
            for future in as_completed(futures):
                if self._shutdown_event.is_set():
                    remaining = []
                    for remaining_future, remaining_item in futures.items():
                        if remaining_future in collected:
                            continue
                        remaining_future.cancel()
                        if remaining_future is not future or not remaining_future.done():
                            remaining.append(item_id_func(remaining_item))
                    self._record_checkpoints(remaining)
                    interrupted = True
                    break

                collected.add(future)
                result = future.result()
                if result is None:
                    interrupted = True
                    continue
                results.append(result)

                stats.completed += 1
                if result.success:
                    stats.success_count += 1
                else:
                    stats.failed += 1

        if interrupted:
            checkpoints = self.get_checkpoints()
            msg = (
                f"Parallel execution interrupted by shutdown signal after "
                f"{stats.completed}/{stats.total} items; checkpointed items: {checkpoints}"
            )
            logger.error(msg)
            print(f"ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what="parallel execution interrupted before all items completed",
                where="assemblyzero.workflows.parallel.coordinator:execute_parallel",
                cause="shutdown signal received during execution",
                consequence=msg,
            )
            raise ParallelInterruptedError(
                msg,
                checkpoints=checkpoints,
                stats=stats,
                results=results,
            )

        return stats, results

    def _execute_item(
        self,
        item: Any,
        worker_func: Callable[[Any, str | None], None],
        item_id_func: Callable[[Any], str],
    ) -> WorkflowResult | None:
        """Execute a single item with credential management.

        Args:
            item: Item to process
            worker_func: Worker function
            item_id_func: Function to extract item ID

        Returns:
            WorkflowResult, or None if skipped because shutdown was already requested.
        """
        item_id = item_id_func(item)
        if self._shutdown_event.is_set():
            self._record_checkpoints([item_id])
            return None
        start_time = time.time()
        credential = None
        backoff: float | None = None

        try:
            # Acquire credential if coordinator available
            if self.credential_coordinator:
                credential = self.credential_coordinator.acquire(timeout=30.0)
                if credential is None:
                    raise RuntimeError("Failed to acquire credential after timeout")

            # Execute worker function
            worker_func(item, credential)

            duration = time.time() - start_time
            return WorkflowResult(
                item_id=item_id,
                success=True,
                duration=duration,
            )

        except Exception as e:
            duration = time.time() - start_time
            backoff = rate_limit_backoff(e)
            logger.exception("Parallel worker failed for item %s", item_id)
            print(
                f"ERROR: Parallel worker failed for item {item_id}: {type(e).__name__}: {e}",
                file=sys.stderr,
            )
            alert_operator(
                what=f"parallel worker failed for item {item_id}",
                where="assemblyzero.workflows.parallel.coordinator:_execute_item",
                cause=f"{type(e).__name__}: {e}",
                consequence="item recorded as failed in WorkflowResult",
            )
            return WorkflowResult(
                item_id=item_id,
                success=False,
                error=str(e),
                duration=duration,
            )

        finally:
            # Release credential; the worker's own error decided the cooldown.
            if credential and self.credential_coordinator:
                self.credential_coordinator.release(
                    credential,
                    rate_limited=backoff is not None,
                    backoff_seconds=backoff if backoff is not None else 0,
                )
