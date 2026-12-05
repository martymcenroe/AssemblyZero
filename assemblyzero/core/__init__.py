"""Core components for AssemblyZero state management and infrastructure.

Importing this package imports none of its modules (#5022): each name in
``__all__`` loads its module the first time it is used, through the
``__getattr__`` below. Some modules here are stdlib only, ``alert`` and
``operator_notify`` among them, and ``tools/_gate.py`` imports ``alert``
under the system interpreter ``/usr/bin/python3``, which has none of the
project's third-party packages. The eager imports that stood here ran
``gemini_client`` on every such import, and through ``assemblyzero.telemetry``
it needs ``orjson``. A name whose module cannot load still raises that
module's ImportError, where the name is first used.
"""

from importlib import import_module as _import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from assemblyzero.core.audit import (
        ReviewAuditLog,
        ReviewLogEntry,
        GeminiReviewResponse,
        create_log_entry,
    )
    from assemblyzero.core.config import (
        REVIEWER_MODEL,
        REVIEWER_MODEL_FALLBACKS,
        FORBIDDEN_MODELS,
        MAX_RETRIES_PER_CREDENTIAL,
        BACKOFF_BASE_SECONDS,
        BACKOFF_MAX_SECONDS,
        DEFAULT_AUDIT_LOG_PATH,
        LLD_REVIEW_PROMPT_PATH,
    )
    from assemblyzero.core.gemini_client import (
        GeminiClient,
        GeminiCallResult,
        GeminiErrorType,
    )
    from assemblyzero.core.state import AgentState
    from assemblyzero.core.workspace_context import (
        WorkspaceContext,
        make_workspace_context,
    )

#: Each exported name and the module that defines it.
_EXPORTS = {
    "AgentState": "assemblyzero.core.state",
    "REVIEWER_MODEL": "assemblyzero.core.config",
    "REVIEWER_MODEL_FALLBACKS": "assemblyzero.core.config",
    "FORBIDDEN_MODELS": "assemblyzero.core.config",
    "MAX_RETRIES_PER_CREDENTIAL": "assemblyzero.core.config",
    "BACKOFF_BASE_SECONDS": "assemblyzero.core.config",
    "BACKOFF_MAX_SECONDS": "assemblyzero.core.config",
    "DEFAULT_AUDIT_LOG_PATH": "assemblyzero.core.config",
    "LLD_REVIEW_PROMPT_PATH": "assemblyzero.core.config",
    "GeminiClient": "assemblyzero.core.gemini_client",
    "GeminiCallResult": "assemblyzero.core.gemini_client",
    "GeminiErrorType": "assemblyzero.core.gemini_client",
    "ReviewAuditLog": "assemblyzero.core.audit",
    "ReviewLogEntry": "assemblyzero.core.audit",
    "GeminiReviewResponse": "assemblyzero.core.audit",
    "create_log_entry": "assemblyzero.core.audit",
    "WorkspaceContext": "assemblyzero.core.workspace_context",
    "make_workspace_context": "assemblyzero.core.workspace_context",
}

__all__ = [
    # State
    "AgentState",
    # Config
    "REVIEWER_MODEL",
    "REVIEWER_MODEL_FALLBACKS",
    "FORBIDDEN_MODELS",
    "MAX_RETRIES_PER_CREDENTIAL",
    "BACKOFF_BASE_SECONDS",
    "BACKOFF_MAX_SECONDS",
    "DEFAULT_AUDIT_LOG_PATH",
    "LLD_REVIEW_PROMPT_PATH",
    # Gemini Client
    "GeminiClient",
    "GeminiCallResult",
    "GeminiErrorType",
    # Audit
    "ReviewAuditLog",
    "ReviewLogEntry",
    "GeminiReviewResponse",
    "create_log_entry",
    # Workspace Context
    "WorkspaceContext",
    "make_workspace_context",
]


def __getattr__(name: str):
    """Load an exported name from its module on first use (PEP 562).

    Any other name raises AttributeError, so ``from assemblyzero.core import
    alert`` goes on to import the submodule. An ImportError from the module
    is raised as it is, never turned into an AttributeError.
    """
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(_import_module(module), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
