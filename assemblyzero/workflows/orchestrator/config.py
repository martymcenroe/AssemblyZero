"""Orchestrator configuration schema and defaults.

Issue #305: End-to-End Orchestration Workflow (Issue → Code)
"""

from __future__ import annotations

import logging
import sys
from typing import Any, TypedDict

from assemblyzero.core.alert import alert_operator

logger = logging.getLogger(__name__)


class StageConfig(TypedDict, total=False):
    """Configuration for a single stage."""

    drafter: str
    reviewer: str
    max_revisions: int
    timeout_seconds: int


class OrchestratorConfig(TypedDict, total=False):
    """Full orchestrator configuration."""

    skip_existing_lld: bool
    skip_existing_spec: bool
    stages: dict[str, StageConfig]
    gates: dict[str, bool]
    max_stage_retries: int
    retry_delay_seconds: int
    capacity_retry_delays: list[int]
    #: #2288: rehearsal. Mock providers for the sub-workflow stages, and no
    #: outward effect anywhere -- no branch, no PR, no merge.
    mock_mode: bool


VALID_STAGES = ["triage", "lld", "spec", "impl", "pr"]


def get_default_config() -> OrchestratorConfig:
    """Return default orchestrator configuration."""
    # #3563: the stage specs are the built-in default profile's seats
    # (`gemini.toml`, ADR 0234), read rather than restated, so this table and
    # the profile cannot drift. A run's own profile, when it has one, is
    # snapshotted into state and wins over these in every sub-workflow.
    from assemblyzero.core.seats import default_profile, seat_table

    seats = {name: seat.spec for name, seat in seat_table(default_profile()).items()}
    return OrchestratorConfig(
        skip_existing_lld=True,
        skip_existing_spec=True,
        stages={
            # #1434: top-tier production models by default; #1432/PR #1433
            # had used gemini:2.5-flash. The model itself now comes from the
            # profile: Gemini in agy drafts and validates (#3517, ADR 0234).
            # The Claude json_schema crash (#1431) this comment once cited did
            # not reproduce on 2026-09-24 (#3519) and is no reason for anything.
            "triage": StageConfig(
                drafter=seats["requirements.draft"],
                reviewer=seats["requirements.review"],
                max_revisions=3,
                timeout_seconds=300,
            ),
            "lld": StageConfig(
                drafter=seats["requirements.draft"],
                reviewer=seats["requirements.review"],
                max_revisions=5,
                timeout_seconds=600,
            ),
            "spec": StageConfig(
                drafter=seats["spec.draft"],
                reviewer=seats["spec.review"],
                max_revisions=3,
                timeout_seconds=600,
            ),
            "impl": StageConfig(
                # Closes #1488: reviewer was empty, which caused the testing
                # sub-workflow's N1 (review test plan) to halt with
                # "Invalid provider spec ''". Top-tier Gemini matches every
                # other LLM-bearing stage and the operator preference (#1434).
                drafter=seats["impl.test_plan.revise"],
                reviewer=seats["impl.test_plan.review"],
                max_revisions=3,
                timeout_seconds=1800,
            ),
            "pr": StageConfig(
                drafter="",
                reviewer="",
                max_revisions=1,
                timeout_seconds=120,
            ),
        },
        gates={
            "triage": False,
            "lld": False,
            "spec": False,
            "impl": False,
            "pr": True,
        },
        max_stage_retries=3,
        retry_delay_seconds=10,
        # #1909: capacity storms (503/529/overloaded) outlast a flat 10s
        # delay — the 2026-07-29 phase-4 run burned all three stage attempts
        # inside ~2 minutes while the Gemini storm ran for several. Attempt
        # N sleeps capacity_retry_delays[N-1] (last entry repeats).
        capacity_retry_delays=[10, 60, 300],
    )


def _deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Deep merge overrides into base dict. Returns new dict."""
    result = dict(base)
    for key, value in overrides.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def load_config(overrides: dict[str, Any] | None = None) -> OrchestratorConfig:
    """Load orchestrator configuration with optional overrides.

    Starts from defaults, then deep-merges any provided overrides.
    Raises ValueError loudly if any top-level override key is not in
    OrchestratorConfig.
    """
    defaults = get_default_config()
    if not overrides:
        return defaults
    valid_keys = set(OrchestratorConfig.__annotations__.keys())
    unknown = sorted(set(overrides.keys()) - valid_keys)
    if unknown:
        cause = (
            f"Unknown orchestrator config override key(s): {', '.join(unknown)}. "
            f"Valid keys: {', '.join(sorted(valid_keys))}"
        )
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="load orchestrator configuration overrides",
            where="assemblyzero/workflows/orchestrator/config.py load_config",
            cause=cause,
            consequence="refusing to silently drop unknown orchestrator config override keys",
        )
        raise ValueError(cause)
    merged = _deep_merge(dict(defaults), overrides)
    return OrchestratorConfig(**merged)


def validate_config(config: OrchestratorConfig) -> list[str]:
    """Validate configuration, return list of errors (empty = valid)."""
    errors: list[str] = []

    max_retries = config.get("max_stage_retries", 0)
    if not isinstance(max_retries, int) or max_retries < 0:
        errors.append("max_stage_retries must be >= 0")

    retry_delay = config.get("retry_delay_seconds", 0)
    if not isinstance(retry_delay, (int, float)) or retry_delay < 0:
        errors.append("retry_delay_seconds must be >= 0")

    capacity_delays = config.get("capacity_retry_delays", [10, 60, 300])
    if (
        not isinstance(capacity_delays, list)
        or not capacity_delays
        or any(
            not isinstance(d, (int, float)) or isinstance(d, bool) or d < 0
            for d in capacity_delays
        )
    ):
        errors.append(
            "capacity_retry_delays must be a non-empty list of numbers >= 0"
        )

    stages = config.get("stages", {})
    if not isinstance(stages, dict):
        errors.append("stages must be a dict")
    else:
        missing = [s for s in VALID_STAGES if s not in stages]
        if missing:
            errors.append(
                f"stages must include all pipeline stages: {', '.join(VALID_STAGES)}. "
                f"Missing: {', '.join(missing)}"
            )
        for stage_name, stage_cfg in stages.items():
            if stage_name not in VALID_STAGES:
                errors.append(f"Unknown stage in stages config: {stage_name}")
            timeout = stage_cfg.get("timeout_seconds", 0)
            if not isinstance(timeout, (int, float)) or timeout <= 0:
                errors.append(f"stages.{stage_name}.timeout_seconds must be > 0")

    gates = config.get("gates", {})
    if not isinstance(gates, dict):
        errors.append("gates must be a dict")
    else:
        for gate_name in gates:
            if gate_name not in VALID_STAGES:
                errors.append(f"Unknown stage in gates config: {gate_name}")

    return errors
