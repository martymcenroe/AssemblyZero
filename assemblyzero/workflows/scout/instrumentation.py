"""Tracing and instrumentation for Scout workflow.

Configures LangSmith/file logging for observability.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

from assemblyzero.core.alert import alert_operator

logger = logging.getLogger(__name__)

SCOUT_LOGGER_NAME = "assemblyzero.workflows.scout"
LOG_FILE_NAME = "scout-workflow.log"


def default_log_dir(assemblyzero_root: Path | None) -> Path:
    """Return Scout's default log folder, ``<root>/data/telemetry/scout``.

    #2998: the log lives in the repo's gitignored ``data/``, beside the
    hallucination log's ``data/telemetry`` sink, never under the home
    directory (the #1970 ruling: per repo, visible to the operator, wiped by
    repo cleanup). The root is the one threaded in; without one it is
    ``ASSEMBLYZERO_ROOT`` if set, else the repository this package sits in,
    the rule ``resolve_roots`` in ``tools/run_implementation_spec_workflow.py``
    uses for the root that ``record_hallucination_event`` is handed.
    """
    if assemblyzero_root is None:
        env_root = os.environ.get("ASSEMBLYZERO_ROOT")
        if env_root:
            assemblyzero_root = Path(env_root).resolve()
        else:
            assemblyzero_root = Path(__file__).resolve().parents[3]
    return Path(assemblyzero_root) / "data" / "telemetry" / "scout"


def setup_tracing(
    project_name: str = "scout-workflow",
    enable_langsmith: bool = True,
    log_to_file: bool = True,
    log_dir: Path | None = None,
    assemblyzero_root: Path | None = None,
) -> dict[str, Any]:
    """Configure tracing for the Scout workflow.

    Enabling LangSmith sets ``LANGCHAIN_TRACING_V2`` and ``LANGCHAIN_PROJECT``
    in ``os.environ`` for the whole process and does not restore them; the
    caller owns the process and that change (#2998 left the writes here;
    moving them is #4993).

    The file handler is attached to the ``assemblyzero.workflows.scout``
    logger once per log file: a second call for the same file reuses it. It is
    returned as ``config["file_handler"]`` so the caller can ``removeHandler``
    and ``close`` it.

    Args:
        project_name: LangSmith project name.
        enable_langsmith: Whether to enable LangSmith tracing.
        log_to_file: Whether to log to local file.
        log_dir: Directory for log files; defaults to
            :func:`default_log_dir` of ``assemblyzero_root``.
        assemblyzero_root: AssemblyZero repo root anchoring the default
            log directory.

    Returns:
        Configuration dict with callbacks and settings, and ``file_handler``
        (the attached handler, or None when file logging is off).
    """
    callbacks = []
    config: dict[str, Any] = {
        "project_name": project_name,
        "langsmith_enabled": False,
        "file_logging_enabled": False,
        "callbacks": callbacks,
        "file_handler": None,
    }

    # LangSmith setup
    if enable_langsmith:
        langsmith_key = os.environ.get("LANGSMITH_API_KEY")
        if langsmith_key:
            try:
                os.environ["LANGCHAIN_TRACING_V2"] = "true"
                os.environ["LANGCHAIN_PROJECT"] = project_name
                config["langsmith_enabled"] = True
                logger.info("LangSmith tracing enabled for project: %s", project_name)
            except Exception as exc:
                logger.exception(
                    "Failed to enable LangSmith tracing for project %s", project_name
                )
                print(
                    f"ERROR: Failed to enable LangSmith tracing for project "
                    f"{project_name}: {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                alert_operator(
                    what=f"enable LangSmith tracing for scout project {project_name}",
                    where="assemblyzero.workflows.scout.instrumentation:setup_tracing",
                    cause=f"{type(exc).__name__}: {exc}",
                    consequence="scout tracing setup failed and raised",
                )
                raise
        else:
            logger.debug("LangSmith API key not found, skipping LangSmith setup")

    # File logging setup
    if log_to_file:
        if log_dir is None:
            log_dir = default_log_dir(assemblyzero_root)

        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / LOG_FILE_NAME

        # #2998: attach once per file. A second call reuses the handler already
        # on the logger; stacking another one wrote every later line twice.
        scout_logger = logging.getLogger(SCOUT_LOGGER_NAME)
        target = os.path.abspath(log_file)
        file_handler = next(
            (
                handler
                for handler in scout_logger.handlers
                if isinstance(handler, logging.FileHandler)
                and handler.baseFilename == target
            ),
            None,
        )
        if file_handler is None:
            file_handler = logging.FileHandler(log_file, encoding="utf-8")
            file_handler.setLevel(logging.DEBUG)
            file_handler.setFormatter(
                logging.Formatter(
                    "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
                )
            )
            scout_logger.addHandler(file_handler)
        config["file_logging_enabled"] = True
        config["log_file"] = str(log_file)
        config["file_handler"] = file_handler

        logger.info("File logging enabled: %s", config["log_file"])

    return config


def log_node_execution(
    node_name: str,
    input_state: dict[str, Any],
    output_state: dict[str, Any],
    duration_ms: float,
) -> None:
    """Log node execution for debugging.

    Args:
        node_name: Name of the executed node.
        input_state: State before execution.
        output_state: State after execution.
        duration_ms: Execution duration in milliseconds.
    """
    logger.info(
        "Node '%s' executed in %.2fms (input keys: %s, output keys: %s)",
        node_name,
        duration_ms,
        list(input_state.keys()),
        list(output_state.keys()),
    )

    # Log any errors
    if output_state.get("errors"):
        logger.error("Node '%s' errors: %s", node_name, output_state["errors"])


def log_api_call(
    service: str,
    operation: str,
    duration_ms: float,
    success: bool,
    details: dict[str, Any] | None = None,
) -> None:
    """Log external API calls.

    Args:
        service: Service name (e.g., "github", "gemini").
        operation: Operation performed.
        duration_ms: Call duration in milliseconds.
        success: Whether the call succeeded.
        details: Optional additional details.
    """
    status = "SUCCESS" if success else "FAILED"
    msg = f"API Call [{service}] {operation}: {status} ({duration_ms:.2f}ms)"
    if success:
        logger.info("%s", msg)
    else:
        logger.error("%s", msg)
        print(f"ERROR: {msg}", file=sys.stderr)
        cause = f"{msg}; details={details!r}" if details else msg
        alert_operator(
            what=f"scout external API call {service}.{operation} failed",
            where="assemblyzero.workflows.scout.instrumentation:log_api_call",
            cause=cause,
            consequence="scout external API call reported failure",
        )
    if details:
        logger.debug("API Call details: %s", details)

