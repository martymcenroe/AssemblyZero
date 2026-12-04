"""Issue #2961: constructing a ParallelCoordinator leaves signal state alone.

The constructor called ``signal.signal`` for SIGINT and SIGTERM: it replaced
the host's handlers without saving them and raised ``ValueError`` off the main
thread. Signal handling now belongs to the caller, through an explicit context
manager that saves the previous handlers, restores them on exit, and declines
without raising off the main thread.

The signals here are real, raised in this process with ``signal.raise_signal``
while the coordinator's handler is installed; nothing is mocked.
"""

from __future__ import annotations

import signal
import threading

from assemblyzero.workflows.parallel.coordinator import ParallelCoordinator

SIGNALS = (signal.SIGINT, signal.SIGTERM)


def _marker_handler(signum, frame):
    """A host handler the coordinator must neither replace nor lose."""


def _install_marker() -> dict[int, object]:
    saved = {sig: signal.getsignal(sig) for sig in SIGNALS}
    for sig in SIGNALS:
        signal.signal(sig, _marker_handler)
    return saved


def _restore(saved: dict[int, object]) -> None:
    for sig, handler in saved.items():
        signal.signal(sig, handler)


def test_constructor_leaves_host_handlers_in_place():
    """R1: construction does not touch SIGINT or SIGTERM."""
    saved = _install_marker()
    try:
        ParallelCoordinator(max_workers=1)
        for sig in SIGNALS:
            assert signal.getsignal(sig) is _marker_handler
    finally:
        _restore(saved)


def test_constructor_works_off_the_main_thread():
    """R2: a worker-thread construction does not raise."""
    outcome: dict[str, object] = {}

    def build():
        try:
            outcome["coordinator"] = ParallelCoordinator(max_workers=1)
        except ValueError as exc:
            outcome["error"] = exc

    thread = threading.Thread(target=build)
    thread.start()
    thread.join(timeout=10)

    assert "error" not in outcome, outcome.get("error")
    assert isinstance(outcome.get("coordinator"), ParallelCoordinator)


def test_signal_handlers_installs_then_restores_previous():
    """R3: the context manager installs on enter and restores on exit."""
    saved = _install_marker()
    try:
        coordinator = ParallelCoordinator(max_workers=1)
        with coordinator.signal_handlers() as installed:
            assert installed is True
            for sig in SIGNALS:
                assert signal.getsignal(sig) == coordinator._handle_shutdown_signal
        for sig in SIGNALS:
            assert signal.getsignal(sig) is _marker_handler
    finally:
        _restore(saved)


def test_real_signal_inside_the_block_requests_graceful_shutdown(capsys):
    """R3: a SIGTERM raised inside the block sets the shutdown event."""
    saved = _install_marker()
    try:
        coordinator = ParallelCoordinator(max_workers=1)
        with coordinator.signal_handlers():
            signal.raise_signal(signal.SIGTERM)
        assert coordinator._shutdown_event.is_set()
        assert "graceful shutdown" in capsys.readouterr().out
    finally:
        _restore(saved)


def test_handlers_are_restored_when_the_block_raises():
    """R3: an exception inside the block still restores the host's handlers."""
    saved = _install_marker()
    try:
        coordinator = ParallelCoordinator(max_workers=1)
        try:
            with coordinator.signal_handlers():
                raise KeyError("inside the block")
        except KeyError:
            pass
        for sig in SIGNALS:
            assert signal.getsignal(sig) is _marker_handler
    finally:
        _restore(saved)


def test_signal_handlers_declines_off_the_main_thread(capsys):
    """R4: off the main thread the context manager installs nothing and does not raise."""
    saved = _install_marker()
    outcome: dict[str, object] = {}
    try:
        coordinator = ParallelCoordinator(max_workers=1)

        def enter():
            try:
                with coordinator.signal_handlers() as installed:
                    outcome["installed"] = installed
                    outcome["seen"] = {sig: signal.getsignal(sig) for sig in SIGNALS}
            except ValueError as exc:
                outcome["error"] = exc

        thread = threading.Thread(target=enter)
        thread.start()
        thread.join(timeout=10)

        assert "error" not in outcome, outcome.get("error")
        assert outcome["installed"] is False
        for sig in SIGNALS:
            assert outcome["seen"][sig] is _marker_handler
            assert signal.getsignal(sig) is _marker_handler
        assert "main thread" in capsys.readouterr().err
    finally:
        _restore(saved)
