"""Tests for the spec riding the LLD PR (Issue #1625).

finalize_spec writes the implementation spec to the target working tree but does
no git op, so the spec was orphaned. Per ADR 0221 the spec is a permanent artifact
that rides the LLD PR: run_spec_stage mirrors it into the existing {N}-lld worktree
and commits + pushes (the open LLD PR auto-updates). The terminal cleanup later
removes the working-tree copy after the LLD PR merges.
"""
from unittest.mock import MagicMock, patch

import pytest

from assemblyzero.workflows.orchestrator import stages
from assemblyzero.workflows.orchestrator.config import get_default_config
from assemblyzero.workflows.orchestrator.state import create_initial_state


@pytest.fixture(autouse=True)
def _fake_ses_client(monkeypatch):
    """#4602: loud-failure alerts never reach real SES in unit tests."""
    from assemblyzero.core import alert

    class _FakeSES:
        def send_email(self, **_kw):
            return {"MessageId": "fake"}

    monkeypatch.setattr(alert, "_ses_client", lambda: _FakeSES())


def _ok_run(cmd, **kw):
    out = MagicMock()
    # #2301: `git check-ignore` inverts the usual convention -- it exits 0 when
    # the path IS ignored and 1 when it is not. A blanket returncode=0 stub
    # therefore claims every path is gitignored, and the ride correctly
    # declines. Model git's real contract: these fixtures use tracked paths.
    if len(cmd) > 1 and cmd[1] == "check-ignore":
        out.returncode = 1
    else:
        out.returncode = 0
    out.stdout = ""
    out.stderr = ""
    return out


def test_ride_spec_commits_to_lld_worktree(tmp_path):
    """When the {N}-lld worktree exists, the spec is mirrored in and add/commit/push run."""
    target = tmp_path / "target"
    drafts = target / "docs" / "lld" / "drafts"
    drafts.mkdir(parents=True)
    spec = drafts / "spec-0042-implementation-readiness.md"
    spec.write_text("# spec")
    # == lld_worktree_path_for(target, 42); under the repo's data/ since #2077.
    worktree = target / "data" / "worktrees" / "42-lld"
    worktree.mkdir(parents=True)

    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return _ok_run(cmd, **kw)

    with patch.object(stages, "run_command", side_effect=fake_run):
        ok = stages._ride_spec_on_lld_pr(str(spec), str(target), 42)

    assert ok is True
    # spec mirrored into the worktree at the same relative path
    assert (worktree / "docs" / "lld" / "drafts" / "spec-0042-implementation-readiness.md").exists()
    joined = [" ".join(c) for c in calls]
    assert any(c.startswith("git add") for c in joined), joined
    assert any(c.startswith("git commit") for c in joined), joined
    assert any(c.startswith("git push") for c in joined), joined


def test_ride_spec_no_worktree_raises_loudly(tmp_path):
    """#4602: No {N}-lld worktree fails loudly so the spec is never silently orphaned."""
    import pytest

    target = tmp_path / "target"
    drafts = target / "docs" / "lld" / "drafts"
    drafts.mkdir(parents=True)
    spec = drafts / "spec-0042-implementation-readiness.md"
    spec.write_text("# spec")
    # deliberately do NOT create the worktree
    with pytest.raises(RuntimeError, match="No LLD worktree"):
        stages._ride_spec_on_lld_pr(str(spec), str(target), 42)


def test_ride_spec_commit_failure_raises_loudly(tmp_path):
    """#4602: If git commit fails, raise loudly naming git output."""
    import pytest

    target = tmp_path / "target"
    drafts = target / "docs" / "lld" / "drafts"
    drafts.mkdir(parents=True)
    spec = drafts / "spec-0042-implementation-readiness.md"
    spec.write_text("# spec")
    worktree = target / "data" / "worktrees" / "42-lld"
    worktree.mkdir(parents=True)

    def fake_run(cmd, **kw):
        out = MagicMock()
        out.stdout = ""
        out.stderr = "nothing to commit"
        if (len(cmd) > 1 and cmd[1] == "check-ignore") or "commit" in cmd:
            out.returncode = 1
        else:
            out.returncode = 0
        return out

    with patch.object(stages, "run_command", side_effect=fake_run), \
         pytest.raises(RuntimeError, match="git commit"):
        stages._ride_spec_on_lld_pr(str(spec), str(target), 42)


def test_spec_stage_rides_spec_on_lld_pr(tmp_path):
    """run_spec_stage invokes _ride_spec_on_lld_pr on a successful spec."""
    config = get_default_config()
    config["skip_existing_spec"] = False  # force the workflow to run (don't skip)
    state = create_initial_state(
        42, config,
        target_repo=str(tmp_path / "target"),
        assemblyzero_root=str(tmp_path / "az"),
    )
    spec_file = tmp_path / "target" / "docs" / "lld" / "drafts" / "spec-0042-implementation-readiness.md"
    spec_file.parent.mkdir(parents=True)
    spec_file.write_text("# spec")

    class _StubApp:
        def invoke(self, payload, *args, **kwargs):
            return {"spec_path": str(spec_file), "error_message": ""}

    rode: dict = {}

    def fake_ride(spec_path, target_repo, issue_number):
        rode["called"] = (spec_path, target_repo, issue_number)
        return True

    with patch(
        "assemblyzero.workflows.implementation_spec.graph.create_implementation_spec_graph",
        return_value=_StubApp(),
    ), patch.object(stages, "_ride_spec_on_lld_pr", side_effect=fake_ride), \
            patch.object(stages, "fetch_issue_body", return_value="issue body"):
        stages.run_spec_stage(state)

    assert rode.get("called") == (str(spec_file), str(tmp_path / "target"), 42), (
        "run_spec_stage must ride the spec on the LLD PR for a successful spec"
    )
