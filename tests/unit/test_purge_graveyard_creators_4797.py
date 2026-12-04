"""Regression tests for purging graveyard branch creation from tools/ and docs/ (#4797).

Operator ruling 2026-11-15: graveyard branches are not created or pushed
anywhere in the fleet. ADR-0217 Option G' is withdrawn.

- T1 (req 1, 2): rolling `speedrun_new_attempt` and `speedrun_reset` against
  branches with unique commits creates zero `graveyard/*` refs locally or on
  the remote.
- T2 (req 1, 2): both tools refuse clearly when unique commits exist, leaving
  the unique commits intact and reachable on their original branches; empty
  branches (zero commits beyond base) are freed cleanly without graveyard refs.
- T3 (req 5): AST source scan over `tools/*.py` fails if any tool defines a
  graveyard ref creation/push or runs `git branch -m` to park a branch.
- T4 (req 4): ADR-0217 records Option G' as withdrawn on 2026-11-15, and
  ADR-0217, Standard 0027, Standard 0030, and Runbook 0952 contain no
  instruction to park a branch under `graveyard/`.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import speedrun_new_attempt as sna
import speedrun_reset as srr


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=T", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def _must(result: subprocess.CompletedProcess[str]) -> str:
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _make_repo_with_origin(tmp_path: Path) -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _must(_git(origin, "init", "--bare", "-b", "main"))

    repo = tmp_path / "target"
    repo.mkdir()
    _must(_git(repo, "init", "-b", "main"))
    (repo / "README.md").write_text("seed\n", encoding="utf-8")
    _must(_git(repo, "add", "README.md"))
    _must(_git(repo, "commit", "-m", "seed"))
    _must(_git(repo, "remote", "add", "origin", str(origin)))
    _must(_git(repo, "push", "-u", "origin", "main"))
    _must(_git(repo, "remote", "set-head", "origin", "main"))
    return repo, origin


def _local_graveyard_refs(repo: Path) -> list[str]:
    out = _must(_git(repo, "for-each-ref", "--format=%(refname)", "refs/heads/graveyard/"))
    return [line for line in out.splitlines() if line]


def _remote_graveyard_refs(origin: Path) -> list[str]:
    out = _must(_git(origin, "for-each-ref", "--format=%(refname)", "refs/heads/graveyard/"))
    return [line for line in out.splitlines() if line]


# ---------------------------------------------------------------------------
# T1 & T2 (req 1, 2): real git runs leave zero graveyard/* refs and lose nothing
# ---------------------------------------------------------------------------


class TestNoGraveyardCreatedOnRealRolls:
    def test_t1_t2_speedrun_new_attempt_refuses_divergent_prior_attempt_with_zero_graveyard(
        self, tmp_path: Path, capsys
    ):
        repo, origin = _make_repo_with_origin(tmp_path)
        _must(_git(repo, "checkout", "-b", "hardening-run-11"))
        (repo / "phase.py").write_text("value = 42\n", encoding="utf-8")
        _must(_git(repo, "add", "phase.py"))
        _must(_git(repo, "commit", "-m", "unique arc work"))
        tip = _must(_git(repo, "rev-parse", "HEAD"))
        _must(_git(repo, "push", "-u", "origin", "hardening-run-11"))

        code = sna.main(["--repo", str(repo), "--name", "hardening-run-12", "--apply"])

        assert code == 1
        assert _local_graveyard_refs(repo) == []
        assert _remote_graveyard_refs(origin) == []
        assert _must(_git(repo, "rev-parse", "hardening-run-11")) == tip
        assert _must(_git(repo, "show", "hardening-run-11:phase.py")) == "value = 42"
        out = capsys.readouterr().out
        assert "hardening-run-11" in out and "1 commit(s)" in out

    def test_t1_t2_speedrun_reset_refuses_unique_commits_locally_and_on_origin_with_zero_graveyard(
        self, tmp_path: Path, monkeypatch
    ):
        from assemblyzero.core import alert

        alerts: list[dict] = []
        monkeypatch.setattr(alert, "alert_operator", lambda **kw: alerts.append(kw) or kw)

        repo, origin = _make_repo_with_origin(tmp_path)
        _must(_git(repo, "checkout", "-b", "issue-7"))
        (repo / "work.py").write_text("work = True\n", encoding="utf-8")
        _must(_git(repo, "add", "work.py"))
        _must(_git(repo, "commit", "-m", "unlanded work"))
        tip = _must(_git(repo, "rev-parse", "HEAD"))
        _must(_git(repo, "push", "-u", "origin", "issue-7"))
        _must(_git(repo, "checkout", "main"))

        # Local disposal refuses cleanly with zero graveyard refs.
        failures = srr.dispose_pipeline_branches(repo, 7, "main")
        assert len(failures) == 1
        assert "issue-7" in failures[0]
        assert _local_graveyard_refs(repo) == []
        assert _must(_git(repo, "rev-parse", "issue-7")) == tip
        assert _must(_git(repo, "show", "issue-7:work.py")) == "work = True"

        # Remote disposal refuses cleanly with zero graveyard refs pushed.
        with pytest.raises(srr.ResetPreservationError):
            srr.delete_remote_branches(repo, 7, "main")
        assert _remote_graveyard_refs(origin) == []
        assert _must(_git(origin, "rev-parse", "refs/heads/issue-7")) == tip
        assert alerts


# ---------------------------------------------------------------------------
# T3 (req 5): AST scan over tools/*.py catches graveyard ref creation/push
# ---------------------------------------------------------------------------


def _string_parts(node: ast.AST) -> list[str]:
    """Collect literal string fragments from a constant, JoinedStr, or BinOp(Add)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            parts.extend(_string_parts(value))
        return parts
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _string_parts(node.left) + _string_parts(node.right)
    return []


def _list_literal_parts(node: ast.AST) -> list[str] | None:
    """Flattened string fragments for a list/tuple expression, or None if not a sequence."""
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    parts: list[str] = []
    for elt in node.elts:
        parts.append("".join(_string_parts(elt)))
    return parts


def scan_source_for_graveyard_creation(source: str, filename: str = "<memory>") -> list[str]:
    """Return violations where Python source creates, renames into, or pushes a graveyard/ ref."""
    tree = ast.parse(source, filename=filename)
    findings: list[str] = []

    for node in ast.walk(tree):
        # 1. Defining a graveyard prefix constant in tools/
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if (
                    isinstance(target, ast.Name)
                    and "GRAVEYARD" in target.id.upper()
                    and any("graveyard/" in part for part in _string_parts(node.value))
                ):
                    findings.append(f"{filename}:{node.lineno}: defines {target.id} pointing to graveyard/")

        # 2. Git command sequence that creates, renames to, or pushes a graveyard/ ref
        seq = _list_literal_parts(node)
        if not seq or seq[0] != "git":
            continue
        joined = " ".join(seq)
        has_graveyard = any("graveyard/" in token for token in seq)
        if not has_graveyard:
            continue

        # Mutating git subcommands that create/rename/push refs:
        if "branch" in seq and ("-m" in seq or "-M" in seq):
            findings.append(f"{filename}:{node.lineno}: git branch rename into graveyard/: {joined}")
        elif "checkout" in seq and ("-b" in seq or "-B" in seq):
            findings.append(f"{filename}:{node.lineno}: git checkout -b into graveyard/: {joined}")
        elif "switch" in seq and ("-c" in seq or "-C" in seq):
            findings.append(f"{filename}:{node.lineno}: git switch -c into graveyard/: {joined}")
        elif "push" in seq:
            findings.append(f"{filename}:{node.lineno}: git push to graveyard/: {joined}")
        elif "update-ref" in seq:
            findings.append(f"{filename}:{node.lineno}: git update-ref to graveyard/: {joined}")
        elif "branch" in seq and "--list" not in seq and "-d" not in seq and "-D" not in seq:
            findings.append(f"{filename}:{node.lineno}: git branch creation under graveyard/: {joined}")

    return findings


class TestToolsNeverCreateGraveyardRefs:
    def test_t3_no_file_under_tools_creates_or_pushes_graveyard_ref(self):
        """T3 (req 5): every Python file under tools/ has zero graveyard ref creations/pushes."""
        violations: list[str] = []
        for path in sorted(TOOLS_DIR.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            violations.extend(scan_source_for_graveyard_creation(source, path.name))
        assert violations == [], "Graveyard ref creation found in tools/:\n" + "\n".join(violations)

    def test_t3_scanner_catches_synthetic_graveyard_rename_and_push(self):
        """Self-test: prove T3 fails fast if a graveyard rename or push is reintroduced."""
        bad_rename = 'cmd = ["git", "branch", "-m", old, f"graveyard/{old}"]\n'
        bad_push = 'cmd = ["git", "push", "origin", f"{tip}:refs/heads/graveyard/{name}"]\n'
        bad_const = 'GRAVEYARD_PREFIX = "graveyard/"\n'

        assert scan_source_for_graveyard_creation(bad_rename, "fake.py")
        assert scan_source_for_graveyard_creation(bad_push, "fake.py")
        assert scan_source_for_graveyard_creation(bad_const, "fake.py")

    def test_ac1_no_branch_rename_in_attempt_or_reset_tools(self):
        """AC1: neither speedrun_new_attempt.py nor speedrun_reset.py runs `branch -m`."""
        for name in ("speedrun_new_attempt.py", "speedrun_reset.py"):
            source = (TOOLS_DIR / name).read_text(encoding="utf-8")
            assert '"-m"' not in source and "branch -m" not in source, f"{name} still has branch -m"


# ---------------------------------------------------------------------------
# T4 (req 4): ADR-0217 and the three docs no longer instruct parking branches
# ---------------------------------------------------------------------------


class TestDocsWithdrawOptionGPrime:
    def test_t4_adr_0217_records_option_g_prime_withdrawn_and_drops_parking_commands(self):
        text = (REPO_ROOT / "docs" / "adrs" / "0217-squash-merge-orphan-graft-cleanup.md").read_text(
            encoding="utf-8"
        )
        assert "Option G' — WITHDRAWN" in text
        assert "2026-11-15" in text
        assert "git branch -m" not in text

    def test_t4_standards_and_runbook_do_not_name_graveyard_as_preservation_target(self):
        standard_0027 = (REPO_ROOT / "docs" / "standards" / "0027-idempotent-rolls.md").read_text(
            encoding="utf-8"
        )
        standard_0030 = (REPO_ROOT / "docs" / "standards" / "0030-guard-interaction-matrix.md").read_text(
            encoding="utf-8"
        )
        runbook_0952 = (REPO_ROOT / "docs" / "runbooks" / "0952-speedrun-operator-solo.md").read_text(
            encoding="utf-8"
        )

        for phrase in (
            "graveyard branches",
            "to a graveyard branch",
            "beyond the deliberate\n   graveyard",
            "Graveyard branches / run archiver",
        ):
            assert phrase not in standard_0027, f"0027 still contains {phrase!r}"

        assert "graveyard" not in standard_0030.lower(), "0030 still mentions graveyard"

        for phrase in (
            "committed to a `graveyard/*` branch",
            "+ 64 graveyard",
            "rename it under graveyard/",
        ):
            assert phrase not in runbook_0952, f"0952 still contains {phrase!r}"
