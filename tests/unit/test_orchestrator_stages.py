"""Unit tests for orchestrator stage execution.

Issue #305: End-to-End Orchestration Workflow (Issue → Code)
"""

import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from assemblyzero.workflows.orchestrator.config import get_default_config
from assemblyzero.workflows.orchestrator.stages import (
    STAGE_RUNNERS,
    check_human_gate,
    run_pr_stage,
    run_triage_stage,
    should_skip_stage,
)
from assemblyzero.workflows.orchestrator.state import (
    create_initial_state,
)

#: The system's temporary directory, read at import, before any test here
#: redirects it (#4709).
SYSTEM_TEMP = Path(tempfile.gettempdir())


@pytest.fixture(autouse=True)
def _fake_ses_client(monkeypatch):
    """#4602: loud-failure alerts never reach real SES in unit tests."""
    from assemblyzero.core import alert

    class _FakeSES:
        def send_email(self, **_kw):
            return {"MessageId": "fake"}

    monkeypatch.setattr(alert, "_ses_client", lambda: _FakeSES())


def _fake_git_absent_branch(cmd, *_a, **_kw):
    """Stub git where ``show-ref`` reports no leftover branch (rc=1) and all other git calls pass."""
    out = MagicMock()
    out.returncode = 1 if "show-ref" in cmd else 0
    out.stdout = ""
    out.stderr = ""
    return out


@pytest.fixture(autouse=True)
def temp_files_stay_under_tmp_path(tmp_path, monkeypatch):
    """Every temporary file a test here makes lands under its own tmp_path
    (#4709).

    ``_fetch_issue_body_to_temp_brief`` used to write the triage brief with
    ``tempfile.mkstemp``, and each run left an ``orchestrator-issue-<N>-*.md``
    in the system's temporary directory. Since #2957 it writes the target
    repo's ``docs/lineage/{N}/issue-brief.md`` and never touches the system
    temp (``TestTriageBriefIsWrittenUnderTheTargetRepo2957`` proves that
    with this redirect undone). The redirect stays as a guard: a new test
    that reaches some other temp writer is covered without asking.
    """
    temp = tmp_path / "system-temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    return temp


class TestShouldSkipStage:
    """Tests for should_skip_stage (T020)."""

    def test_skip_lld_with_existing_artifact(self):
        """T020: Pipeline skips stages with existing artifacts."""
        config = get_default_config()
        state = create_initial_state(305, config)
        existing = {"lld": "docs/lld/active/305-test.md"}

        with patch("assemblyzero.workflows.orchestrator.stages.validate_artifact", return_value=True):
            skip, path = should_skip_stage(state, "lld", existing)
        assert skip is True
        assert path == "docs/lld/active/305-test.md"

    def test_no_skip_when_config_disabled(self):
        config = get_default_config()
        config["skip_existing_lld"] = False
        state = create_initial_state(305, config)
        existing = {"lld": "docs/lld/active/305-test.md"}

        skip, path = should_skip_stage(state, "lld", existing)
        assert skip is False
        assert path is None

    def test_no_skip_impl_stage(self):
        config = get_default_config()
        state = create_initial_state(305, config)
        existing = {"impl": "../AssemblyZero-305"}

        skip, _path = should_skip_stage(state, "impl", existing)
        assert skip is False

    def test_no_skip_pr_stage(self):
        config = get_default_config()
        state = create_initial_state(305, config)
        existing = {"pr": "https://github.com/test/pr/1"}

        skip, _path = should_skip_stage(state, "pr", existing)
        assert skip is False

    def test_no_skip_when_no_artifact(self):
        config = get_default_config()
        state = create_initial_state(305, config)
        existing = {"triage": None}

        skip, _path = should_skip_stage(state, "triage", existing)
        assert skip is False


class TestCheckHumanGate:
    """Tests for check_human_gate (T040)."""

    def test_gate_enabled_returns_false(self):
        """T040: Human gates configurable per stage."""
        config = get_default_config()
        config["gates"]["pr"] = True
        state = create_initial_state(305, config)

        result = check_human_gate(state, "pr")
        assert result is False

    def test_gate_disabled_returns_true(self):
        config = get_default_config()
        config["gates"]["lld"] = False
        state = create_initial_state(305, config)

        result = check_human_gate(state, "lld")
        assert result is True

    def test_gate_not_configured_defaults_to_no_gate(self):
        config = get_default_config()
        config["gates"] = {}
        state = create_initial_state(305, config)

        result = check_human_gate(state, "triage")
        assert result is True


class TestRunTriageStage:
    """Tests for run_triage_stage."""

    @patch("assemblyzero.workflows.orchestrator.stages.detect_existing_artifacts")
    @patch("assemblyzero.workflows.orchestrator.stages.validate_artifact")
    def test_skips_when_artifact_exists(self, mock_validate, mock_detect):
        mock_detect.return_value = {"triage": "docs/lineage/305/issue-brief.md", "lld": None, "spec": None, "impl": None, "pr": None}
        mock_validate.return_value = True

        config = get_default_config()
        state = create_initial_state(305, config)
        new_state = run_triage_stage(state)

        assert new_state["stage_results"]["triage"]["status"] == "skipped"
        assert new_state["current_stage"] == "lld"

    @patch(
        "assemblyzero.workflows.orchestrator.stages._synthesize_brief_summary",
        return_value="A config file.",
    )
    @patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
    @patch("assemblyzero.workflows.orchestrator.stages.detect_existing_artifacts")
    def test_existing_issue_passes_without_authoring_workflow(
        self, mock_detect, mock_subprocess, _mock_synth, tmp_path
    ):
        """#1770: `--issue N` means the issue exists — triage persists the
        synthesized brief to the canonical location and passes. It must NOT
        invoke the issue-authoring workflow (which filed a duplicate GitHub
        issue per attempt) and must not depend on `issue_brief_path` (a key
        nothing sets). #2957: the brief helper runs for real (only gh and
        the summary model are faked), since it now writes the canonical
        file itself."""
        mock_detect.return_value = {
            "triage": None, "lld": None, "spec": None, "impl": None, "pr": None,
        }
        mock_subprocess.return_value = _gh_issue("feat: config file", "Body.")

        target = tmp_path / "boostgauge"
        target.mkdir()

        config = get_default_config()
        state = create_initial_state(7, config, target_repo=str(target))

        new_state = run_triage_stage(state)

        assert new_state["stage_results"]["triage"]["status"] == "passed"
        canonical = target / "docs" / "lineage" / "7" / "issue-brief.md"
        assert canonical.is_file(), "brief must persist to the skip-artifact path"
        assert "## Summary" in canonical.read_text(encoding="utf-8")
        assert new_state["stage_results"]["triage"]["artifact_path"] == str(canonical)

    @patch("assemblyzero.workflows.orchestrator.stages._fetch_issue_body_to_temp_brief")
    @patch("assemblyzero.workflows.orchestrator.stages.detect_existing_artifacts")
    def test_brief_synthesis_failure_still_fails_stage(
        self, mock_detect, mock_fetch, tmp_path
    ):
        """An unreachable/empty issue still fails triage loudly (#1770
        preserves the #1508 error path)."""
        mock_detect.return_value = {
            "triage": None, "lld": None, "spec": None, "impl": None, "pr": None,
        }
        mock_fetch.return_value = ("", "issue #7 body is empty")

        config = get_default_config()
        state = create_initial_state(7, config, target_repo=str(tmp_path))

        new_state = run_triage_stage(state)

        assert new_state["stage_results"]["triage"]["status"] == "failed"
        assert "empty" in new_state["stage_results"]["triage"]["error_message"]


class TestImplCompletenessGateHonesty:
    """#1779: a BLOCK verdict from the completeness gate must fail the
    stage — run 6 shipped a PR of untested code under a success banner."""

    def _run_impl(self, sub_result: dict, tmp_path):
        from assemblyzero.workflows.orchestrator.stages import run_impl_stage

        config = get_default_config()
        state = create_initial_state(
            4, config,
            target_repo=str(tmp_path / "target"),
            assemblyzero_root=str(tmp_path / "az"),
        )
        state["base_branch"] = "main"
        state["spec_path"] = str(tmp_path / "spec.md")
        (tmp_path / "spec.md").write_text("# spec")

        class _StubApp:
            def invoke(self, payload: dict, *args, **kwargs) -> dict:
                return sub_result

        class _StubGraph:
            def compile(self) -> _StubApp:
                return _StubApp()

        # The stubbed git cuts no worktree, so there is nothing to provision;
        # provisioning a worktree that is not there refuses (ADR 0236, #3585).
        with patch(
            "assemblyzero.workflows.orchestrator.stages.run_command",
            side_effect=_fake_git_absent_branch,
        ), patch(
            "assemblyzero.workflows.orchestrator.stages.provision_worktree",
            return_value=[],
        ), patch(
            "assemblyzero.workflows.testing.graph.build_testing_workflow",
            return_value=_StubGraph(),
        ):
            return run_impl_stage(state)

    def test_block_verdict_fails_stage(self, tmp_path):
        result_state = self._run_impl(
            {
                "error_message": "",
                "completeness_verdict": "BLOCK",
                "completeness_issues": [
                    {"message": "stub function detected"},
                    "trivial assertion",
                ],
            },
            tmp_path,
        )
        impl = result_state["stage_results"]["impl"]
        assert impl["status"] == "failed"
        assert "Completeness gate BLOCK" in impl["error_message"]
        assert "stub function detected" in impl["error_message"]

    def test_pass_verdict_still_passes(self, tmp_path):
        # `workflow_status` is required since #2677 and green measurement since #4602.
        result_state = self._run_impl(
            {
                "error_message": "",
                "completeness_verdict": "PASS",
                "workflow_status": "completed",
                "previous_green_failures": [],
            },
            tmp_path,
        )
        assert result_state["stage_results"]["impl"]["status"] == "passed"


class TestCompletionMustBeAsExplicitAsFailure:
    """#2677: the stage verdict is the workflow's own claim to have finished.

    run-issue384-044442's testing workflow stopped at N2.5 on an exhausted
    scaffolder, set no error, and the stage recorded `impl passed 3.5s` --
    with the red phase, the implementation loop, the green phase and the
    full-suite regression check all never run. A PR carrying an
    assertion-free stub and no code was opened and merged from that verdict.

    #1779 added the BLOCK check after one such escape and #2344 added the
    unresolved-failures check after another. Enumerating failure modes cannot
    terminate; this asks for the positive claim instead.
    """

    def _run_impl(self, sub_result: dict, tmp_path):
        return TestImplCompletenessGateHonesty()._run_impl(sub_result, tmp_path)

    def test_the_observed_shape_is_recorded_as_failed(self, tmp_path):
        """N2.5 exhaustion: empty error, nothing else set. The exact case."""
        result_state = self._run_impl({"error_message": ""}, tmp_path)
        impl = result_state["stage_results"]["impl"]

        assert impl["status"] == "failed"
        assert "without reaching N7 finalize" in impl["error_message"]

    def test_the_failure_names_the_phases_that_never_ran(self, tmp_path):
        result_state = self._run_impl({"error_message": ""}, tmp_path)
        message = result_state["stage_results"]["impl"]["error_message"]

        assert "Never ran:" in message
        for phase in ("red phase", "implementation", "green phase"):
            assert phase in message, message

    def test_a_completed_workflow_is_unaffected(self, tmp_path):
        result_state = self._run_impl(
            {
                "error_message": "",
                "workflow_status": "completed",
                "previous_green_failures": [],
            },
            tmp_path,
        )

        assert result_state["stage_results"]["impl"]["status"] == "passed"

    def test_a_completed_run_passes_whatever_its_phase_inventory(
        self, tmp_path
    ):
        """Completion plus green measurement passes whatever the prose phase inventory."""
        result_state = self._run_impl(
            {
                "error_message": "",
                "workflow_status": "completed",
                "previous_green_failures": [],
                "red_phase_output": "1 failed",
                "green_phase_output": "3 passed",
                "implementation_files": ["src/x.py"],
            },
            tmp_path,
        )

        assert result_state["stage_results"]["impl"]["status"] == "passed"

    def test_an_explicit_error_still_wins_and_keeps_its_own_words(
        self, tmp_path
    ):
        """The new check must not overwrite a diagnosis that already exists."""
        result_state = self._run_impl(
            {"error_message": "LLD could not be loaded"}, tmp_path
        )
        impl = result_state["stage_results"]["impl"]

        assert impl["status"] == "failed"
        assert impl["error_message"] == "LLD could not be loaded"
        assert "N7 finalize" not in impl["error_message"]

    def test_a_block_verdict_keeps_its_own_message(self, tmp_path):
        """#1779's check runs first and is more specific, so it survives."""
        result_state = self._run_impl(
            {
                "error_message": "",
                "completeness_verdict": "BLOCK",
                "completeness_issues": ["stub function detected"],
            },
            tmp_path,
        )
        message = result_state["stage_results"]["impl"]["error_message"]

        assert "Completeness gate BLOCK" in message
        assert "N7 finalize" not in message


class TestFormatStageTable:
    """#1785: the run summary is a per-stage table, not a banner."""

    def test_table_shows_verdicts_and_errors(self):
        from assemblyzero.workflows.orchestrator.graph import format_stage_table

        table = format_stage_table({
            "triage": {"status": "passed", "duration_seconds": 1.2,
                       "artifact_path": "docs/lineage/7/issue-brief.md",
                       "error_message": ""},
            "impl": {"status": "failed", "duration_seconds": 150.0,
                     "artifact_path": "",
                     "error_message": "Completeness gate BLOCK — stub"},
        })
        assert "triage" in table and "passed" in table
        assert "impl" in table and "failed" in table
        assert "Completeness gate BLOCK" in table
        # Stages that never ran still appear (honest blanks)
        assert "cleanup" in table


class TestImplWorktreeDoesNotPush:
    """#2339: worktree creation touches no remote.

    #1780 pushed the branch here to give checkpoint pushes an upstream. The
    operator ruled that checkpoints are local, so nothing before the pr stage
    needs an upstream, and this push goes with them.

    It is also the line that failed first in run-issue7-192332. A stale
    `origin/issue-7` rejected it non-fast-forward, no upstream was set, and
    every one of the four later checkpoint pushes failed with git's
    four-line set-upstream advice in the log. One rejected push, four
    misleading failures.
    """

    @patch("assemblyzero.workflows.orchestrator.stages.run_command")
    def test_worktree_creation_pushes_nothing(self, mock_run, tmp_path):
        from assemblyzero.workflows.orchestrator.stages import run_impl_stage

        mock_run.side_effect = _fake_git_absent_branch

        config = get_default_config()
        state = create_initial_state(
            4,
            config,
            target_repo=str(tmp_path / "target"),
            assemblyzero_root=str(tmp_path / "az"),
        )
        state["base_branch"] = "main"
        state["spec_path"] = str(tmp_path / "spec.md")
        (tmp_path / "spec.md").write_text("# spec")

        class _StubApp:
            def invoke(self, payload: dict, *args, **kwargs) -> dict:
                return {"error_message": ""}

        class _StubGraph:
            def compile(self) -> _StubApp:
                return _StubApp()

        with patch(
            "assemblyzero.workflows.testing.graph.build_testing_workflow",
            return_value=_StubGraph(),
        ):
            run_impl_stage(state)

        pushes = [
            c.args[0] for c in mock_run.call_args_list if "push" in c.args[0]
        ]
        assert pushes == [], (
            f"the impl stage must reach no remote; pushes: {pushes}"
        )


class TestWorktreeRemovalRetry:
    """#1781: transient Windows file locks — retry before declaring residue."""

    @patch("assemblyzero.workflows.orchestrator.stages.time.sleep")
    @patch("assemblyzero.workflows.testing.nodes.cleanup_helpers.get_worktree_branch", return_value=None)
    @patch("assemblyzero.workflows.testing.nodes.cleanup_helpers.remove_worktree")
    def test_lock_then_success_is_removed(self, mock_remove, _mock_branch, mock_sleep, tmp_path):
        from assemblyzero.workflows.orchestrator.stages import (
            _remove_orchestrator_worktrees,
        )

        target = tmp_path / "boostgauge"
        target.mkdir()
        # #2077: worktrees live under the repo's gitignored data/, not beside it.
        (target / "data" / "worktrees" / "7-lld").mkdir(parents=True)
        (target / "data" / "worktrees" / "7").mkdir(parents=True)

        # Each worktree: first attempt locked, second succeeds
        mock_remove.side_effect = [
            OSError("exit 128: file in use"), None,
            OSError("exit 128: file in use"), None,
        ]

        notes: list[str] = []
        _remove_orchestrator_worktrees(str(target), 7, lld_merged=False, notes=notes)

        joined = "\n".join(notes)
        assert "removed LLD worktree" in joined
        assert "removed impl worktree" in joined
        assert "residue" not in joined
        assert mock_remove.call_count == 4

    @patch("assemblyzero.workflows.orchestrator.stages.time.sleep")
    @patch("assemblyzero.workflows.testing.nodes.cleanup_helpers.remove_worktree")
    def test_persistent_lock_raises_after_retries(
        self, mock_remove, mock_sleep, tmp_path
    ):
        """#4602: persistent lock after 5 retries raises loudly instead of passing cleanup."""
        from assemblyzero.workflows.orchestrator.stages import (
            _remove_orchestrator_worktrees,
        )

        target = tmp_path / "boostgauge"
        target.mkdir()
        (target / "data" / "worktrees" / "7").mkdir(parents=True)  # #2077

        mock_remove.side_effect = OSError("exit 128: file in use")

        notes: list[str] = []
        with pytest.raises(RuntimeError, match="not removed after retries"):
            _remove_orchestrator_worktrees(str(target), 7, lld_merged=False, notes=notes)

        assert mock_remove.call_count == 5  # #1783: 5 backoff attempts, then loud failure


class TestStageRunners:
    """Tests for STAGE_RUNNERS mapping."""

    def test_all_stages_have_runners(self):
        from assemblyzero.workflows.orchestrator.state import STAGE_ORDER
        for stage in STAGE_ORDER:
            assert stage in STAGE_RUNNERS, f"Missing runner for stage: {stage}"


class TestRunImplStageRepoRoot:
    """Closes #1504. The impl stage carved a worktree but plumbed
    repo_root=target_repo (not the worktree). Testing workflow wrote
    files to target_repo; issue-{N} branch stayed empty; pr stage
    halted with "No commits between main and issue-N."
    """

    # The stubbed git cuts no worktree, so there is nothing to provision;
    # provisioning a worktree that is not there refuses (ADR 0236, #3585).
    @patch("assemblyzero.workflows.orchestrator.stages.provision_worktree", return_value=[])
    @patch("assemblyzero.workflows.orchestrator.stages.run_command")
    def test_impl_invokes_testing_with_repo_root_eq_worktree(
        self, mock_run, _no_provisioning, tmp_path,
    ):
        from assemblyzero.workflows.orchestrator.stages import run_impl_stage

        # subprocess.run is mocked; treat show-ref as branch absent (rc=1) and all other calls as no-ops.
        mock_run.side_effect = _fake_git_absent_branch

        config = get_default_config()
        state = create_initial_state(
            4,
            config,
            target_repo=str(tmp_path / "target"),
            assemblyzero_root=str(tmp_path / "az"),
        )
        state["base_branch"] = "main"
        # spec_path needs to look real to the impl stage
        state["spec_path"] = str(tmp_path / "spec.md")
        (tmp_path / "spec.md").write_text("# spec")

        captured: dict[str, dict] = {}

        class _StubApp:
            def invoke(self, payload: dict, *args, **kwargs) -> dict:
                captured["payload"] = payload
                # Pretend the testing workflow succeeded.
                return {"error_message": ""}

        class _StubGraph:
            def compile(self) -> _StubApp:
                return _StubApp()

        with patch(
            "assemblyzero.workflows.testing.graph.build_testing_workflow",
            return_value=_StubGraph(),
        ):
            run_impl_stage(state)

        payload = captured.get("payload", {})
        worktree_path = payload.get("worktree_path", "")
        repo_root = payload.get("repo_root", "")
        original_repo_root = payload.get("original_repo_root", "")
        assert worktree_path, "worktree_path must be set"
        assert repo_root == worktree_path, (
            f"repo_root must equal worktree_path so the testing workflow "
            f"writes into the worktree; got repo_root={repo_root!r}, "
            f"worktree_path={worktree_path!r}"
        )
        assert original_repo_root == str(tmp_path / "target"), (
            "original_repo_root must remain the target_repo so the LLD "
            "fallback at load_lld.py:815 can find the spec"
        )


class TestLldStageBaseBranchThreading:
    """#1755: the lld stage must thread base_branch into the requirements
    graph's invoke payload so the LLD PR targets the attempt branch."""

    @patch("assemblyzero.workflows.orchestrator.stages.run_command")
    def test_lld_invoke_payload_carries_base_branch(self, mock_run, tmp_path):
        from assemblyzero.workflows.orchestrator.stages import run_lld_stage

        out = MagicMock()
        out.stdout = ""
        out.stderr = ""
        out.returncode = 0
        mock_run.return_value = out

        config = get_default_config()
        target_dir = tmp_path / "target"
        target_dir.mkdir(parents=True)
        state = create_initial_state(
            7,
            config,
            target_repo=str(target_dir),
            assemblyzero_root=str(tmp_path / "az"),
        )
        state["base_branch"] = "speedrun-attempt-1"

        captured: dict[str, dict] = {}
        final_lld = target_dir / "docs" / "lld" / "active" / "LLD-007.md"
        final_lld.parent.mkdir(parents=True)
        final_lld.write_text("# LLD")

        result = {
            "error_message": "",
            "final_lld_path": str(final_lld),
            "lld_status": "APPROVED",
        }

        class _StubApp:
            # #2245: the lld stage streams through invoke_with_budget under a
            # derived step budget. invoke stays for any caller that still uses it.
            def invoke(self, payload: dict, *args, **kwargs) -> dict:
                captured["payload"] = payload
                return result

            def stream(self, payload: dict, *args, **kwargs):
                captured["payload"] = payload
                yield result

        class _StubGraph:
            def compile(self) -> _StubApp:
                return _StubApp()

        with patch(
            "assemblyzero.workflows.requirements.graph.create_requirements_graph",
            return_value=_StubGraph(),
        ), patch(
            "assemblyzero.workflows.orchestrator.stages.fetch_issue_body",
            return_value="issue body",
        ):
            run_lld_stage(state)

        payload = captured.get("payload", {})
        assert payload.get("base_branch") == "speedrun-attempt-1", (
            "lld stage must thread the pipeline's base_branch into the "
            f"requirements graph payload; got {payload.get('base_branch')!r}"
        )


class TestRunPrStage:
    """run_pr_stage must emit a pr-sentinel-compliant PR (Closes #1366), landed
    through the fleet merge driver (#3717).

    pr-sentinel validates the PR *body* for ``Closes #N``; the universal rule
    also requires it in the title. The head branch must be the branch actually
    checked out in the worktree, not a hardcoded ``issue-{N}``. Since #3717 the
    stage hands those to ``merge_driver.land`` and calls no gh, and pushes
    nothing itself.
    """

    @staticmethod
    def _land(worktree_branch, tmp_path, state, *, branch_lookup=None):
        """Run the stage with the driver stubbed; return (new_state, land kwargs, commands)."""
        from assemblyzero.core import merge_driver
        from assemblyzero.workflows.orchestrator import stages as stages_mod

        commands: list[list[str]] = []
        landed: dict = {}

        def fake_run(cmd, *args, **kwargs):
            commands.append(list(cmd))
            out = MagicMock()
            out.returncode = 0
            out.stderr = ""
            out.stdout = f"{worktree_branch}\n" if cmd[:2] == ["git", "rev-parse"] else ""
            return out

        def fake_land(**kwargs):
            landed.update(kwargs)
            landed["body"] = Path(kwargs["body_file"]).read_text(encoding="utf-8")
            return merge_driver.Landing(pr_number=9999, squash_sha="abc1234", output="")

        state.setdefault("target_repo", str(tmp_path))
        state["target_repo"] = state["target_repo"] or str(tmp_path)
        with patch.object(stages_mod, "run_command", side_effect=fake_run), \
             patch.object(stages_mod, "_reconcile_stale_remote_branch", return_value=""), \
             patch.object(stages_mod, "_pr_url_for", return_value="https://github.com/o/r/pull/9999"), \
             patch.object(merge_driver, "land", side_effect=fake_land):
            new_state = run_pr_stage(state)
        return new_state, landed, commands

    def test_pr_body_title_carry_closes_and_branch_matches_worktree(self, tmp_path):
        issue = 1366
        worktree_branch = "1366-pr-stage-closes-ref"
        state = create_initial_state(issue, get_default_config(), target_repo=str(tmp_path))
        state["worktree_path"] = str(tmp_path / "AssemblyZero-1366")
        state["base_branch"] = "main"

        new_state, landed, commands = self._land(worktree_branch, tmp_path, state)

        assert new_state["stage_results"]["pr"]["status"] == "passed"
        assert f"Closes #{issue}" in landed["body"], landed["body"]
        assert f"Closes #{issue}" in landed["title"], landed["title"]
        assert landed["branch"] == worktree_branch
        assert landed["branch"] != f"issue-{issue}"
        assert landed["base"] == "main"
        assert landed["issue"] == issue
        # #3717: the driver pushes and opens the PR; the stage does neither.
        assert not [c for c in commands if c[:2] == ["git", "push"]], commands
        assert not [c for c in commands if c[:1] == ["gh"]], commands

    def test_pr_body_says_what_the_adversarial_review_did(self, tmp_path):
        """#2926: the impl stage writes `adversarial_summary` and the pr stage
        puts it on the PR, so a review that did not run is visible where the
        work is judged. With no summary in state (a run that never reached
        N7.5), the body says the step was not reached rather than nothing."""

        def body_for(summary):
            state = create_initial_state(2926, get_default_config(), target_repo=str(tmp_path))
            state["worktree_path"] = str(tmp_path / "AssemblyZero-2926")
            state["base_branch"] = "main"
            if summary is not None:
                state["adversarial_summary"] = summary
            _, landed, _ = self._land("2926-transport", tmp_path, state)
            return landed["body"]

        skipped = (
            "Adversarial review (N7.5): did not run: "
            "Gemini call failed: API key not valid"
        )
        assert skipped in body_for(skipped)
        assert "Adversarial review (N7.5): did not reach this step" in body_for(None)

    def test_pr_base_is_attempt_branch_from_state(self, tmp_path):
        """#1755 attempt-branch model: the impl PR targets the integration
        branch captured at pipeline start, never a hardcoded main."""
        state = create_initial_state(7, get_default_config(), target_repo=str(tmp_path))
        state["worktree_path"] = str(tmp_path / "boostgauge-7")
        state["base_branch"] = "speedrun-attempt-1"

        new_state, landed, _ = self._land("issue-7", tmp_path, state)

        assert new_state["stage_results"]["pr"]["status"] == "passed"
        assert landed["base"] == "speedrun-attempt-1", (
            f"impl PR must target the attempt branch — got {landed['base']!r}"
        )

    @patch("assemblyzero.workflows.orchestrator.stages.current_branch")
    def test_pr_base_detected_when_state_predates_key(self, mock_branch, tmp_path):
        """Persisted states from before #1755 lack base_branch — the pr
        stage detects it from the target repo instead of assuming main."""
        mock_branch.return_value = "speedrun-attempt-3"
        state = create_initial_state(7, get_default_config(), target_repo=str(tmp_path))
        state["worktree_path"] = str(tmp_path / "boostgauge-7")
        state.pop("base_branch", None)

        _, landed, _ = self._land("issue-7", tmp_path, state)

        mock_branch.assert_called_once_with(str(tmp_path))
        assert landed["base"] == "speedrun-attempt-3"


class TestMakeStageResultTransient:
    """Tests for transient field plumbing through _make_stage_result. Closes #1463."""

    def test_transient_omitted_by_default(self):
        from assemblyzero.workflows.orchestrator.stages import _make_stage_result

        result = _make_stage_result(status="failed", error_message="boom")
        assert "transient" not in result

    def test_transient_false_recorded(self):
        from assemblyzero.workflows.orchestrator.stages import _make_stage_result

        result = _make_stage_result(status="failed", transient=False)
        assert result["transient"] is False

    def test_transient_true_recorded(self):
        from assemblyzero.workflows.orchestrator.stages import _make_stage_result

        result = _make_stage_result(status="failed", transient=True)
        assert result["transient"] is True


class TestIsNonTransientHalt:
    """Tests for the sub-workflow halt detection helper. Closes #1463."""

    def test_recovery_plan_path_set_means_halt(self):
        from assemblyzero.workflows.orchestrator.stages import _is_non_transient_halt

        assert _is_non_transient_halt({"recovery_plan_path": "/tmp/recovery.json"}) is True

    def test_no_recovery_plan_path_means_not_halt(self):
        from assemblyzero.workflows.orchestrator.stages import _is_non_transient_halt

        assert _is_non_transient_halt({}) is False
        assert _is_non_transient_halt({"recovery_plan_path": ""}) is False

    def test_other_state_fields_ignored(self):
        from assemblyzero.workflows.orchestrator.stages import _is_non_transient_halt

        assert _is_non_transient_halt({"error_message": "foo"}) is False


class TestClassifyHaltTransience:
    """Reads the recovery plan JSON to classify transience. Closes #1478."""

    def test_no_recovery_plan_returns_none(self):
        from assemblyzero.workflows.orchestrator.stages import _classify_halt_transience

        assert _classify_halt_transience({}) is None
        assert _classify_halt_transience({"recovery_plan_path": ""}) is None

    def test_transient_true_in_plan_returns_true(self, tmp_path):
        import json

        from assemblyzero.workflows.orchestrator.stages import _classify_halt_transience

        plan = tmp_path / "rp.json"
        plan.write_text(json.dumps({
            "error_type": "quota_exhausted",
            "is_transient": True,
        }), encoding="utf-8")
        assert _classify_halt_transience({"recovery_plan_path": str(plan)}) is True

    def test_transient_false_in_plan_returns_false(self, tmp_path):
        import json

        from assemblyzero.workflows.orchestrator.stages import _classify_halt_transience

        plan = tmp_path / "rp.json"
        plan.write_text(json.dumps({
            "error_type": "max_iterations_reached",
            "is_transient": False,
        }), encoding="utf-8")
        assert _classify_halt_transience({"recovery_plan_path": str(plan)}) is False

    def test_unreadable_plan_conservatively_returns_false(self, tmp_path):
        """If the halt happened but the plan file is missing or malformed,
        treat as non-transient (skip retry) — the operator's resume hint
        is still the right recovery path."""
        from assemblyzero.workflows.orchestrator.stages import _classify_halt_transience

        missing = tmp_path / "missing.json"
        assert _classify_halt_transience({"recovery_plan_path": str(missing)}) is False

        bad = tmp_path / "bad.json"
        bad.write_text("not valid json{", encoding="utf-8")
        assert _classify_halt_transience({"recovery_plan_path": str(bad)}) is False

    def test_is_transient_missing_defaults_to_false(self, tmp_path):
        """A recovery plan without an is_transient field is treated as
        non-transient (conservative default)."""
        import json

        from assemblyzero.workflows.orchestrator.stages import _classify_halt_transience

        plan = tmp_path / "rp.json"
        plan.write_text(json.dumps({"error_type": "unknown"}), encoding="utf-8")
        assert _classify_halt_transience({"recovery_plan_path": str(plan)}) is False


class TestRunStageNodeRetrySkip:
    """Tests that _run_stage_node skips retry on non-transient failures.

    Closes #1463. The smoke build burned ~24 Gemini calls retrying a halt
    that printed `Transient: No`; the retry loop now reads the transient
    field and breaks out instead of running the sub-workflow twice more.
    """

    def _make_state(self):
        config = get_default_config()
        state = create_initial_state(305, config)
        state["current_stage"] = "triage"
        return state

    def test_non_transient_failure_skips_retry(self):
        from assemblyzero.workflows.orchestrator import graph as graph_mod

        call_count = {"n": 0}

        def fake_runner(s):
            call_count["n"] += 1
            new_state = dict(s)
            new_state["stage_results"] = {
                "triage": {
                    "status": "failed",
                    "error_message": "halted",
                    "duration_seconds": 0.0,
                    "attempts": 1,
                    "transient": False,
                }
            }
            return new_state

        with patch.dict(graph_mod.STAGE_RUNNERS, {"triage": fake_runner}, clear=False), \
             patch("assemblyzero.workflows.orchestrator.graph.save_orchestration_state"):
            result = graph_mod._run_stage_node(self._make_state())

        assert call_count["n"] == 1, "non-transient failure must not be retried"
        assert result["stage_results"]["triage"]["status"] == "failed"

    def test_transient_failure_retries_up_to_max(self):
        from assemblyzero.workflows.orchestrator import graph as graph_mod

        call_count = {"n": 0}

        def fake_runner(s):
            call_count["n"] += 1
            new_state = dict(s)
            new_state["stage_results"] = {
                "triage": {
                    "status": "failed",
                    "error_message": "transient",
                    "duration_seconds": 0.0,
                    "attempts": 1,
                    "transient": True,
                }
            }
            return new_state

        with patch.dict(graph_mod.STAGE_RUNNERS, {"triage": fake_runner}, clear=False), \
             patch("assemblyzero.workflows.orchestrator.graph.save_orchestration_state"), \
             patch("assemblyzero.workflows.orchestrator.graph.time.sleep"):
            result = graph_mod._run_stage_node(self._make_state())

        assert call_count["n"] == 3, "transient failure must retry up to max_retries"
        assert result["stage_results"]["triage"]["status"] == "failed"

    def test_failure_without_transient_field_retries_as_today(self):
        """Backward-compat: absent transient field preserves the current
        retry behavior so non-halt failure paths (e.g. gh CLI flakes) keep
        their retry budget."""
        from assemblyzero.workflows.orchestrator import graph as graph_mod

        call_count = {"n": 0}

        def fake_runner(s):
            call_count["n"] += 1
            new_state = dict(s)
            new_state["stage_results"] = {
                "triage": {
                    "status": "failed",
                    "error_message": "no transient field",
                    "duration_seconds": 0.0,
                    "attempts": 1,
                }
            }
            return new_state

        with patch.dict(graph_mod.STAGE_RUNNERS, {"triage": fake_runner}, clear=False), \
             patch("assemblyzero.workflows.orchestrator.graph.save_orchestration_state"), \
             patch("assemblyzero.workflows.orchestrator.graph.time.sleep"):
            result = graph_mod._run_stage_node(self._make_state())

        assert call_count["n"] == 3, "absent transient field defaults to retry-as-today"
        assert result["stage_results"]["triage"]["status"] == "failed"

    def test_passed_status_does_not_retry(self):
        from assemblyzero.workflows.orchestrator import graph as graph_mod

        call_count = {"n": 0}

        def fake_runner(s):
            call_count["n"] += 1
            new_state = dict(s)
            new_state["stage_results"] = {
                "triage": {
                    "status": "passed",
                    "artifact_path": "/tmp/brief.md",
                    "duration_seconds": 0.0,
                    "attempts": 1,
                }
            }
            return new_state

        with patch.dict(graph_mod.STAGE_RUNNERS, {"triage": fake_runner}, clear=False), \
             patch("assemblyzero.workflows.orchestrator.graph.save_orchestration_state"):
            result = graph_mod._run_stage_node(self._make_state())

        assert call_count["n"] == 1
        assert result["stage_results"]["triage"]["status"] == "passed"


class TestTriageBriefSynthesis:
    """#1508: Triage stage synthesizes a brief from the GitHub issue body
    when no operator-authored brief exists at docs/lineage/{N}/issue-brief.md.

    Pre-fix: the triage sub-workflow's `_load_brief` halted with "No brief
    file specified" in 0 seconds because `brief_file` wasn't threaded into
    the sub-workflow state. This hit every external smoke build on a fresh
    issue with no pre-authored brief (first observed on Chiron #37).
    """

    @patch(
        "assemblyzero.workflows.orchestrator.stages._synthesize_brief_summary",
        return_value="Concise summary of the fresh issue.",
    )
    @patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
    @patch("assemblyzero.workflows.orchestrator.stages.detect_existing_artifacts")
    def test_triage_fetches_issue_body_when_no_brief_exists(
        self, mock_detect, mock_subprocess, _mock_synth, tmp_path
    ):
        """When no brief on disk: fetch the issue body, synthesize a brief,
        persist it to the canonical skip-artifact path, and PASS.

        #1770 rewrote the tail of this flow: the issue-authoring
        sub-workflow is no longer invoked from triage (it filed duplicate
        GitHub issues and its result was checked against a key nothing
        sets), so this test now pins the persist-and-pass contract."""
        import json as _json

        # No existing artifact at docs/lineage/{N}/issue-brief.md
        mock_detect.return_value = {k: None for k in ("triage", "lld", "spec", "impl", "pr")}

        # Mock `gh issue view` returning a non-empty body
        gh_result = MagicMock()
        gh_result.returncode = 0
        gh_result.stdout = _json.dumps({
            "title": "Fresh issue from GitHub",
            "body": "Body content the operator never pre-authored a Michelle-voice brief for.",
        })
        gh_result.stderr = ""
        mock_subprocess.return_value = gh_result

        target = tmp_path / "target-repo"
        target.mkdir()
        state = create_initial_state(
            37, get_default_config(),
            target_repo=str(target),
            assemblyzero_root="/fake/projects/AssemblyZero",
        )

        result = run_triage_stage(state)

        # gh was called for the right issue against the right cwd
        gh_calls = [
            c for c in mock_subprocess.call_args_list
            if c[0][0][:3] == ["gh", "issue", "view"]
        ]
        assert gh_calls, "gh issue view must be called"
        args = gh_calls[0][0][0]
        assert args[:4] == ["gh", "issue", "view", "37"]
        assert gh_calls[0][1]["cwd"] == str(target)

        # #1770: stage passes; brief persisted to the canonical location
        triage_result = result["stage_results"]["triage"]
        assert triage_result["status"] == "passed"
        canonical = target / "docs" / "lineage" / "37" / "issue-brief.md"
        assert canonical.is_file()
        content = canonical.read_text(encoding="utf-8")
        assert "Fresh issue from GitHub" in content
        assert "Body content the operator never pre-authored" in content
        assert triage_result["artifact_path"] == str(canonical)

    @patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
    @patch("assemblyzero.workflows.orchestrator.stages.detect_existing_artifacts")
    def test_triage_fails_gracefully_when_gh_issue_fetch_errors(
        self, mock_detect, mock_subprocess,
    ):
        """When gh fails (issue doesn't exist, network, etc.): stage halts
        with a clear error pointing at the workaround, NOT silently calls
        the sub-workflow with empty brief_file."""
        mock_detect.return_value = {k: None for k in ("triage", "lld", "spec", "impl", "pr")}

        gh_result = MagicMock()
        gh_result.returncode = 1
        gh_result.stdout = ""
        gh_result.stderr = "GraphQL: Could not resolve to an Issue"
        mock_subprocess.return_value = gh_result

        state = create_initial_state(
            99999, get_default_config(),
            target_repo="/fake/projects/Chiron",
            assemblyzero_root="/fake/projects/AssemblyZero",
        )

        result = run_triage_stage(state)

        assert result["stage_results"]["triage"]["status"] == "failed"
        err = result["stage_results"]["triage"]["error_message"]
        assert "cannot synthesize brief" in err
        # Points the operator at the workaround
        assert "docs/lineage/99999/issue-brief.md" in err


class TestSynthesizeBriefSummary:
    """#1530: _synthesize_brief_summary prepends an AI-generated summary to
    the auto-synthesized brief so issues start with a concise overview, not
    raw GitHub issue text.

    All tests mock the provider so no real API/CLI calls are made.
    """

    def _mock_provider(self, response: str | None = None, succeed: bool = True):
        """Build a MagicMock LLMCallResult-returning provider."""
        from assemblyzero.core.llm_provider import LLMCallResult

        result = LLMCallResult(
            success=succeed,
            response=response,
            raw_response=response,
            error_message=None if succeed else "mock error",
            provider="mock",
            model_used="haiku",
            duration_ms=10,
            attempts=1,
        )
        provider = MagicMock()
        provider.invoke.return_value = result
        return provider

    @patch("assemblyzero.workflows.orchestrator.stages.get_provider")
    def test_returns_summary_on_success(self, mock_get_provider):
        """When the model returns a non-empty response, the summary is returned."""
        from assemblyzero.workflows.orchestrator.stages import _synthesize_brief_summary

        expected = "This issue asks for a new summary section in the auto-synthesized brief."
        mock_get_provider.return_value = self._mock_provider(response=expected)

        result = _synthesize_brief_summary("Add summary to briefs", "Detailed description here.")
        assert result == expected

    @patch("assemblyzero.workflows.orchestrator.stages.get_provider")
    def test_raises_loudly_on_model_failure(self, mock_get_provider):
        """#4602: When the model call fails, _synthesize_brief_summary raises loudly."""
        from assemblyzero.workflows.orchestrator.stages import _synthesize_brief_summary

        mock_get_provider.return_value = self._mock_provider(response=None, succeed=False)

        with pytest.raises(RuntimeError, match="Brief summary synthesis returned empty/failure"):
            _synthesize_brief_summary("Some issue", "Some body")

    @patch("assemblyzero.workflows.orchestrator.stages.get_provider")
    def test_raises_loudly_on_empty_response(self, mock_get_provider):
        """#4602: When the model returns empty/whitespace, _synthesize_brief_summary raises loudly."""
        from assemblyzero.workflows.orchestrator.stages import _synthesize_brief_summary

        mock_get_provider.return_value = self._mock_provider(response="   ")

        with pytest.raises(RuntimeError, match="Brief summary synthesis returned empty/failure"):
            _synthesize_brief_summary("Some issue", "Some body")

    @patch("assemblyzero.workflows.orchestrator.stages.get_provider")
    def test_raises_loudly_on_provider_exception(self, mock_get_provider):
        """#4602: When get_provider raises, _synthesize_brief_summary raises loudly."""
        from assemblyzero.workflows.orchestrator.stages import _synthesize_brief_summary

        mock_get_provider.side_effect = RuntimeError("claude not found")

        with pytest.raises(RuntimeError, match="claude not found"):
            _synthesize_brief_summary("Some issue", "Some body")

    @patch("assemblyzero.workflows.orchestrator.stages.get_provider")
    def test_uses_the_triage_summary_seat(self, mock_get_provider):
        """#3563: the provider is the `orchestrator.triage_summary` seat of the
        profile in hand: Gemini by default, `claude:haiku` under `claude.toml`
        (the model this call hardcoded before profiles)."""
        from assemblyzero.core.seats import builtin_path, load_profile, using_profile
        from assemblyzero.workflows.orchestrator.stages import _synthesize_brief_summary

        mock_get_provider.return_value = self._mock_provider(response="A summary.")
        _synthesize_brief_summary("Title", "Body")
        assert mock_get_provider.call_args.args[0] == "gemini:3.1-pro"

        with using_profile(load_profile(builtin_path("claude"))):
            _synthesize_brief_summary("Title", "Body")
        assert mock_get_provider.call_args.args[0] == "claude:haiku"


class TestFetchIssueBriefWithSummary:
    """#1530: _fetch_issue_body_to_temp_brief writes a ## Summary section when
    _synthesize_brief_summary returns non-empty, and falls back to the raw
    title+body passthrough when synthesis fails.
    """

    def _make_gh_result(self, title: str, body: str) -> MagicMock:
        import json as _json
        gh = MagicMock()
        gh.returncode = 0
        gh.stdout = _json.dumps({"title": title, "body": body})
        gh.stderr = ""
        return gh

    @patch("assemblyzero.workflows.orchestrator.stages._synthesize_brief_summary")
    @patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
    def test_brief_contains_summary_section_when_synthesis_succeeds(
        self, mock_subprocess, mock_synthesize, tmp_path,
    ):
        """When synthesis returns text, the temp brief contains ## Summary and ## Issue detail."""
        from assemblyzero.workflows.orchestrator.stages import (
            _fetch_issue_body_to_temp_brief,
        )

        issue_body = "The raw issue body describing the change needed."
        generated_summary = "This is the generated 2-sentence summary."
        mock_subprocess.return_value = self._make_gh_result("My Issue Title", issue_body)
        mock_synthesize.return_value = generated_summary

        temp_path, err = _fetch_issue_body_to_temp_brief(42, str(tmp_path))
        assert not err, f"unexpected error: {err}"
        assert temp_path

        content = Path(temp_path).read_text(encoding="utf-8")
        assert "## Summary" in content, "brief must contain ## Summary section"
        assert generated_summary in content, "generated summary text must be in brief"
        assert "## Issue detail" in content, "brief must contain ## Issue detail section"
        assert issue_body in content, "original issue body must be in ## Issue detail"

    @patch("assemblyzero.workflows.orchestrator.stages._synthesize_brief_summary")
    @patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
    def test_brief_fails_when_synthesis_raises(
        self, mock_subprocess, mock_synthesize,
    ):
        """#4602: When synthesis fails, _fetch_issue_body_to_temp_brief propagates the error instead of raw passthrough."""
        from assemblyzero.workflows.orchestrator.stages import (
            _fetch_issue_body_to_temp_brief,
        )

        issue_body = "The raw issue body."
        mock_subprocess.return_value = self._make_gh_result("My Issue Title", issue_body)
        mock_synthesize.side_effect = RuntimeError("summary provider down")

        with pytest.raises(RuntimeError, match="summary provider down"):
            _fetch_issue_body_to_temp_brief(42, "/fake/repo")

    @patch("assemblyzero.workflows.orchestrator.stages._synthesize_brief_summary")
    @patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
    def test_issue_detail_section_labels_body_when_synthesis_succeeds(
        self, mock_subprocess, mock_synthesize, tmp_path,
    ):
        """The ## Issue detail section must immediately precede the original body text."""
        from assemblyzero.workflows.orchestrator.stages import (
            _fetch_issue_body_to_temp_brief,
        )

        issue_body = "Specific body text to locate in ## Issue detail."
        mock_subprocess.return_value = self._make_gh_result("Title", issue_body)
        mock_synthesize.return_value = "A concise summary."

        temp_path, err = _fetch_issue_body_to_temp_brief(1530, str(tmp_path))
        assert not err
        content = Path(temp_path).read_text(encoding="utf-8")
        # ## Issue detail section must appear before the body
        detail_idx = content.index("## Issue detail")
        body_idx = content.index(issue_body)
        assert detail_idx < body_idx, "## Issue detail heading must precede the body text"


class TestTriageBriefStaysOutOfTheSystemTemp:
    """#4709 T1: the triage brief a test makes lands under its tmp_path, and
    the system's temporary directory gains no ``orchestrator-issue-*.md``.
    Since #2957 it holds with or without the module's autouse redirect."""

    @patch("assemblyzero.workflows.orchestrator.stages._synthesize_brief_summary")
    @patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
    def test_the_brief_lands_under_tmp_path_and_not_in_the_system_temp(
        self, mock_subprocess, mock_synthesize, tmp_path,
    ):
        import json as _json

        from assemblyzero.workflows.orchestrator.stages import (
            _fetch_issue_body_to_temp_brief,
        )

        gh = MagicMock()
        gh.returncode = 0
        gh.stdout = _json.dumps({"title": "Title", "body": "Body."})
        gh.stderr = ""
        mock_subprocess.return_value = gh
        mock_synthesize.return_value = "A concise summary."
        pattern = "orchestrator-issue-4709-*.md"
        before = set(SYSTEM_TEMP.glob(pattern))

        temp_path, err = _fetch_issue_body_to_temp_brief(4709, str(tmp_path))

        assert not err, err
        assert Path(temp_path).is_relative_to(tmp_path), temp_path
        # #2957: the brief's name is now its canonical address in the target
        # repo, not a temp-file prefix.
        assert Path(temp_path) == tmp_path / "docs" / "lineage" / "4709" / "issue-brief.md"
        assert set(SYSTEM_TEMP.glob(pattern)) == before


def _gh_issue(title: str, body: str) -> MagicMock:
    import json as _json

    gh = MagicMock()
    gh.returncode = 0
    gh.stdout = _json.dumps({"title": title, "body": body})
    gh.stderr = ""
    return gh


def _refuse_the_system_temp(monkeypatch) -> None:
    """Undo the module's autouse redirect and make any use of the system's
    temporary directory raise, so a test proves the code never reaches it
    rather than having its writes sent somewhere harmless (#2957)."""

    def refused(*_a, **_kw):
        raise AssertionError("the triage brief must not use the system temp")

    monkeypatch.setattr(tempfile, "tempdir", str(SYSTEM_TEMP))
    monkeypatch.setattr(tempfile, "mkstemp", refused)
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", refused)
    monkeypatch.setattr(tempfile, "gettempdir", refused)


class TestTriageBriefIsWrittenUnderTheTargetRepo2957:
    """#2957: the triage brief is written straight to the target repo's
    ``docs/lineage/{N}/issue-brief.md``, never the OS temp directory, and a
    write that cannot happen fails the stage loudly with no address in a
    swept directory."""

    @patch(
        "assemblyzero.workflows.orchestrator.stages._synthesize_brief_summary",
        return_value="A concise summary.",
    )
    @patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
    def test_the_brief_is_written_to_the_canonical_path_without_the_system_temp(
        self, mock_subprocess, _mock_synth, tmp_path, monkeypatch,
    ):
        from assemblyzero.workflows.orchestrator.stages import (
            _fetch_issue_body_to_temp_brief,
        )

        mock_subprocess.return_value = _gh_issue("Title 2957", "Body 2957.")
        pattern = "orchestrator-issue-2957-*"
        before = set(SYSTEM_TEMP.glob(pattern))
        _refuse_the_system_temp(monkeypatch)

        brief_path, err = _fetch_issue_body_to_temp_brief(2957, str(tmp_path))

        canonical = tmp_path / "docs" / "lineage" / "2957" / "issue-brief.md"
        assert err == ""
        assert brief_path == str(canonical)
        content = canonical.read_text(encoding="utf-8")
        assert "# Title 2957" in content
        assert "## Summary\nA concise summary." in content
        assert "Body 2957." in content
        assert sorted(p.name for p in canonical.parent.iterdir()) == ["issue-brief.md"]
        assert set(SYSTEM_TEMP.glob(pattern)) == before

    @patch(
        "assemblyzero.workflows.orchestrator.stages._synthesize_brief_summary",
        return_value="A concise summary.",
    )
    @patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
    def test_a_brief_that_cannot_be_written_is_an_error_and_an_alert(
        self, mock_subprocess, _mock_synth, tmp_path, monkeypatch,
    ):
        from assemblyzero.workflows.orchestrator.stages import (
            _fetch_issue_body_to_temp_brief,
        )

        mock_subprocess.return_value = _gh_issue("Title", "Body.")
        (tmp_path / "docs").write_text("a file where a directory belongs", encoding="utf-8")
        _refuse_the_system_temp(monkeypatch)

        with patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert:
            brief_path, err = _fetch_issue_body_to_temp_brief(2957, str(tmp_path))

        canonical = tmp_path / "docs" / "lineage" / "2957" / "issue-brief.md"
        assert brief_path == ""
        assert str(canonical) in err
        mock_alert.assert_called_once()

    @patch(
        "assemblyzero.workflows.orchestrator.stages._synthesize_brief_summary",
        return_value="A concise summary.",
    )
    @patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
    def test_an_interrupted_rename_leaves_no_staging_file(
        self, mock_subprocess, _mock_synth, tmp_path, monkeypatch,
    ):
        from assemblyzero.workflows.orchestrator import stages

        mock_subprocess.return_value = _gh_issue("Title", "Body.")
        _refuse_the_system_temp(monkeypatch)

        with (
            patch.object(stages.os, "replace", side_effect=OSError("rename refused")),
            patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert,
        ):
            brief_path, err = stages._fetch_issue_body_to_temp_brief(2957, str(tmp_path))

        lineage = tmp_path / "docs" / "lineage" / "2957"
        assert brief_path == ""
        assert "rename refused" in err
        assert list(lineage.iterdir()) == []
        mock_alert.assert_called_once()

    @patch(
        "assemblyzero.workflows.orchestrator.stages._synthesize_brief_summary",
        return_value="A concise summary.",
    )
    @patch("assemblyzero.workflows.orchestrator.stages.subprocess.run")
    @patch("assemblyzero.workflows.orchestrator.stages.detect_existing_artifacts")
    def test_an_unwritable_target_fails_the_stage_with_no_temp_address(
        self, mock_detect, mock_subprocess, _mock_synth, tmp_path,
        temp_files_stay_under_tmp_path,
    ):
        """Already met before #2957's repair (run_triage_stage failed the
        stage and alerted when the copy raised); pinned so it stays met."""
        mock_detect.return_value = {k: None for k in ("triage", "lld", "spec", "impl", "pr")}
        mock_subprocess.return_value = _gh_issue("Title", "Body.")
        target = tmp_path / "target"
        target.mkdir()
        (target / "docs").write_text("a file where a directory belongs", encoding="utf-8")
        state = create_initial_state(2957, get_default_config(), target_repo=str(target))

        with patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert:
            result = run_triage_stage(state)

        triage = result["stage_results"]["triage"]
        assert triage["status"] == "failed"
        assert "docs/lineage/2957/issue-brief.md" in triage["error_message"]
        artifact = triage.get("artifact_path") or ""
        assert not artifact or not Path(artifact).is_relative_to(SYSTEM_TEMP), artifact
        assert not artifact or not Path(artifact).is_relative_to(
            temp_files_stay_under_tmp_path
        ), artifact
        mock_alert.assert_called_once()
