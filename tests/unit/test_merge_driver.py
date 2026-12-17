"""The fleet merge driver is how a workflow lands a PR (#3704)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from assemblyzero.core import merge_driver as md

DRIVER_OUTPUT = """Worktree of /repo
Repo: owner/name  base=main  protection=protected
pushed 42-lld
created PR #77
PR #77 mergeable_state=clean -> ready
merged PR #77
squash SHA 0123abcd
squash 0123abcd confirmed on origin/main
primary main fast-forwarded
worktree /repo-42 removed
branch 42-lld deleted via ADR-0217 graft

[OK] stage=landed
"""


class TestConfiguration:
    def test_unset_is_a_reason_not_a_crash(self):
        reason = md.check_configured({})
        assert "AZ_MERGE_DRIVER is not set" in reason
        assert "gh pr create" in reason

    def test_a_path_that_is_no_file_is_a_reason(self, tmp_path):
        reason = md.check_configured({md.DRIVER_ENV: str(tmp_path / "missing.py")})
        assert "names no file" in reason

    def test_a_file_is_configured(self, tmp_path):
        driver = tmp_path / "tracked_pr_land.py"
        driver.write_text("", encoding="utf-8")
        assert md.check_configured({md.DRIVER_ENV: str(driver)}) is None
        assert md.driver_path({md.DRIVER_ENV: str(driver)}) == driver

    def test_driver_path_raises_with_the_reason(self):
        with pytest.raises(md.MergeDriverError, match="not set"):
            md.driver_path({})


class TestArgv:
    def test_the_no_issue_form(self, tmp_path):
        argv = md.build_argv(
            tmp_path / "d.py", worktree=tmp_path / "wt", branch="42-lld",
            title="docs: add LLD-42 (Ref #42)", body_file=tmp_path / "body.md",
            no_issue=True, base="main", python="/usr/bin/python3",
        )
        assert argv == [
            "/usr/bin/python3", "-I", str(tmp_path / "d.py"),
            "--repo", str((tmp_path / "wt").resolve()),
            "--branch", "42-lld",
            "--title", "docs: add LLD-42 (Ref #42)",
            "--body-file", str((tmp_path / "body.md").resolve()),
            "--no-issue",
            "--base", "main",
        ]

    def test_the_issue_form(self, tmp_path):
        argv = md.build_argv(
            tmp_path / "d.py", worktree=tmp_path, branch="b", title="t (Closes #9)",
            body_file=tmp_path / "b.md", issue=9, python="py",
        )
        assert argv[:3] == ["py", "-I", str(tmp_path / "d.py")]
        assert argv[-2:] == ["--issue", "9"]
        assert "--base" not in argv

    def test_default_interpreter_runs_isolated(self, tmp_path):
        argv = md.build_argv(
            tmp_path / "d.py", worktree=tmp_path, branch="b", title="t (Closes #9)",
            body_file=tmp_path / "b.md", issue=9,
        )
        assert argv[:3] == [sys.executable, "-I", str(tmp_path / "d.py")]

    def test_exactly_one_of_issue_and_no_issue(self, tmp_path):
        with pytest.raises(ValueError):
            md.build_argv(tmp_path, worktree=tmp_path, branch="b", title="t", body_file=tmp_path)
        with pytest.raises(ValueError):
            md.build_argv(tmp_path, worktree=tmp_path, branch="b", title="t",
                          body_file=tmp_path, issue=1, no_issue=True)


class TestOutput:
    def test_the_drivers_lines_are_read_back(self):
        assert md.parse_output(DRIVER_OUTPUT) == (77, "0123abcd", True)

    def test_a_run_that_did_not_land_says_so(self):
        text = DRIVER_OUTPUT.replace("[OK] stage=landed", "[FAIL] stage=merge")
        assert md.parse_output(text) == (77, "0123abcd", False)


class TestLand:
    def _driver(self, tmp_path: Path) -> dict[str, str]:
        driver = tmp_path / "tracked_pr_land.py"
        driver.write_text("", encoding="utf-8")
        return {md.DRIVER_ENV: str(driver)}

    def test_a_landing_is_reported(self, tmp_path):
        seen: dict = {}

        def runner(argv, **kwargs):
            seen["argv"] = argv
            return subprocess.CompletedProcess(argv, 0, stdout=DRIVER_OUTPUT, stderr="")

        landing = md.land(
            worktree=tmp_path, branch="42-lld", title="t (Ref #42)",
            body_file=tmp_path / "b.md", no_issue=True, base="main",
            runner=runner, environ=self._driver(tmp_path),
        )
        assert landing.pr_number == 77
        assert landing.pr_url == "#77"
        assert landing.squash_sha == "0123abcd"
        assert seen["argv"][2].endswith("tracked_pr_land.py")
        assert seen["argv"][1] == "-I"
        assert "--no-issue" in seen["argv"]
        assert not any(a == "gh" for a in seen["argv"]), "nothing here calls gh"

    def test_a_refusal_is_the_drivers_output_not_a_retry(self, tmp_path):
        calls = []

        def runner(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(
                argv, 1, stdout="PRE-FLIGHT FAILED: parasitic `Closes #543` in body", stderr="",
            )

        with pytest.raises(md.MergeDriverError, match="PRE-FLIGHT FAILED"):
            md.land(
                worktree=tmp_path, branch="b", title="t", body_file=tmp_path / "b.md",
                issue=5, runner=runner, environ=self._driver(tmp_path),
            )
        assert len(calls) == 1

    def test_exit_zero_without_the_landed_line_is_not_a_landing(self, tmp_path):
        def runner(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 0, stdout="created PR #3\n", stderr="")

        with pytest.raises(md.MergeDriverError, match="did not land"):
            md.land(
                worktree=tmp_path, branch="b", title="t", body_file=tmp_path / "b.md",
                issue=5, runner=runner, environ=self._driver(tmp_path),
            )

    def test_an_unconfigured_driver_never_runs_anything(self, tmp_path):
        def runner(argv, **kwargs):  # pragma: no cover
            raise AssertionError("the runner must not be reached")

        with pytest.raises(md.MergeDriverError, match="not set"):
            md.land(worktree=tmp_path, branch="b", title="t", body_file=tmp_path,
                    issue=1, runner=runner, environ={})


# ---------------------------------------------------------------------------
# #4949: the driver's Dependabot mode, stubbed at the subprocess boundary
# ---------------------------------------------------------------------------

# The mode's lines as the driver prints them: a verdict, the detail, the run
# record and the exit code.
LANDED_OUTPUT = """Run r1 -> /runs/r1.jsonl
Dependabot PR owner/name#91: reading it and its gates (#4888)
Every gate passed: squash-merging owner/name#91 at head 0123abcd
merged PR #91

[OK] stage=landed
PR owner/name#91 landed: squash 89abcdef is on main.
Run record: show r1
exit_code=0
"""


def _verdict_output(verdict: str, stage: str, detail: str, code: int) -> str:
    return (f"Run r2 -> /runs/r2.jsonl\n\n[{verdict}] stage={stage}\n{detail}\n"
            f"Run record: show r2\nexit_code={code}\n")


class TestDependabotMode:
    def _driver(self, tmp_path: Path, text: str = "") -> dict[str, str]:
        driver = tmp_path / "driver.py"
        driver.write_text(text or 'p.add_argument("--merge-dependabot-pr")\n',
                          encoding="utf-8")
        return {md.DRIVER_ENV: str(driver)}

    def _land(self, tmp_path: Path, code: int, stdout: str, calls: list | None = None):
        def runner(argv, **kwargs):
            if calls is not None:
                calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr="")

        return md.land_dependabot(repo_slug="owner/name", pr_number=91, runner=runner,
                                  environ=self._driver(tmp_path))

    def test_the_argv_is_the_modes_own_shape(self, tmp_path):
        calls: list = []
        self._land(tmp_path, 0, LANDED_OUTPUT, calls)
        assert len(calls) == 1
        argv, kwargs = calls[0]
        assert argv == ["/usr/bin/python3", "-I", str(tmp_path / "driver.py"),
                        "--merge-dependabot-pr", "91", "--repo-slug", "owner/name"]
        assert kwargs["timeout"] == md.DEPENDABOT_TIMEOUT_S
        assert not any(a in ("gh", "merge") for a in argv), "nothing here calls gh"

    def test_a_zero_exit_with_the_landed_line_is_merged(self, tmp_path):
        landing = self._land(tmp_path, 0, LANDED_OUTPUT)
        assert landing.outcome == md.DEPENDABOT_MERGED
        assert landing.merged
        assert landing.stage == "landed"
        assert landing.detail == "PR owner/name#91 landed: squash 89abcdef is on main."
        assert landing.exit_code == 0

    def test_a_zero_exit_without_the_landed_line_is_an_error(self, tmp_path):
        landing = self._land(tmp_path, 0, "merged PR #91\nexit_code=0\n")
        assert landing.outcome == md.DEPENDABOT_ERROR
        assert not landing.merged
        assert "not counted as merged" in landing.detail

    @pytest.mark.parametrize("stage", sorted(md.DEPENDABOT_REFUSAL_STAGES))
    def test_a_gate_refusal_is_refused(self, tmp_path, stage):
        landing = self._land(tmp_path, 1, _verdict_output(
            "FAIL", stage, f"refused at {stage}. Nothing was merged.", 1))
        assert landing.outcome == md.DEPENDABOT_REFUSED
        assert landing.stage == stage
        assert landing.detail == f"refused at {stage}. Nothing was merged."
        assert not landing.merged

    @pytest.mark.parametrize("stage", ["dependabot_merge_failed",
                                       "dependabot_merged_unverified",
                                       "a_stage_not_yet_known"])
    def test_a_failure_after_the_gates_is_an_error(self, tmp_path, stage):
        landing = self._land(tmp_path, 1, _verdict_output("FAIL", stage, "it said why", 1))
        assert landing.outcome == md.DEPENDABOT_ERROR
        assert landing.stage == stage
        assert landing.detail == "it said why"

    def test_a_bad_start_is_an_error(self, tmp_path):
        landing = self._land(tmp_path, 2, _verdict_output(
            "FAIL", "dependabot_bad_start", "the driver was not started isolated", 2))
        assert landing.outcome == md.DEPENDABOT_ERROR
        assert landing.stage == "dependabot_bad_start"
        assert landing.exit_code == 2

    def test_an_argument_error_with_no_verdict_is_an_error(self, tmp_path):
        landing = self._land(tmp_path, 2, "")
        assert landing.outcome == md.DEPENDABOT_ERROR
        assert "exit 2" in landing.detail

    def test_a_hold_is_held(self, tmp_path):
        landing = self._land(tmp_path, 3, _verdict_output(
            "HELD", "held_for_operator", "waiting in the guard queue", 3))
        assert landing.outcome == md.DEPENDABOT_HELD
        assert landing.stage == "held_for_operator"
        assert not landing.merged

    def test_an_unknown_exit_is_an_error(self, tmp_path):
        landing = self._land(tmp_path, 9, "")
        assert landing.outcome == md.DEPENDABOT_ERROR
        assert "exited 9" in landing.detail

    def test_an_unconfigured_driver_never_runs_anything(self):
        def runner(argv, **kwargs):  # pragma: no cover
            raise AssertionError("the runner must not be reached")

        landing = md.land_dependabot(repo_slug="o/r", pr_number=1, runner=runner, environ={})
        assert landing.outcome == md.DEPENDABOT_ERROR
        assert landing.stage == "not_configured"
        assert md.DRIVER_ENV in landing.detail

    def test_a_driver_without_the_mode_never_runs(self, tmp_path):
        def runner(argv, **kwargs):  # pragma: no cover
            raise AssertionError("the runner must not be reached")

        landing = md.land_dependabot(
            repo_slug="o/r", pr_number=1, runner=runner,
            environ=self._driver(tmp_path, text="p.add_argument('--repo')\n"))
        assert landing.outcome == md.DEPENDABOT_ERROR
        assert landing.stage == "no_dependabot_mode"

    def test_a_driver_that_cannot_start_is_an_error(self, tmp_path):
        def runner(argv, **kwargs):
            raise FileNotFoundError("no /usr/bin/python3")

        landing = md.land_dependabot(repo_slug="o/r", pr_number=1, runner=runner,
                                     environ=self._driver(tmp_path))
        assert landing.outcome == md.DEPENDABOT_ERROR
        assert landing.stage == "could_not_start"

    def test_reading_a_driver_that_cannot_be_read_raises(self, tmp_path):
        # A directory cannot be read as text: the read fails, and the failure is
        # raised, never answered as "this driver has no mode".
        with pytest.raises(OSError):
            md.has_dependabot_mode(tmp_path)

    def test_a_driver_that_cannot_be_read_is_an_error_and_never_runs(
            self, tmp_path, monkeypatch):
        def runner(argv, **kwargs):  # pragma: no cover
            raise AssertionError("the runner must not be reached")

        def unreadable(driver):
            raise PermissionError(13, "Permission denied", str(driver))

        monkeypatch.setattr(md, "has_dependabot_mode", unreadable)
        landing = md.land_dependabot(repo_slug="o/r", pr_number=1, runner=runner,
                                     environ=self._driver(tmp_path))
        assert landing.outcome == md.DEPENDABOT_ERROR
        assert not landing.merged
        assert landing.stage == "driver_unreadable"
        assert "Permission denied" in landing.detail
        assert "nothing was merged" in landing.detail

    def test_a_failure_before_the_verdict_is_always_the_errored_outcome(self):
        landing = md.dependabot_failure("timed_out", "why", ["a", "b"])
        assert landing.outcome == md.DEPENDABOT_ERROR
        assert not landing.merged
        assert (landing.stage, landing.detail, landing.argv) == ("timed_out", "why", ["a", "b"])
        assert landing.exit_code is None

    def test_a_driver_that_runs_too_long_is_an_error_that_may_have_merged(self, tmp_path):
        def runner(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

        landing = md.land_dependabot(repo_slug="o/r", pr_number=1, runner=runner,
                                     environ=self._driver(tmp_path))
        assert landing.outcome == md.DEPENDABOT_ERROR
        assert landing.stage == "timed_out"
        assert "may have merged" in landing.detail

    def test_a_pr_number_below_one_is_refused_before_any_run(self, tmp_path):
        with pytest.raises(ValueError):
            md.build_dependabot_argv(tmp_path, repo_slug="o/r", pr_number=0)
