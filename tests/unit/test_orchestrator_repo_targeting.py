"""Repo-targeting tests for the orchestrator (Issue #1374).

The orchestrator invokes the sub-workflow graphs in-process, and each graph
requires the target repo in its state under its own key name (requirements:
``target_repo``; implementation_spec: ``repo_root``; testing: ``repo_root`` /
``original_repo_root``). Before #1374 the orchestrator passed none of them, so
a missing key silently resolved to ``Path("")`` == cwd == AssemblyZero, and
every "external" build was secretly an AssemblyZero build.

These tests assert the repo is threaded into every stage under the right key,
the worktree is carved FROM the target repo (not merely named after it), and
artifact detection is scoped to the target — i.e. no silent cwd fallback.
"""

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from assemblyzero.workflows.orchestrator import stages
from assemblyzero.workflows.orchestrator.artifacts import (
    detect_existing_artifacts,
    get_artifact_path,
    worktree_path_for,
)
from assemblyzero.workflows.orchestrator.config import get_default_config
from assemblyzero.workflows.orchestrator.stages import (
    run_impl_stage,
    run_lld_stage,
    run_spec_stage,
    run_triage_stage,
)
from assemblyzero.workflows.orchestrator.state import (
    create_initial_state,
    default_assemblyzero_root,
)

# For the tests that only compute paths. A test that runs a stage gives it a
# target under tmp_path instead (#4704): on Windows "/fake/projects/Chiron" is
# C:\fake\projects\Chiron, which an earlier run created, so the spec stage
# took it for a checkout and added a lineage folder there on every run.
EXTERNAL = str(Path("/fake/projects/Chiron"))
AZ_ROOT = str(Path("/fake/projects/AssemblyZero"))


def _capturing_graph(captured: dict, return_value: dict):
    """A mock create_graph() whose compiled app captures the payload it is given.

    Both drive shapes are wired. The spec and impl stages call `app.invoke`; the
    lld stage streams through `invoke_with_budget` since #2245, so that an
    exhausted step budget can name the loop that spent it rather than raising a
    bare GraphRecursionError.
    """
    app = MagicMock()

    def _invoke(payload, *args, **kwargs):
        captured.update(payload)
        return return_value

    def _stream(payload, *args, **kwargs):
        captured.update(payload)
        yield return_value

    app.invoke.side_effect = _invoke
    app.stream.side_effect = _stream
    graph = MagicMock()
    graph.compile.return_value = app
    return graph


def _external_target(tmp_path: Path) -> Path:
    """A target repo under tmp_path that, like the old placeholder on Linux,
    does not exist: the stages must still thread it (#4704)."""
    return tmp_path / "projects" / "Chiron"


def _external_state(target: Path):
    return create_initial_state(
        5, get_default_config(), target_repo=str(target), assemblyzero_root=AZ_ROOT
    )


# --- stage threading -------------------------------------------------------


@patch(
    "assemblyzero.workflows.orchestrator.stages._synthesize_brief_summary",
    return_value="synthesized",
)
@patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
@patch(
    "assemblyzero.workflows.orchestrator.stages._fetch_issue_body_to_temp_brief",
    wraps=stages._fetch_issue_body_to_temp_brief,
)
@patch("assemblyzero.workflows.orchestrator.stages.detect_existing_artifacts")
def test_triage_threads_target_repo(
    mock_detect, mock_fetch, mock_subprocess, _mock_synth, tmp_path
):
    """#1770: triage no longer invokes the issue-authoring sub-workflow.
    target_repo threading now shows up as (a) the repo handed to the gh
    fetch helper and (b) the canonical brief persisted under the TARGET
    repo — never the orchestrator's own cwd. #2957: the helper runs for
    real (wrapped, so its arguments are still read), since it now writes
    the canonical brief itself; only gh and the summary model are faked."""
    mock_detect.return_value = {k: None for k in ("triage", "lld", "spec", "impl", "pr")}
    gh = MagicMock()
    gh.returncode = 0
    gh.stdout = json.dumps({"title": "Title", "body": "Body."})
    gh.stderr = ""
    mock_subprocess.return_value = gh

    target = tmp_path / "external-target"
    target.mkdir()
    state = create_initial_state(
        5, get_default_config(), target_repo=str(target), assemblyzero_root=AZ_ROOT
    )

    result = run_triage_stage(state)

    assert mock_fetch.call_args[0] == (5, str(target))
    assert result["stage_results"]["triage"]["status"] == "passed"
    canonical = target / "docs" / "lineage" / "5" / "issue-brief.md"
    assert canonical.is_file(), "brief must persist under the target repo"


@patch("assemblyzero.workflows.requirements.graph.create_requirements_graph")
@patch("assemblyzero.workflows.orchestrator.stages.detect_existing_artifacts")
def test_lld_threads_target_repo(mock_detect, mock_create_graph, tmp_path):
    mock_detect.return_value = {k: None for k in ("triage", "lld", "spec", "impl", "pr")}
    captured: dict = {}
    mock_create_graph.return_value = _capturing_graph(captured, {"lld_path": "", "review_verdict": ""})
    target = _external_target(tmp_path)

    run_lld_stage(_external_state(target))

    assert captured["target_repo"] == str(target)
    assert captured["assemblyzero_root"] == AZ_ROOT


@patch("assemblyzero.workflows.implementation_spec.graph.create_implementation_spec_graph")
@patch("assemblyzero.workflows.orchestrator.stages.detect_existing_artifacts")
def test_spec_threads_repo_root(mock_detect, mock_create_graph, tmp_path):
    mock_detect.return_value = {k: None for k in ("triage", "lld", "spec", "impl", "pr")}
    captured: dict = {}
    # create_implementation_spec_graph returns a CompiledStateGraph (already
    # compiled) — see implementation_spec/graph.py:273 type hint. The
    # orchestrator's run_spec_stage uses the returned graph directly without
    # calling .compile() on it. Mock the factory to return an "app" mock
    # whose .invoke captures the payload — matching production shape.
    app = MagicMock()
    def _invoke(payload, *args, **kwargs):
        captured.update(payload)
        return {"spec_path": ""}
    app.invoke.side_effect = _invoke
    mock_create_graph.return_value = app
    target = _external_target(tmp_path)

    run_spec_stage(_external_state(target))

    # implementation_spec graph names the target `repo_root`, not `target_repo`
    assert captured["repo_root"] == str(target)
    assert captured["assemblyzero_root"] == AZ_ROOT


# The stubbed git cuts no worktree, so there is nothing to provision;
# provisioning a worktree that is not there refuses (ADR 0236, #3585).
@patch("assemblyzero.workflows.orchestrator.stages.provision_worktree", return_value=[])
@patch("assemblyzero.workflows.testing.graph.build_testing_workflow")
@patch("assemblyzero.workflows.orchestrator.stages.run_command")
def test_impl_carves_worktree_from_target(mock_run, mock_create_graph, _no_provisioning, tmp_path):
    captured: dict = {}
    mock_create_graph.return_value = _capturing_graph(captured, {"error_message": ""})
    mock_run.side_effect = lambda cmd, *_a, **_kw: MagicMock(
        returncode=1 if "show-ref" in cmd else 0, stdout="", stderr=""
    )
    target = _external_target(tmp_path)
    state = _external_state(target)
    state["base_branch"] = "main"

    run_impl_stage(state)

    # git worktree add must run against the target repo via `-C <target>`
    add_calls = [c for c in mock_run.call_args_list if "worktree" in c.args[0]]
    assert len(add_calls) == 1, "expected exactly one git worktree add"
    argv = add_calls[0].args[0]
    assert argv[:3] == ["git", "-C", str(target)], f"worktree not carved from target: {argv}"

    # #2077: under the target repo's gitignored data/, not beside it.
    expected_wt = str(target / "data" / "worktrees" / "5")
    assert expected_wt in argv, f"worktree path is not under target data/: {argv}"
    assert "issue-5" in argv  # branch

    # Closes #1504. The testing sub-workflow writes files relative to
    # repo_root, so the impl stage must thread the worktree path under that
    # key — otherwise generated files land on target_repo's main and the
    # issue branch stays empty (pr stage then 422s with "No commits between
    # main and issue-N"). original_repo_root stays as the target so the
    # load_lld.py:815 fallback (Issue #380) can still find the LLD on main.
    assert captured["repo_root"] == expected_wt
    assert captured["original_repo_root"] == str(target)
    assert captured["worktree_path"] == expected_wt


# --- backward compatibility ------------------------------------------------


def test_create_initial_state_defaults_to_assemblyzero():
    state = create_initial_state(5, get_default_config())
    root = default_assemblyzero_root()
    assert state["assemblyzero_root"] == root
    assert state["target_repo"] == root  # default build target is AssemblyZero
    assert "AssemblyZero" in state["assemblyzero_root"]


def test_worktree_path_for_default_is_under_data_worktrees():
    # Fallback when no target is supplied (#2077: no longer a sibling).
    assert worktree_path_for(5, None) == Path("data/worktrees/5")


# --- artifact path resolution ----------------------------------------------


def test_worktree_path_for_external_is_under_target_data():
    assert worktree_path_for(5, EXTERNAL) == Path(EXTERNAL) / "data" / "worktrees" / "5"


def test_get_artifact_path_resolves_under_target():
    assert get_artifact_path(5, "triage", EXTERNAL) == Path(EXTERNAL) / "docs/lineage/5/issue-brief.md"
    assert get_artifact_path(5, "spec", EXTERNAL) == Path(EXTERNAL) / "docs/lineage/5/impl-spec.md"
    assert get_artifact_path(5, "impl", EXTERNAL) == Path(EXTERNAL) / "data" / "worktrees" / "5"


def test_detect_existing_artifacts_scoped_to_target(tmp_path):
    repo = tmp_path / "Chiron"
    brief = repo / "docs" / "lineage" / "5" / "issue-brief.md"
    brief.parent.mkdir(parents=True)
    brief.write_text("## Brief\ncontent", encoding="utf-8")

    artifacts = detect_existing_artifacts(5, str(repo))
    assert artifacts["triage"] == str(repo / "docs/lineage/5/issue-brief.md")


def test_detect_existing_artifacts_no_silent_cwd_fallback(tmp_path):
    # A brief living under one repo must NOT be discovered when detecting
    # against a different target repo. This is the regression guard for the
    # silent-cwd-default bug: detection is scoped to the given target only.
    repo_a = tmp_path / "RepoA"
    (repo_a / "docs" / "lineage" / "5").mkdir(parents=True)
    (repo_a / "docs" / "lineage" / "5" / "issue-brief.md").write_text("## x", encoding="utf-8")

    repo_b = tmp_path / "RepoB"
    repo_b.mkdir()

    artifacts = detect_existing_artifacts(5, str(repo_b))
    assert artifacts["triage"] is None
