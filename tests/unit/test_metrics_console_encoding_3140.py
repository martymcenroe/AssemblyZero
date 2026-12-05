"""The metrics collector widens its console before it logs a check mark (#3140).

A cp1252 stderr cannot encode U+2713. Before the fix, the handler's write
raised UnicodeEncodeError, `logging` printed a `--- Logging error ---` block
and the per-repository line was lost (see #1493). `main` now calls
`utf8_console.install()` first, which reconfigures stdout and stderr in place.

The four collection boundaries are patched as the existing collector tests do;
the stream, the handler and `main` are real.
"""

from __future__ import annotations

import io
import logging
import sys
from unittest.mock import MagicMock, patch

import pytest

import tools.collect_cross_project_metrics as metrics_mod


def _config() -> dict:
    return {
        "repos": [
            {"owner": "a", "name": "b", "full_name": "a/b", "enabled": True},
        ],
        "lookback_days": 30,
        "output_dir": "docs/metrics",
        "cache_ttl_seconds": 300,
        "github_token_env": "GITHUB_TOKEN",
    }


def _run_main_on_cp1252_stderr(monkeypatch: pytest.MonkeyPatch, out_path: str) -> tuple[int, str]:
    """Run `main` with a cp1252 stderr and a handler on it; return the code and the bytes."""
    raw = io.BytesIO()
    narrow = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(sys, "stderr", narrow)
    handler = logging.StreamHandler(narrow)
    handler.setFormatter(logging.Formatter("%(message)s"))
    previous_level = metrics_mod.logger.level
    metrics_mod.logger.addHandler(handler)
    metrics_mod.logger.setLevel(logging.INFO)
    try:
        with (
            patch.object(metrics_mod, "load_config", return_value=_config()),
            patch.object(metrics_mod, "GitHubMetricsClient") as client_cls,
            patch.object(metrics_mod, "MetricsAggregator") as agg_cls,
            patch.object(metrics_mod, "write_metrics_output", return_value=out_path),
        ):
            client = MagicMock()
            client.get_rate_limit_remaining.return_value = {
                "remaining": 5000, "limit": 5000, "reset_at": "2026-02-24T16:00:00Z",
            }
            client_cls.return_value = client
            agg = MagicMock()
            agg.collect_repo_metrics.return_value = {"repo": "a/b"}
            agg.aggregate.return_value = {
                "generated_at": "2026-02-24T15:30:00Z",
                "period_start": "2026-01-25",
                "period_end": "2026-02-24",
                "repos_tracked": 1,
                "repos_collected": 1,
                "repos_failed": [],
                "totals": {
                    "issues_opened": 0, "issues_closed": 0, "issues_open_current": 0,
                    "avg_close_time_hours": None, "lld_count": 0, "total_workflows": 0,
                    "gemini_reviews": 0, "gemini_approval_rate": None, "report_count": 0,
                },
                "per_repo": [],
            }
            agg_cls.return_value = agg
            rc = metrics_mod.main(config_path="test.json")
        narrow.flush()
        return rc, raw.getvalue().decode("utf-8")
    finally:
        metrics_mod.logger.removeHandler(handler)
        metrics_mod.logger.setLevel(previous_level)


def test_check_mark_reaches_a_cp1252_stderr(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    rc, written = _run_main_on_cp1252_stderr(monkeypatch, str(tmp_path / "metrics.json"))
    assert rc == 0
    assert "✓ a/b collected successfully" in written
    assert "Logging error" not in written


def test_main_leaves_stderr_utf8(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    _run_main_on_cp1252_stderr(monkeypatch, str(tmp_path / "metrics.json"))
    assert sys.stderr.encoding == "utf-8"
