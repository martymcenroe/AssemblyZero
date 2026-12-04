"""Tests for tools/repo_drift_check.py (Issue #1077)."""
import importlib.util
import json
import re
import subprocess
from pathlib import Path
from unittest.mock import patch

# Load the tools/ script as a module without polluting sys.path with the whole tools dir.
TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
_spec = importlib.util.spec_from_file_location(
    "repo_drift_check", TOOLS_DIR / "repo_drift_check.py"
)
repo_drift_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(repo_drift_check)

# #3609: the Projects root as the checker derives it, in its Git Bash and
# Windows spellings; never written out.
GB = repo_drift_check._ROOT["git_bash"]
WIN = repo_drift_check._ROOT["windows"]


# ---- extract_handoff_body ----

def test_extract_handoff_body_returns_text_unchanged_when_no_markers():
    text = f"Just a plain handoff body. {GB}/foo here."
    assert repo_drift_check.extract_handoff_body(text) == text


def test_extract_handoff_body_returns_only_last_handoff_block():
    text = (
        "preamble\n"
        "<!-- handoff-start -->\n"
        f"first handoff body {GB}/older\n"
        "<!-- handoff-end -->\n"
        "interlude\n"
        "<!-- handoff-start -->\n"
        f"newest body {GB}/newer\n"
        "<!-- handoff-end -->\n"
        "trailing\n"
    )
    body = repo_drift_check.extract_handoff_body(text)
    assert "newer" in body
    assert "older" not in body
    assert "preamble" not in body
    assert "trailing" not in body


# ---- parse_repo_names (pure regex, no filesystem) ----

def test_parse_repo_names_dedupes_and_preserves_order():
    text = (
        f"Touched {GB}/alpha and "
        f"{WIN}\\beta and "
        f"Projects/gamma. Then back to {GB}/alpha."
    )
    names = repo_drift_check.parse_repo_names(text)
    assert names == ["alpha", "beta", "gamma"]


def test_parse_repo_names_filters_denylist():
    text = (
        f"{GB}/legit "
        f"{GB}/node_modules "
        f"{GB}/.git"
    )
    names = repo_drift_check.parse_repo_names(text)
    assert names == ["legit"]


def test_parse_repo_names_skips_filenames_with_extensions():
    # "Projects/CLAUDE.md" names a file, not a repository. #4231: it is not
    # captured at all, since a missing repository is now reported rather than
    # dropped, and a file must not be mistaken for one.
    text = f"{GB}/CLAUDE.md was edited"
    names = repo_drift_check.parse_repo_names(text)
    assert names == []


def test_parse_repo_names_empty_when_no_paths():
    assert repo_drift_check.parse_repo_names("nothing relevant here") == []


# ---- extract_repo_names (regex + filesystem validation) ----

def test_extract_repo_names_drops_names_without_real_directories(tmp_path, monkeypatch):
    fake_root = tmp_path / "Projects"
    (fake_root / "real").mkdir(parents=True)
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)
    text = f"{GB}/real and {GB}/CLAUDE.md"
    names = repo_drift_check.extract_repo_names(text)
    assert names == ["real"]


def test_extract_repo_names_strips_worktree_suffix_when_parent_exists(tmp_path, monkeypatch):
    fake_root = tmp_path / "Projects"
    (fake_root / "alpha").mkdir(parents=True)
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)

    text = f"Worked in {GB}/alpha-1099 today."
    names = repo_drift_check.extract_repo_names(text)
    assert names == ["alpha"]


def test_extract_repo_names_keeps_a_missing_repo_so_it_is_reported(tmp_path, monkeypatch):
    """#4231: dropping a named repo that is not there is how a wrong root read as clean."""
    fake_root = tmp_path / "Projects"
    fake_root.mkdir(parents=True)
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)

    text = f"{GB}/standalone-1077"
    names = repo_drift_check.extract_repo_names(text)
    assert names == ["standalone-1077"]
    report = repo_drift_check.build_report(text)
    assert [r["status"] for r in report["repos"]] == ["missing"]
    assert "standalone-1077" in repo_drift_check.format_error_report(report)


def test_two_present_and_one_missing(tmp_path, monkeypatch):
    fake_root = tmp_path / "Projects"
    for name in ("one", "two"):
        (fake_root / name).mkdir(parents=True)
    (fake_root / "CLAUDE.md").write_text("x")
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)
    text = "Projects/one, Projects/two, Projects/gone and Projects/CLAUDE.md."
    assert repo_drift_check.extract_repo_names(text) == ["one", "two", "gone"]


def test_the_root_is_derived_not_spelled(tmp_path, monkeypatch):
    from assemblyzero.core import projects_root as pr

    source = Path(repo_drift_check.__file__).read_text(encoding="utf-8")
    assert not re.search(r"""Path\(\s*["'][A-Za-z]:""", source)
    assert repo_drift_check._effective_roots() == pr.projects_roots()

    # Without a host config pointer, the fallback derives the checkout's parent (#4826).
    monkeypatch.setattr(pr, "CONFIG_PATH", tmp_path / "no-config.json")
    assert pr.PROJECTS == Path(repo_drift_check.__file__).resolve().parents[2]
    assert repo_drift_check._effective_roots() == [
        Path(repo_drift_check.__file__).resolve().parents[2]
    ]


def test_extract_repo_names_keeps_suffix_name_when_full_path_exists(tmp_path, monkeypatch):
    # If the full "name-NNNN" path actually exists (e.g., a real repo that
    # happens to end in digits), keep it instead of incorrectly stripping.
    fake_root = tmp_path / "Projects"
    (fake_root / "standalone-1077").mkdir(parents=True)
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)

    text = f"{GB}/standalone-1077"
    names = repo_drift_check.extract_repo_names(text)
    assert names == ["standalone-1077"]


# ---- _run_git ----

def test_run_git_returns_timeout_code_on_subprocess_timeout(tmp_path):
    with patch.object(
        repo_drift_check.subprocess,
        "run",
        side_effect=subprocess.TimeoutExpired(cmd="git", timeout=30),
    ):
        rc, _stdout, stderr = repo_drift_check._run_git(["status"], tmp_path)
    assert rc == 124
    assert "timeout" in stderr


def test_run_git_returns_127_when_git_missing(tmp_path):
    with patch.object(
        repo_drift_check.subprocess, "run", side_effect=FileNotFoundError
    ):
        rc, _, stderr = repo_drift_check._run_git(["status"], tmp_path)
    assert rc == 127
    assert "not found" in stderr


# ---- check_repo_drift -- non-existent and non-git paths ----

def test_check_repo_drift_marks_missing_for_nonexistent_path(tmp_path, monkeypatch):
    fake_root = tmp_path / "Projects"
    fake_root.mkdir()
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)
    result = repo_drift_check.check_repo_drift("nope")
    assert result["status"] == "missing"
    assert result["name"] == "nope"


def test_check_repo_drift_marks_not_git_when_dir_lacks_dot_git(tmp_path, monkeypatch):
    fake_root = tmp_path / "Projects"
    (fake_root / "plain-dir").mkdir(parents=True)
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)
    result = repo_drift_check.check_repo_drift("plain-dir")
    assert result["status"] == "not_git"


# ---- check_repo_drift -- happy paths via _run_git mocking ----

def _make_git_responder(responses: dict[tuple, tuple]) -> callable:
    """
    Build a fake _run_git that returns canned responses keyed by the args tuple.
    Any unmatched call returns (1, '', 'unmatched'); helps surface test gaps.
    """
    def _fake(args, cwd):
        return responses.get(tuple(args), (1, "", f"unmatched: {args}"))
    return _fake


def test_check_repo_drift_reports_in_sync_when_both_counts_zero(tmp_path, monkeypatch):
    fake_root = tmp_path / "Projects"
    repo = fake_root / "alpha"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)

    responses = {
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): (0, "origin/main", ""),
        ("fetch", "origin", "--quiet"): (0, "", ""),
        ("rev-list", "--count", "main..origin/main"): (0, "0", ""),
        ("rev-list", "--count", "origin/main..main"): (0, "0", ""),
    }
    monkeypatch.setattr(repo_drift_check, "_run_git", _make_git_responder(responses))

    result = repo_drift_check.check_repo_drift("alpha")
    assert result["status"] == "in_sync"
    assert result["behind"] == 0
    assert result["ahead"] == 0
    assert result["branch"] == "main"


def test_check_repo_drift_reports_drift_with_counts(tmp_path, monkeypatch):
    fake_root = tmp_path / "Projects"
    repo = fake_root / "beta"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)

    responses = {
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): (0, "origin/main", ""),
        ("fetch", "origin", "--quiet"): (0, "", ""),
        ("rev-list", "--count", "main..origin/main"): (0, "3", ""),
        ("rev-list", "--count", "origin/main..main"): (0, "1", ""),
    }
    monkeypatch.setattr(repo_drift_check, "_run_git", _make_git_responder(responses))

    result = repo_drift_check.check_repo_drift("beta")
    assert result["status"] == "drift"
    assert result["behind"] == 3
    assert result["ahead"] == 1


def test_check_repo_drift_reports_fetch_error_when_fetch_fails(tmp_path, monkeypatch):
    fake_root = tmp_path / "Projects"
    repo = fake_root / "gamma"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)

    responses = {
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): (0, "origin/main", ""),
        ("fetch", "origin", "--quiet"): (128, "", "could not resolve host"),
    }
    monkeypatch.setattr(repo_drift_check, "_run_git", _make_git_responder(responses))

    result = repo_drift_check.check_repo_drift("gamma")
    assert result["status"] == "fetch_error"
    assert "could not resolve" in result["error"]


def test_check_repo_drift_falls_back_to_main_when_origin_head_unset(tmp_path, monkeypatch):
    fake_root = tmp_path / "Projects"
    repo = fake_root / "delta"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)

    responses = {
        # symbolic-ref fails (no origin/HEAD) -- script should fall through to checking 'main' / 'master'
        ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): (1, "", "no symbolic ref"),
        ("rev-parse", "--verify", "refs/heads/main"): (0, "", ""),
        ("fetch", "origin", "--quiet"): (0, "", ""),
        ("rev-list", "--count", "main..origin/main"): (0, "0", ""),
        ("rev-list", "--count", "origin/main..main"): (0, "0", ""),
    }
    monkeypatch.setattr(repo_drift_check, "_run_git", _make_git_responder(responses))

    result = repo_drift_check.check_repo_drift("delta")
    assert result["branch"] == "main"
    assert result["status"] == "in_sync"


# ---- format_text_report ----

def test_format_text_report_quiet_returns_empty_when_no_drift_or_errors():
    report = {"repos": [{"name": "x", "status": "in_sync", "behind": 0, "ahead": 0, "branch": "main"}]}
    assert repo_drift_check.format_text_report(report, quiet=True) == ""


def test_format_text_report_lists_drift_with_pull_hint():
    report = {
        "repos": [
            {"name": "alpha", "status": "drift", "behind": 2, "ahead": 0, "branch": "main"},
        ]
    }
    out = repo_drift_check.format_text_report(report, quiet=False)
    assert "alpha" in out
    assert "2 behind origin/main" in out
    assert "pull before any local work" in out


def test_format_text_report_handles_no_repos_gracefully():
    report = {"repos": []}
    assert "No repo references" in repo_drift_check.format_text_report(report, quiet=False)


# ---- main (CLI integration) ----

def test_main_emits_json_when_flag_passed(tmp_path, monkeypatch, capsys):
    # Set up a fake Projects root with one real "real-repo" dir lacking .git --
    # this drives extract_repo_names through the dir-validation path AND lets
    # check_repo_drift report "not_git" so we exercise the error-exit-code branch.
    fake_root = tmp_path / "Projects"
    (fake_root / "real-repo").mkdir(parents=True)
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)

    handoff = tmp_path / "h.md"
    handoff.write_text(f"Worked in {GB}/real-repo today.", encoding="utf-8")

    rc = repo_drift_check.main(["--handoff", str(handoff), "--json"])
    captured = capsys.readouterr()
    parsed = json.loads(captured.out)
    assert parsed["names_extracted"] == ["real-repo"]
    assert parsed["repos"][0]["status"] == "not_git"
    # #1566: non-fetch check failures exit 3 (fetch_error is 2); the
    # failure detail reaches stderr even in --json mode.
    assert rc == 3
    assert "could not be checked" in captured.err


def test_main_filters_filename_false_positives_via_dir_check(tmp_path, monkeypatch, capsys):
    # Regression test for the actual bug surfaced in smoke testing:
    # "<root>/CLAUDE.md" used to extract as "CLAUDE.md".
    # After the fix, the regex captures "CLAUDE" (period excluded from char class)
    # and the dir-check filter drops it because no "CLAUDE" directory exists.
    fake_root = tmp_path / "Projects"
    fake_root.mkdir()
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)

    handoff = tmp_path / "h.md"
    handoff.write_text(
        f"Edited {WIN}\\CLAUDE.md and "
        f"{GB}/dependabot-fleet.log today.",
        encoding="utf-8",
    )

    rc = repo_drift_check.main(["--handoff", str(handoff), "--json"])
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["names_extracted"] == []
    assert parsed["repos"] == []
    assert rc == 0  # no extracted repos = no errors


def test_main_returns_1_when_handoff_path_missing(tmp_path, capsys):
    rc = repo_drift_check.main(["--handoff", str(tmp_path / "nope.md")])
    assert rc == 1
    err = capsys.readouterr().err
    assert "not found" in err


# ---- #1566: --quiet must never silence check failures ----

def _error_report():
    return {
        "repos": [
            {"name": "alpha", "status": "fetch_error", "behind": 0, "ahead": 0,
             "branch": "main", "error": "authentication failed"},
            {"name": "beta", "status": "in_sync", "behind": 0, "ahead": 0,
             "branch": "main"},
        ]
    }


def test_stdout_report_omits_error_repos():
    """Errors are stderr's job; a stdout consumer must never see a failed
    check rendered as part of the answer."""
    out = repo_drift_check.format_text_report(_error_report(), quiet=True)
    assert "alpha" not in out
    assert "fetch_error" not in out


def test_error_report_names_repo_status_and_detail():
    err = repo_drift_check.format_error_report(_error_report())
    assert "could not be checked" in err
    assert "alpha: fetch_error (authentication failed)" in err
    assert "beta" not in err


def test_main_quiet_fetch_error_exits_2_with_stderr_detail(tmp_path, monkeypatch, capsys):
    """The 2026-06-09 incident shape: quiet mode, every fetch failing.
    Exit must be 2 and stderr must say why — never empty-and-ambiguous."""
    fake_root = tmp_path / "Projects"
    (fake_root / "real-repo").mkdir(parents=True)
    monkeypatch.setattr(repo_drift_check, "PROJECTS_ROOT", fake_root)
    monkeypatch.setattr(
        repo_drift_check, "check_repo_drift",
        lambda name: {"name": name, "status": "fetch_error", "behind": 0,
                      "ahead": 0, "branch": "main", "error": "auth token invalid"},
    )

    handoff = tmp_path / "h.md"
    handoff.write_text(f"Worked in {GB}/real-repo today.", encoding="utf-8")

    rc = repo_drift_check.main(["--handoff", str(handoff), "--quiet"])
    captured = capsys.readouterr()
    assert rc == 2
    assert captured.out == ""
    assert "auth token invalid" in captured.err
