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


def setup_tracing(
    project_name: str = "scout-workflow",
    enable_langsmith: bool = True,
    log_to_file: bool = True,
    log_dir: Path | None = None,
) -> dict[str, Any]:
    """Configure tracing for the Scout workflow.

    Args:
        project_name: LangSmith project name.
        enable_langsmith: Whether to enable LangSmith tracing.
        log_to_file: Whether to log to local file.
        log_dir: Directory for log files.

    Returns:
        Configuration dict with callbacks and settings.
    """
    callbacks = []
    config = {
        "project_name": project_name,
        "langsmith_enabled": False,
        "file_logging_enabled": False,
        "callbacks": callbacks,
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
            log_dir = Path.home() / ".assemblyzero" / "logs" / "scout"

        log_dir.mkdir(parents=True, exist_ok=True)

        # Configure file handler
        file_handler = logging.FileHandler(
            log_dir / "scout-workflow.log",
            encoding="utf-8",
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
        )

        # Add to root logger for this module
        logging.getLogger("assemblyzero.workflows.scout").addHandler(file_handler)
        config["file_logging_enabled"] = True
        config["log_file"] = str(log_dir / "scout-workflow.log")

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

