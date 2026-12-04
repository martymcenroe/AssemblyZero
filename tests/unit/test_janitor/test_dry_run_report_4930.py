"""#4930: the janitor's dry run files no report on GitHub.

`n2_reporter` never read `state["dry_run"]`: with unfixable findings it
looked for an open "Janitor Report" issue and edited it, or opened a new one,
through `gh`, whether or not `--apply` was given. A dry run now prints the
report it would file and leaves GitHub alone.

The tests put a stand-in `gh` on PATH that records every call to a log and
answers `auth status`, `issue list`, `issue create` and `issue edit` the way
the real one would, so the real GitHubReporter runs real child processes and
nothing reaches GitHub. The repositories are real git repositories in
pytest's tmp_path.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from assemblyzero.workflows.janitor.graph import n2_reporter
from assemblyzero.workflows.janitor.reporter import build_report_body
from assemblyzero.workflows.janitor.state import Finding
from tools import run_janitor_workflow as janitor

CREATED_URL = "https://github.invalid/owner/repo/issues/101"
EXISTING_URL = "https://github.invalid/owner/repo/issues/7"

STAND_IN_GH = '''
import os
import sys

args = sys.argv[1:]
with open(os.environ["GH_STANDIN_LOG"], "a", encoding="utf-8") as log:
    log.write(" ".join(args[:2]) + "\\n")
verb = " ".join(args[:2])
if verb == "auth status":
    sys.exit(0)
if verb == "issue list":
    sys.stdout.write(os.environ.get("GH_STANDIN_LIST", "[]") + "\\n")
    sys.exit(0)
if verb == "issue create":
    sys.stdout.write("''' + CREATED_URL + '''\\n")
    sys.exit(0)
if verb == "issue edit":
    sys.stdout.write("''' + EXISTING_URL + '''\\n")
    sys.exit(0)
sys.stderr.write("stand-in gh refuses: " + " ".join(args) + "\\n")
sys.exit(1)
'''


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout.strip()


@pytest.fixture
def gh_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the stand-in gh first on PATH; return the log of its calls."""
    gh_bin = tmp_path / "gh-bin"
    gh_bin.mkdir()
    gh = gh_bin / "gh"
    gh.write_text(f"#!{sys.executable}\n" + STAND_IN_GH, encoding="utf-8")
    gh.chmod(0o755)
    log = tmp_path / "gh-calls.txt"
    log.write_text("", encoding="utf-8")
    monkeypatch.setenv("GH_STANDIN_LOG", str(log))
    monkeypatch.setenv("PATH", str(gh_bin) + os.pathsep + os.environ.get("PATH", ""))
    return log


def _calls(log: Path) -> list[str]:
    return [line for line in log.read_text(encoding="utf-8").splitlines() if line]


@pytest.fixture
def repo_with_unfixable_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A committed repository whose README links to a file that exists nowhere."""
    repo = tmp_path / "repo"
    repo.mkdir()
    hooks = tmp_path / "no-hooks"
    hooks.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Janitor Test")
    _git(repo, "config", "user.email", "janitor-test@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "core.hooksPath", str(hooks))
    (repo / "README.md").write_text("[gone](./vanished-page.md)\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "initial")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(repo)
    return repo


def _unfixable() -> Finding:
    return Finding(
        probe="links",
        category="broken_link",
        message="Broken link to ./vanished-page.md",
        severity="warning",
        fixable=False,
        file_path="README.md",
        line_number=1,
    )


def _state(repo_root: str, *, dry_run: bool) -> dict:
    finding = _unfixable()
    return {
        "repo_root": repo_root,
        "scope": ["links"],
        "auto_fix": True,
        "dry_run": dry_run,
        "silent": False,
        "create_pr": False,
        "reporter_type": "github",
        "probe_results": [],
        "all_findings": [finding],
        "fix_actions": [],
        "unfixable_findings": [finding],
        "report_url": None,
        "exit_code": 0,
        "halt_reason": None,
    }


@pytest.mark.parametrize(
    "existing_list",
    ["[]", '[{"url": "' + EXISTING_URL + '"}]'],
    ids=["no-open-report", "open-report-exists"],
)
def test_requirement_1_dry_run_reporter_neither_creates_nor_updates(
    existing_list, tmp_path, gh_log, monkeypatch, capsys
):
    """Requirement 1: dry_run true reaches neither create_report nor update_report."""
    monkeypatch.setenv("GH_STANDIN_LIST", existing_list)

    result = n2_reporter(_state(str(tmp_path), dry_run=True))

    calls = _calls(gh_log)
    assert "issue create" not in calls
    assert "issue edit" not in calls
    assert result["report_url"] is None
    assert result["exit_code"] == 1
    expected_body = build_report_body([_unfixable()], [], [])
    assert expected_body in capsys.readouterr().out


@pytest.mark.parametrize(
    ("existing_list", "verb", "url"),
    [("[]", "issue create", CREATED_URL),
     ('[{"url": "' + EXISTING_URL + '"}]', "issue edit", EXISTING_URL)],
    ids=["creates", "updates"],
)
def test_control_without_dry_run_the_reporter_files_through_gh(
    existing_list, verb, url, tmp_path, gh_log, monkeypatch
):
    """Control: the stand-in records the filing a non-dry run makes (passes before and after)."""
    monkeypatch.setenv("GH_STANDIN_LIST", existing_list)

    result = n2_reporter(_state(str(tmp_path), dry_run=False))

    assert verb in _calls(gh_log)
    assert result["report_url"] == url
    assert result["exit_code"] == 1


def test_requirement_1_bare_run_files_nothing_and_prints_the_report(
    repo_with_unfixable_link, gh_log, capsys, operator_alerts
):
    """Requirement 1 end to end: main() without --apply, default github reporter."""
    rc = janitor.main(["--scope", "links"])

    captured = capsys.readouterr()
    calls = _calls(gh_log)
    assert rc == janitor.EXIT_UNFIXABLE
    assert "issue create" not in calls
    assert "issue edit" not in calls
    assert "vanished-page.md" in captured.out
    assert CREATED_URL not in captured.out
    assert operator_alerts == []


def _help_text(capsys) -> str:
    with pytest.raises(SystemExit):
        janitor.parse_args(["--help"])
    return " ".join(capsys.readouterr().out.split())


def test_requirement_2_apply_help_no_longer_says_the_dry_run_files_the_report(capsys):
    """Requirement 2: the --apply help stops naming the report as still filed."""
    help_text = _help_text(capsys)
    assert "still filed" not in help_text
    assert "report of unfixable findings is printed" in help_text


def test_requirement_2_module_docstring_no_longer_says_the_report_is_filed():
    text = " ".join((janitor.__doc__ or "").split())
    assert "still filed" not in text
