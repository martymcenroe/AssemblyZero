"""Safety contract of tools/modernize_dependencies.py (#3200 to #3204).

Every test here drives ``main()`` against a real git repository in pytest's
``tmp_path`` with a real ``pyproject.toml`` and ``poetry.lock``. Only the
``poetry`` binary is a stand-in: a small Python program first on ``PATH`` that
records each invocation to a log file and behaves as the test's environment
variables say (a package bump rewrites the real files, an install can fail or
outlast its timeout). Git is never replaced: branches, the index lock, the
pre-commit hook and the commit log are all real.

- #3200: a bare run mutates nothing; ``--apply`` is the opt-in.
- #3201: ``--apply`` needs ``--issue N``; each commit says ``(Closes #N)``.
- #3202: ``--apply`` needs ``--branch`` naming the checked-out, non-default
  branch, and a clean tree.
- #3203: a rollback ``poetry install`` that fails or times out stops the run,
  and the report naming the package is written first.
- #3204: a failed ``git add`` writes the report with git's stderr; a failed
  commit has its own summary bucket, carries git's stderr and exits 1.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent.parent / "tools"))

import modernize_dependencies as md

BRANCH = "3200-deps"
ISSUE = "77"

FAKE_POETRY = """\
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["FAKE_POETRY_LOG"]).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")

if args[:2] == ["show", "--outdated"]:
    sys.stdout.write("ruff  0.9.9  0.11.0  An extremely fast linter\\n")
    sys.exit(0)
if args[:1] == ["add"]:
    for name in ("pyproject.toml", "poetry.lock"):
        path = Path(name)
        path.write_text(path.read_text(encoding="utf-8") + "# bumped " + args[1] + "\\n", encoding="utf-8")
    if os.environ.get("FAKE_POETRY_HOLD_INDEX_LOCK"):
        Path(".git", "index.lock").write_text("", encoding="utf-8")
    sys.exit(0)
if args[:2] == ["run", "pytest"]:
    sys.exit(int(os.environ.get("FAKE_POETRY_TESTS_RC", "0")))
if args[:1] == ["install"]:
    time.sleep(float(os.environ.get("FAKE_POETRY_INSTALL_SLEEP", "0")))
    rc = int(os.environ.get("FAKE_POETRY_INSTALL_RC", "0"))
    if rc:
        sys.stderr.write("fake resolver error during install\\n")
    sys.exit(rc)
sys.stderr.write("fake poetry: unexpected arguments\\n")
sys.exit(99)
"""

REFUSING_HOOK = """\
import sys

sys.stderr.write("pre-commit hook refused the commit\\n")
sys.exit(1)
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _executable(path: Path, body: str) -> None:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A real repository with one commit on ``main`` and HEAD on ``BRANCH``."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.name", "Modernize Test")
    _git(root, "config", "user.email", "modernize-test@example.invalid")
    _git(root, "config", "commit.gpgsign", "false")
    _git(root, "config", "core.hooksPath", ".git/hooks")
    (root / "pyproject.toml").write_text('[tool.poetry]\nname = "demo"\n', encoding="utf-8")
    (root / "poetry.lock").write_text("# lock\n", encoding="utf-8")
    _git(root, "add", "pyproject.toml", "poetry.lock")
    _git(root, "commit", "-q", "-m", "initial")
    _git(root, "switch", "-q", "-c", BRANCH)
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def poetry_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the stand-in ``poetry`` first on PATH; return its invocation log."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _executable(bin_dir / "poetry", FAKE_POETRY)
    log = tmp_path / "poetry-calls.jsonl"
    monkeypatch.setenv("FAKE_POETRY_LOG", str(log))
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def _calls(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _run_main(argv: list[str]) -> int:
    try:
        md.main(argv)
    except SystemExit as exc:
        return int(exc.code)
    return 0


def _apply_args(report: Path, *, branch: str = BRANCH) -> list[str]:
    return ["--apply", "--issue", ISSUE, "--branch", branch, "--report-file", str(report)]


class TestMutationIsOptIn3200:
    def test_bare_run_calls_no_mutating_command_and_commits_nothing(
        self, repo, poetry_log, tmp_path
    ):
        head = _git(repo, "rev-parse", "HEAD")
        pyproject = (repo / "pyproject.toml").read_text(encoding="utf-8")
        report = tmp_path / "report.json"

        assert _run_main(["--report-file", str(report)]) == 0

        assert _calls(poetry_log) == [["show", "--outdated", "--top-level"]]
        assert _git(repo, "rev-parse", "HEAD") == head
        assert (repo / "pyproject.toml").read_text(encoding="utf-8") == pyproject
        data = json.loads(report.read_text(encoding="utf-8"))
        assert [p["status"] for p in data["packages"]] == ["dry_run"]

    def test_dry_run_flag_names_the_default(self, repo, poetry_log, tmp_path):
        head = _git(repo, "rev-parse", "HEAD")
        report = tmp_path / "report.json"

        assert _run_main(["--dry-run", "--report-file", str(report)]) == 0

        assert _calls(poetry_log) == [["show", "--outdated", "--top-level"]]
        assert _git(repo, "rev-parse", "HEAD") == head

    def test_apply_updates_tests_and_commits(self, repo, poetry_log, tmp_path):
        head = _git(repo, "rev-parse", "HEAD")
        report = tmp_path / "report.json"

        assert _run_main(_apply_args(report)) == 0

        assert ["add", "ruff@latest", "--no-interaction"] in _calls(poetry_log)
        assert _git(repo, "rev-parse", "HEAD~1") == head
        assert _git(repo, "status", "--short") == ""
        data = json.loads(report.read_text(encoding="utf-8"))
        assert data["summary"]["updated"] == 1

    def test_apply_with_dry_run_is_refused(self, repo, poetry_log, tmp_path, capsys):
        code = _run_main([*_apply_args(tmp_path / "r.json"), "--dry-run"])

        assert code == 2
        assert "not allowed with argument" in capsys.readouterr().err
        assert _calls(poetry_log) == []


class TestCommitsCloseAnIssue3201:
    def test_apply_without_issue_is_refused_before_poetry_runs(
        self, repo, poetry_log, tmp_path, capsys
    ):
        code = _run_main(["--apply", "--branch", BRANCH, "--report-file", str(tmp_path / "r.json")])

        assert code == 2
        assert "--apply requires --issue" in capsys.readouterr().err
        assert _calls(poetry_log) == []

    def test_commit_message_closes_the_issue(self, repo, poetry_log, tmp_path):
        assert _run_main(_apply_args(tmp_path / "report.json")) == 0

        assert _git(repo, "log", "-1", "--format=%s") == (
            f"deps: update ruff 0.9.9 -> 0.11.0 (Closes #{ISSUE})"
        )


class TestBranchAndCleanTreeGuard3202:
    def test_apply_without_branch_is_refused_before_poetry_runs(
        self, repo, poetry_log, tmp_path, capsys
    ):
        code = _run_main(["--apply", "--issue", ISSUE, "--report-file", str(tmp_path / "r.json")])

        assert code == 2
        assert "--apply requires --branch" in capsys.readouterr().err
        assert _calls(poetry_log) == []

    def test_apply_on_default_branch_is_refused(self, repo, poetry_log, tmp_path, capsys):
        _git(repo, "switch", "-q", "main")
        head = _git(repo, "rev-parse", "HEAD")

        code = _run_main(_apply_args(tmp_path / "r.json", branch="main"))

        assert code == 1
        err = capsys.readouterr().err
        assert "'main' is a default branch" in err
        assert _calls(poetry_log) == []
        assert _git(repo, "rev-parse", "HEAD") == head

    def test_apply_on_a_branch_other_than_named_is_refused(
        self, repo, poetry_log, tmp_path, capsys
    ):
        code = _run_main(_apply_args(tmp_path / "r.json", branch="someone-elses-lane"))

        assert code == 1
        err = capsys.readouterr().err
        assert f"checked-out branch is '{BRANCH}'" in err
        assert "'someone-elses-lane'" in err
        assert _calls(poetry_log) == []

    def test_apply_on_detached_head_is_refused(self, repo, poetry_log, tmp_path, capsys):
        _git(repo, "switch", "-q", "--detach", "HEAD")

        code = _run_main(_apply_args(tmp_path / "r.json"))

        assert code == 1
        assert "HEAD is detached" in capsys.readouterr().err
        assert _calls(poetry_log) == []

    def test_apply_on_dirty_tree_is_refused_naming_the_paths(
        self, repo, poetry_log, tmp_path, capsys
    ):
        (repo / "stray-notes.txt").write_text("left by another session\n", encoding="utf-8")
        (repo / "pyproject.toml").write_text('[tool.poetry]\nname = "edited"\n', encoding="utf-8")
        head = _git(repo, "rev-parse", "HEAD")

        code = _run_main(_apply_args(tmp_path / "r.json"))

        assert code == 1
        err = capsys.readouterr().err
        assert "working tree is not clean" in err
        assert "stray-notes.txt" in err
        assert "pyproject.toml" in err
        assert _calls(poetry_log) == []
        assert _git(repo, "rev-parse", "HEAD") == head


class TestRollbackFailureWritesReport3203:
    def test_rollback_install_timeout_stops_run_and_writes_report(
        self, repo, poetry_log, tmp_path, monkeypatch, operator_alerts
    ):
        monkeypatch.setattr(md, "ROLLBACK_INSTALL_TIMEOUT_SECONDS", 1)
        monkeypatch.setenv("FAKE_POETRY_TESTS_RC", "1")
        monkeypatch.setenv("FAKE_POETRY_INSTALL_SLEEP", "30")
        pyproject = (repo / "pyproject.toml").read_text(encoding="utf-8")
        report = tmp_path / "report.json"

        assert _run_main(_apply_args(report)) == 1

        data = json.loads(report.read_text(encoding="utf-8"))
        assert data["packages"][-1]["name"] == "ruff"
        assert data["packages"][-1]["status"] == "rollback_failed"
        assert "timed out after 1s" in data["packages"][-1]["error"]
        assert data["summary"]["failed"] == 1
        assert (repo / "pyproject.toml").read_text(encoding="utf-8") == pyproject
        assert any(
            a["where"] == "tools/modernize_dependencies.py:restore_lockfiles"
            and "timed out" in a["what"]
            for a in operator_alerts
        )

    def test_rollback_install_failure_writes_report_with_stderr(
        self, repo, poetry_log, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("FAKE_POETRY_TESTS_RC", "1")
        monkeypatch.setenv("FAKE_POETRY_INSTALL_RC", "1")
        report = tmp_path / "report.json"

        assert _run_main(_apply_args(report)) == 1

        data = json.loads(report.read_text(encoding="utf-8"))
        assert data["packages"][-1]["name"] == "ruff"
        assert data["packages"][-1]["status"] == "rollback_failed"
        assert "fake resolver error during install" in data["packages"][-1]["error"]


class TestFailedCommitIsReported3204:
    def test_git_add_failure_writes_report_with_git_stderr(
        self, repo, poetry_log, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("FAKE_POETRY_HOLD_INDEX_LOCK", "1")
        report = tmp_path / "report.json"

        assert _run_main(_apply_args(report)) == 1

        data = json.loads(report.read_text(encoding="utf-8"))
        assert data["packages"][-1]["name"] == "ruff"
        assert data["packages"][-1]["status"] == "stage_failed"
        assert "index.lock" in data["packages"][-1]["error"]
        assert data["summary"]["updated"] == 0

    def test_failed_commit_has_its_own_bucket_and_exits_1(
        self, repo, poetry_log, tmp_path, capsys
    ):
        _executable(repo / ".git" / "hooks" / "pre-commit", REFUSING_HOOK)
        head = _git(repo, "rev-parse", "HEAD")
        report = tmp_path / "report.json"

        assert _run_main(_apply_args(report)) == 1

        assert _git(repo, "rev-parse", "HEAD") == head
        data = json.loads(report.read_text(encoding="utf-8"))
        assert data["summary"]["uncommitted"] == 1
        assert data["summary"]["updated"] == 0
        assert data["summary"]["failed"] == 0
        assert data["packages"][-1]["status"] == "commit_failed"
        assert "pre-commit hook refused the commit" in data["packages"][-1]["error"]
        out = capsys.readouterr().out
        assert "OK: ruff" not in out
        assert "1 uncommitted" in out


def _default_reports(repo: Path) -> list[Path]:
    return sorted((repo / "docs" / "reports").glob("dep-modernization-*.json"))


def _refusal(repo: Path) -> str:
    with pytest.raises(md.ModernizationError) as exc:
        md.check_apply_preconditions(repo, BRANCH)
    return str(exc.value)


class TestDryRunReportDoesNotBlockApply4907:
    def test_default_dry_run_report_does_not_refuse_apply(self, repo, poetry_log):
        assert _run_main([]) == 0
        assert len(_default_reports(repo)) == 1
        head = _git(repo, "rev-parse", "HEAD")

        md.check_apply_preconditions(repo, BRANCH)
        assert _run_main(["--apply", "--issue", ISSUE, "--branch", BRANCH]) == 0

        assert _git(repo, "rev-list", "--count", f"{head}..HEAD") == "1"
        assert _git(repo, "log", "-1", "--format=%s").endswith(f"(Closes #{ISSUE})")

    def test_unrelated_untracked_file_is_still_refused_and_named_alone(
        self, repo, poetry_log
    ):
        assert _run_main([]) == 0
        assert len(_default_reports(repo)) == 1
        (repo / "notes.txt").write_text("left by another session\n", encoding="utf-8")

        message = _refusal(repo)

        assert message.endswith("working tree is not clean: ?? notes.txt"), message

    def test_staged_or_misplaced_report_is_still_refused(self, repo, poetry_log):
        assert _run_main([]) == 0
        (staged,) = _default_reports(repo)
        _git(repo, "add", str(staged.relative_to(repo)))
        (repo / "dep-modernization-elsewhere.json").write_text("{}\n", encoding="utf-8")

        message = _refusal(repo)

        assert f"A  docs/reports/{staged.name}" in message, message
        assert "?? dep-modernization-elsewhere.json" in message, message

    def test_explicit_report_file_is_written_where_named(self, repo, poetry_log, tmp_path):
        report = tmp_path / "out" / "named-report.json"

        assert _run_main(["--report-file", str(report)]) == 0

        assert [p["status"] for p in json.loads(report.read_text(encoding="utf-8"))["packages"]] == [
            "dry_run"
        ]
        assert not (repo / "docs").exists()
        md.check_apply_preconditions(repo, BRANCH)
        (repo / "notes.txt").write_text("left by another session\n", encoding="utf-8")
        assert _refusal(repo).endswith("working tree is not clean: ?? notes.txt")
