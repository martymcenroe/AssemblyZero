"""#4942: the janitor's pull-request branch name takes its timestamp in UTC.

`n1_fixer` named the branch from `datetime.now()`, the machine's local clock
(ruff DTZ005), so the same run gave a different name on machines in different
zones and the name did not say which zone it was. The test sets `TZ` fourteen
hours ahead of UTC and runs `--apply --create-pr` in a real git repository with
a bare `origin` and a stand-in `gh`, both in tmp_path.
"""
from __future__ import annotations

import ast
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.unit.test_janitor.test_create_pr_commits_4935 import (
    APPLY_PR,
    make_repo_with_origin,
    pushed_janitor_branch,
    stand_in_gh,
)
from tools import run_janitor_workflow as janitor

GRAPH = Path(__file__).resolve().parents[3] / "assemblyzero" / "workflows" / "janitor" / "graph.py"
PREFIX = "janitor/fixes-"


@pytest.fixture
def far_east_zone(monkeypatch):
    """Local time fourteen hours ahead of UTC for the test, restored after it."""
    monkeypatch.setenv("TZ", "Etc/GMT-14")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_requirement_1_branch_timestamp_is_utc(
    tmp_path, monkeypatch, capsys, operator_alerts, far_east_zone
):
    _repo, origin = make_repo_with_origin(tmp_path, monkeypatch)
    stand_in_gh(tmp_path, monkeypatch)
    assert datetime.now(UTC).astimezone().utcoffset() == timedelta(hours=14)
    before = datetime.now(UTC).replace(microsecond=0)

    rc = janitor.main(APPLY_PR)

    after = datetime.now(UTC)
    assert rc == janitor.EXIT_CLEAN, capsys.readouterr().err
    branch = pushed_janitor_branch(origin)
    assert branch.startswith(PREFIX), branch
    stamp = datetime.strptime(branch[len(PREFIX):], "%Y-%m-%d-%H%M%S").replace(tzinfo=UTC)
    assert before <= stamp <= after, (before, stamp, after)


def test_requirement_2_graph_calls_datetime_now_only_with_a_zone():
    """What ruff's DTZ005 checks, read from graph.py's syntax tree.

    ruff is not a project dependency, so CI has no ruff to run; the test reads
    the file itself: every `datetime.now(...)` call passes a zone.
    """
    tree = ast.parse(GRAPH.read_text(encoding="utf-8"), filename=str(GRAPH))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "now"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "datetime"
    ]
    assert calls, "graph.py no longer calls datetime.now(); update this test"
    naive = [
        f"graph.py:{call.lineno}" for call in calls
        if not call.args and not any(kw.arg == "tz" for kw in call.keywords)
    ]
    assert naive == [], f"datetime.now() without a zone at {naive}"
