"""N9 cleanup helpers: unmeasured coverage, iteration counting, UTF-8 output,
and the branch decision taken from exit codes (#3018, #3019, #3020, #3022).

Real files and real git in ``tmp_path``. The only wrappers are recording spies
that call through to the real function; nothing here replaces behaviour.
"""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest

from assemblyzero.workflows.testing.nodes import cleanup_helpers as ch
from assemblyzero.workflows.testing.nodes.cleanup_helpers import IterationSnapshot

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / "assemblyzero" / "workflows"


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert res.returncode == 0, f"git {' '.join(args)} failed: {res.stderr}"
    return res.stdout.strip()


def _commit(repo: Path, message: str) -> None:
    _git(
        repo,
        "-c", "user.name=t",
        "-c", "user.email=t@example.invalid",
        "-c", "commit.gpgsign=false",
        "commit", "-q", "-m", message,
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A real repository with one commit on ``main``. Git may not walk above
    ``tmp_path``, so no enclosing repository can answer for it."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a.txt").write_text("a\n", encoding="utf-8")
    _git(root, "add", "a.txt")
    _commit(root, "first")
    return root


def _spy_run_command(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record each argv ``cleanup_helpers`` runs, then run it for real."""
    calls: list[list[str]] = []
    real = ch.run_command

    def spy(command, *args, **kwargs):
        calls.append(list(command))
        return real(command, *args, **kwargs)

    monkeypatch.setattr(ch, "run_command", spy)
    return calls


# --- #3020: the summary is written as UTF-8 ---------------------------------


def test_3020_summary_is_written_with_an_explicit_utf8_encoding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Requirement 1. The Ubuntu locale is UTF-8, so the bytes alone would pass
    on the untouched code; the recorded ``encoding="utf-8"`` keyword is the
    assertion that fails without the fix (on Windows the locale is cp1252)."""
    recorded: list[dict] = []
    real = Path.write_text

    def spy(self, *args, **kwargs):
        recorded.append(dict(kwargs))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", spy)

    path = ch.write_learning_summary(tmp_path, "# Learning Summary — x\n")

    assert recorded == [{"encoding": "utf-8"}]
    assert b"\xe2\x80\x94" in path.read_bytes()


def _write_text_calls_without_encoding() -> list[str]:
    """Every ``<expr>.write_text(...)`` call under ``assemblyzero/workflows``
    that does not name its encoding. An encoding counts when it is the
    ``encoding=`` keyword or the second positional argument (Path.write_text's
    own order). A ``**kwargs`` call hides its encoding, so it is a finding."""
    findings: list[str] = []
    for path in sorted(WORKFLOWS.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and func.attr == "write_text"):
                continue
            keywords = {kw.arg for kw in node.keywords}
            if "encoding" in keywords or len(node.args) >= 2:
                continue
            rel = path.relative_to(REPO_ROOT).as_posix()
            findings.append(f"{rel}:{node.lineno}")
    return findings


def test_3020_no_write_text_under_workflows_leaves_its_encoding_to_the_locale() -> None:
    """Requirement 2, the sweep, as a guard that fails on the next one."""
    findings = _write_text_calls_without_encoding()
    assert findings == [], (
        "write_text without an encoding (written in the locale codepage): "
        + ", ".join(findings)
    )


# --- #3022: whether the branch exists is git's exit code, not its prose -----


def test_3022_a_merged_branch_is_deleted(repo: Path) -> None:
    _git(repo, "branch", "issue-7")

    assert ch.delete_local_branch(repo, "issue-7") is True
    assert _git(repo, "branch", "--list", "issue-7") == ""


def test_3022_an_absent_branch_is_false_and_no_delete_runs(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer comes from ``rev-parse --verify --quiet`` before any delete,
    so git's (translatable) stderr never decides it."""
    calls = _spy_run_command(monkeypatch)

    assert ch.delete_local_branch(repo, "issue-7") is False
    assert calls, "delete_local_branch ran no git command"
    assert not [argv for argv in calls if "-d" in argv], calls


def test_3022_an_unmerged_branch_raises_and_is_kept(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A commit not reachable from HEAD, made without moving HEAD."""
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    head = _git(repo, "rev-parse", "HEAD")
    side = _git(
        repo,
        "-c", "user.name=t",
        "-c", "user.email=t@example.invalid",
        "commit-tree", tree, "-p", head, "-m", "side",
    )
    _git(repo, "branch", "issue-7", side)

    with pytest.raises(subprocess.CalledProcessError) as raised:
        ch.delete_local_branch(repo, "issue-7")

    assert raised.value.returncode != 0
    assert _git(repo, "branch", "--list", "issue-7") == "issue-7"
    assert "ERROR [N9]" in capsys.readouterr().err


def test_3022_guard_a_directory_that_is_not_a_repository_is_not_already_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Guard, not failing-first: ``rev-parse`` exits 128 outside a repository
    and 1 for an absent ref. Reading every non-zero exit as "already gone"
    (the issue's ``!= 0``) would turn a missing repository into a deleted
    branch."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plain = tmp_path / "plain"
    plain.mkdir()

    with pytest.raises(subprocess.CalledProcessError) as raised:
        ch.delete_local_branch(plain, "issue-7")

    assert raised.value.returncode == 128
    assert "ERROR [N9]" in capsys.readouterr().err


# --- #3018: an artifact with no figure is "not measured", not 0.0% -----------


def _lineage(tmp_path: Path, files: dict[str, str]) -> Path:
    lineage = tmp_path / "42-testing"
    lineage.mkdir()
    for name, text in files.items():
        (lineage / name).write_text(text, encoding="utf-8")
    return lineage


def test_3018_an_artifact_without_a_figure_is_not_measured(tmp_path: Path) -> None:
    lineage = _lineage(tmp_path, {
        "005-green-phase.txt": "pytest crashed before coverage ran\n",
        "009-green-phase.txt": "ImportError: no module named x\n",
    })

    snapshots = ch.extract_iteration_data(lineage)

    assert [s.coverage_pct for s in snapshots] == [None, None]


def test_3018_two_unmeasured_iterations_are_not_a_stall() -> None:
    assert ch.detect_stall([IterationSnapshot(1, None), IterationSnapshot(2, None)]) == (False, None)


def test_3018_a_stall_is_only_between_adjacent_measurements() -> None:
    snapshots = [
        IterationSnapshot(1, 85.0),
        IterationSnapshot(2, None),
        IterationSnapshot(3, 85.0),
    ]
    assert ch.detect_stall(snapshots) == (False, None)


def test_3018_kept_two_equal_measurements_are_a_stall() -> None:
    snapshots = [IterationSnapshot(1, 85.0), IterationSnapshot(2, 85.0)]
    assert ch.detect_stall(snapshots) == (True, 2)


def test_3018_an_unmeasured_row_renders_a_dash(tmp_path: Path) -> None:
    data = ch.LearningSummaryData(
        issue_number=42,
        outcome="SUCCESS",
        final_coverage=96.0,
        target_coverage=95.0,
        total_iterations=2,
        stall_detected=False,
        stall_iteration=None,
        iteration_snapshots=[IterationSnapshot(1, None), IterationSnapshot(2, 85.0)],
    )

    text = ch.render_learning_summary(data)

    assert "| 1 | — | — |" in text
    assert "| 2 | 85.0% | — |" in text
    assert "None%" not in text
    assert "0.0%" not in text


def test_3018_two_unmeasured_artifacts_end_with_no_stall_claimed(tmp_path: Path) -> None:
    lineage = _lineage(tmp_path, {
        "005-green-phase.txt": "pytest crashed before coverage ran\n",
        "009-green-phase.txt": "ImportError: no module named x\n",
    })

    data = ch.build_learning_summary(lineage, 42, "SUCCESS", 96.0, 95.0)
    text = ch.render_learning_summary(data)

    assert data.stall_detected is False
    assert data.stall_iteration is None
    assert "Coverage stalled" not in text


# --- #3019: iterations in numeric order, LLM exchanges are not iterations ----


def test_3019_artifacts_sort_by_their_numeric_prefix(tmp_path: Path) -> None:
    """Unpadded prefixes: a name sort puts ``10-`` before ``2-``."""
    lineage = _lineage(tmp_path, {
        "2-green-phase.txt": "Coverage: 20.0%\n",
        "10-green-phase.txt": "Coverage: 30.0%\n",
        "green-phase-extra.txt": "Coverage: 40.0%\n",
    })

    snapshots = ch.extract_iteration_data(lineage)
    data = ch.build_learning_summary(lineage, 42, "SUCCESS", 96.0, 95.0)

    assert [(s.iteration, s.coverage_pct) for s in snapshots] == [
        (1, 20.0), (2, 30.0), (3, 40.0),
    ]
    assert [name for name, _ in data.key_artifacts] == [
        "2-green-phase.txt", "10-green-phase.txt", "green-phase-extra.txt",
    ]


def test_3019_a_prompt_and_response_about_a_coverage_file_are_not_iterations(
    tmp_path: Path,
) -> None:
    """The names real lineage carries (an LLM exchange about
    ``check_coverage.py``) beside the one N5 output of the round."""
    lineage = _lineage(tmp_path, {
        "029-prompt-assemblyzero-workflows-testing-nodes-check_coverage.py.md": "Coverage: 10.0%\n",
        "030-response-assemblyzero-workflows-testing-nodes-check_coverage.py.md": "Coverage: 10.0%\n",
        "031-green-phase.txt": "Coverage: 96.0%\n",
    })

    snapshots = ch.extract_iteration_data(lineage)
    data = ch.build_learning_summary(lineage, 42, "SUCCESS", 96.0, 95.0)

    assert [(s.iteration, s.coverage_pct) for s in snapshots] == [(1, 96.0)]
    assert data.total_iterations == 1
    assert not [r for r in data.recommendations if "High iteration count" in r]
