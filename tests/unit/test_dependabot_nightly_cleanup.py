"""The nightly dependabot review's daily noise (parent: #4949).

- #5107: a repository the zero-review pre-pass refuses at the repository level
  (``#duplicate-clone`` and the rest) is counted once per run; the main sweep
  does not process it a second time.
- #5108: one alert email per run. Failures are written loud and logged as they
  happen, collected, and carried by the end-of-run alert; a run with no
  failure sends what it sent before; a run that stops early still emails
  what it collected.
- #5109: ``--body-file`` bodies are written under the checkout's gitignored
  ``data/scratch-<date>-dependabot-bodies/``, never the system temp folder,
  and nothing is left once ``gh`` returns.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import dependabot_review as dr

from assemblyzero.core import alert

# Captured at import, before the autouse ``operator_alerts`` fixture replaces
# ``alert.alert_operator`` with a recorder: the email tests need the real one,
# with a fake SES client in place of the real transport.
REAL_ALERT_OPERATOR = alert.alert_operator

SENDER = "alerts@example.test"

# #4743: no test here may start `gh`, or git against a network remote.
pytestmark = pytest.mark.usefixtures("no_network_commands")


class _FakeSes:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def send_email(self, **kwargs):
        self.calls.append(kwargs)


def _email_body(call: dict) -> str:
    return call["Content"]["Simple"]["Body"]["Text"]["Data"]


def _pr(number: int) -> dr.PRInfo:
    return dr.PRInfo(
        number=number,
        title=f"bump thing {number}",
        author_login="app/dependabot",
        body="Updates `thing`",
        head_ref=f"dependabot/pip/thing-{number}",
        head_oid=f"{number:040d}",
        created_at="2026-12-01T00:00:00Z",
    )


@pytest.fixture
def real_alerts(tmp_path, monkeypatch):
    """The real alert path, with a fake SES client and a temporary home."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv(alert.SENDER_ENV, SENDER)
    monkeypatch.setattr(alert, "alert_operator", REAL_ALERT_OPERATOR)
    ses = _FakeSes()
    monkeypatch.setattr(alert, "_ses_client", lambda: ses)
    return ses


@pytest.fixture(autouse=True)
def _no_run_left_collecting():
    """A test that fails mid-run must not leave the collector on for the next."""
    yield
    dr.RUN_ALERTS.stop()


def _main_stubs(stack: ExitStack, tmp_path: Path, argv_extra: list[str]) -> Path:
    main_repo = tmp_path / "AssemblyZero"
    (main_repo / ".git").mkdir(parents=True)
    argv = [
        "dependabot_review.py",
        "--repo", "o/r",
        "--main-repo", str(main_repo),
        "--no-run-log",
        *argv_extra,
    ]
    stack.enter_context(mock.patch.object(sys, "argv", argv))
    stack.enter_context(mock.patch.object(dr, "IN_FLIGHT_LEDGER", tmp_path / "in-flight.json"))
    stack.enter_context(mock.patch.object(dr, "guard_not_worktree"))
    stack.enter_context(mock.patch.object(dr, "_force_utf8_streams"))
    stack.enter_context(mock.patch.object(dr, "repo_is_public", return_value=(True, "PUBLIC")))
    return main_repo


def _merge_failure_alert(repo: str, number: int) -> None:
    """What the squash-merge site sends when a merge fails (one per PR)."""
    dr.alert_operator(
        what=f"squash merge PR {repo}#{number}",
        where="tools/dependabot_review.py, _process_pr_inside_worktree",
        cause=f"squash merge failed for {repo}#{number}",
        consequence="PR did not merge and is recorded errored",
        repo=repo,
    )


def _errored_line(stdout: str) -> str:
    lines = [line for line in stdout.splitlines() if line.startswith("  Errored:")]
    assert len(lines) == 1, stdout
    return lines[0]


# ---------------------------------------------------------------------------
# #5107: a repository refused by the pre-pass is counted once per run
# ---------------------------------------------------------------------------


class TestDuplicateCloneCountedOnce5107:
    def test_prepass_refused_repo_is_not_processed_again_by_the_sweep(
        self, tmp_path, capsys
    ) -> None:
        resolve = mock.Mock(
            side_effect=dr.DuplicateTargetRepoError(
                "the repository r exists under more than one Projects root: "
                "/root-a/r, /root-b/r; remove one copy before the nightly tests or merges it (#4779)"
            )
        )
        with ExitStack() as stack:
            _main_stubs(stack, tmp_path, ["--limit", "5"])
            stack.enter_context(
                mock.patch.object(dr, "build_zero_review_queue", return_value=[("o/r", _pr(7))])
            )
            stack.enter_context(mock.patch.object(dr, "resolve_target_repo_dir", resolve))
            with pytest.raises(SystemExit) as exc:
                dr.main()

        assert exc.value.code == 2
        out = capsys.readouterr().out
        errored = _errored_line(out)
        assert errored.count("o/r#duplicate-clone") == 1, errored
        # The lookup ran once, in the pre-pass; the sweep did not repeat it.
        assert resolve.call_count == 1
        assert "already refused by the pre-pass" in out

    def test_repo_level_errors_names_only_repository_entries(self) -> None:
        sub = {k: [] for k in dr.RESULT_KEYS}
        sub["errored"] = ["o/r#duplicate-clone", "o/r#12", "o/other#missing-clone"]
        assert dr._repo_level_errors("o/r", sub) == ["o/r#duplicate-clone"]

    def test_prepass_pr_errors_do_not_stop_the_sweep(self, tmp_path, capsys) -> None:
        """A PR-level error in the pre-pass leaves the repository's other PRs to the sweep."""
        calls: list[dict] = []

        def fake_process_repo(repo, main_repo, *args, **kwargs):
            calls.append(kwargs)
            sub = {k: [] for k in dr.RESULT_KEYS}
            if kwargs.get("only_prs"):
                sub["errored"].append(f"{repo}#7")
            return sub

        with ExitStack() as stack:
            _main_stubs(stack, tmp_path, ["--limit", "5"])
            stack.enter_context(
                mock.patch.object(dr, "build_zero_review_queue", return_value=[("o/r", _pr(7))])
            )
            stack.enter_context(mock.patch.object(dr, "process_repo", side_effect=fake_process_repo))
            with pytest.raises(SystemExit):
                dr.main()

        assert len(calls) == 2
        assert calls[1].get("skip_prs") == {7}


# ---------------------------------------------------------------------------
# #5108: one summary email per run
# ---------------------------------------------------------------------------


class TestOneSummaryEmail5108:
    def test_alert_operator_email_false_is_loud_and_logged_but_sends_nothing(
        self, real_alerts, capsys
    ) -> None:
        record = alert.alert_operator(
            what="w", where="m, f", cause="c", consequence="q", repo="o/r", email=False
        )
        assert real_alerts.calls == []
        assert "ERROR [ALERT] w -- m, f: c" in capsys.readouterr().err
        logged = [json.loads(line) for line in alert.alerts_log_path().read_text().splitlines()]
        assert logged == [record]

    def test_a_failure_during_a_run_is_collected_not_emailed(self, real_alerts, capsys) -> None:
        dr.RUN_ALERTS.start()
        _merge_failure_alert("o/r", 1)
        collected = dr.RUN_ALERTS.stop()

        assert real_alerts.calls == []
        assert "ERROR [ALERT] squash merge PR o/r#1" in capsys.readouterr().err
        assert [c["what"] for c in collected] == ["squash merge PR o/r#1"]
        logged = [json.loads(line) for line in alert.alerts_log_path().read_text().splitlines()]
        assert [(r["what"], r["repo"]) for r in logged] == [("squash merge PR o/r#1", "o/r")]

    def test_outside_a_run_the_wrapper_emails_as_before(self, real_alerts) -> None:
        _merge_failure_alert("o/r", 1)
        assert len(real_alerts.calls) == 1

    def test_several_failures_produce_exactly_one_email_naming_each(
        self, tmp_path, real_alerts
    ) -> None:
        def fake_process_repo(repo, main_repo, *args, **kwargs):
            sub = {k: [] for k in dr.RESULT_KEYS}
            for number in (1, 2, 3):
                _merge_failure_alert(repo, number)
                sub["errored"].append(f"{repo}#{number}")
            return sub

        with ExitStack() as stack:
            _main_stubs(stack, tmp_path, [])
            stack.enter_context(mock.patch.object(dr, "process_repo", side_effect=fake_process_repo))
            with pytest.raises(SystemExit) as exc:
                dr.main()

        assert exc.value.code == 2
        assert len(real_alerts.calls) == 1
        call = real_alerts.calls[0]
        assert "dependabot review run" in call["Content"]["Simple"]["Subject"]["Data"]
        body = _email_body(call)
        for number in (1, 2, 3):
            assert f"squash merge PR o/r#{number}" in body
            assert f"squash merge failed for o/r#{number}" in body

    def test_no_failures_send_nothing(self, tmp_path, real_alerts) -> None:
        with ExitStack() as stack:
            _main_stubs(stack, tmp_path, [])
            stack.enter_context(
                mock.patch.object(
                    dr, "process_repo", return_value={k: [] for k in dr.RESULT_KEYS}
                )
            )
            dr.main()
        assert real_alerts.calls == []

    def test_errored_items_without_failure_alerts_send_todays_alert_unchanged(
        self, tmp_path, operator_alerts
    ) -> None:
        sub = {k: [] for k in dr.RESULT_KEYS}
        sub["errored"] = ["o/r#duplicate-clone"]
        with ExitStack() as stack:
            _main_stubs(stack, tmp_path, [])
            stack.enter_context(mock.patch.object(dr, "process_repo", return_value=sub))
            with pytest.raises(SystemExit) as exc:
                dr.main()

        outcome = dr.FleetOutcome(
            checked=1, failed=0, not_determined=1, deferred=0, noun="items"
        )
        expected = {
            "what": "dependabot review run",
            "where": "tools/dependabot_review.py, main",
            "cause": (
                "dependabot review finished with 1 errored item(s): "
                f"['o/r#duplicate-clone']. {outcome.closing_line()}"
            ),
            "consequence": f"exiting {outcome.exit_code()} after printing full summary",
            "repo": "o/r",
        }
        assert exc.value.code == outcome.exit_code()
        assert operator_alerts == [expected]

    def test_a_run_that_stops_early_still_emails_what_it_collected(
        self, tmp_path, real_alerts
    ) -> None:
        def fake_process_repo(repo, main_repo, *args, **kwargs):
            _merge_failure_alert(repo, 4)
            raise RuntimeError("the sweep blew up")

        with ExitStack() as stack:
            _main_stubs(stack, tmp_path, [])
            stack.enter_context(mock.patch.object(dr, "process_repo", side_effect=fake_process_repo))
            with pytest.raises(RuntimeError, match="the sweep blew up"):
                dr.main()

        assert len(real_alerts.calls) == 1
        body = _email_body(real_alerts.calls[0])
        assert "squash merge PR o/r#4" in body
        assert "RuntimeError: the sweep blew up" in body

    def test_failures_without_errored_items_still_reach_one_email(
        self, tmp_path, real_alerts
    ) -> None:
        def fake_process_repo(repo, main_repo, *args, **kwargs):
            _merge_failure_alert(repo, 5)
            return {k: [] for k in dr.RESULT_KEYS}

        with ExitStack() as stack:
            _main_stubs(stack, tmp_path, [])
            stack.enter_context(mock.patch.object(dr, "process_repo", side_effect=fake_process_repo))
            dr.main()

        assert len(real_alerts.calls) == 1
        assert "squash merge PR o/r#5" in _email_body(real_alerts.calls[0])


# ---------------------------------------------------------------------------
# #5109: body files live under the checkout's data/ scratch folder
# ---------------------------------------------------------------------------


class TestBodyFilesOutOfSystemTemp5109:
    def test_default_folder_is_the_checkouts_data_scratch_folder(self) -> None:
        folder = dr.body_file_dir()
        checkout_data = Path(dr.__file__).resolve().parent.parent / "data"
        assert folder.parent == checkout_data
        assert folder.name.startswith("scratch-")
        assert folder.name.endswith("-dependabot-bodies")
        assert Path(tempfile.gettempdir()).resolve() not in [folder, *folder.parents]

    def test_body_file_is_not_in_system_temp_and_nothing_is_left(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr(dr, "BODY_FILE_ROOT", tmp_path / "data")
        seen: dict = {}

        def fake_run(cmd, *args, **kwargs):
            path = Path(cmd[cmd.index("--body-file") + 1])
            seen["path"] = path
            seen["text"] = path.read_text(encoding="utf-8")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(dr, "run", fake_run)
        dr.run_gh_with_body(["gh", "pr", "comment", "1", "--repo", "o/r"], "the body")

        path = seen["path"]
        assert seen["text"] == "the body"
        assert str(path.parent) != tempfile.gettempdir()
        assert path.parent == dr.body_file_dir()
        assert path.parent.parent == tmp_path / "data"
        assert not path.exists()
        assert not path.parent.exists(), "the empty scratch folder is removed too"

    def test_nothing_is_left_when_gh_raises(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(dr, "BODY_FILE_ROOT", tmp_path / "data")
        seen: dict = {}

        def fake_run(cmd, *args, **kwargs):
            seen["path"] = Path(cmd[cmd.index("--body-file") + 1])
            raise RuntimeError("gh died")

        monkeypatch.setattr(dr, "run", fake_run)
        with pytest.raises(RuntimeError, match="gh died"):
            dr.run_gh_with_body(["gh", "pr", "edit", "1", "--repo", "o/r"], "body")
        assert not seen["path"].exists()
        assert not seen["path"].parent.exists()

    def test_another_body_in_the_folder_keeps_the_folder(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(dr, "BODY_FILE_ROOT", tmp_path / "data")
        folder = dr.body_file_dir()
        folder.mkdir(parents=True)
        other = folder / "other-worker.md"
        other.write_text("still in use", encoding="utf-8")

        monkeypatch.setattr(
            dr, "run",
            lambda cmd, *a, **k: subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr=""),
        )
        dr.run_gh_with_body(["gh", "pr", "comment", "1", "--repo", "o/r"], "body")
        assert other.is_file()
        assert sorted(folder.iterdir()) == [other]
