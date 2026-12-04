"""Regression tests for purging graveyard branch creation from tools/, assemblyzero/, and docs/ (#4797, #4883).

Operator ruling 2026-11-15: graveyard branches are not created or pushed
anywhere in the fleet. ADR-0217 Option G' is withdrawn.

- #4797 T1/T2: rolling `speedrun_new_attempt` and `speedrun_reset` against
  branches with unique commits creates zero `graveyard/*` refs locally or on
  the remote and loses no commits.
- #4883 T1/T2/T3: `leavings.preserve_and_clear`, `worktrees.sweep_pipeline_worktrees`,
  and `stages._reconcile_stale_remote_branch` create zero `graveyard/*` refs
  locally or on origin and lose no content or commits.
- #4797 T3 / #4883 T4: repository-wide AST source scan over `tools/**/*.py` and
  `assemblyzero/**/*.py` fails if any module defines a graveyard prefix constant
  or invokes a mutating git command targeting `graveyard/`.
- #4797 T4: ADR-0217 records Option G' as withdrawn on 2026-11-15, and ADR-0217,
  Standard 0027, Standard 0030, and Runbook 0952 contain no instruction to park
  a branch under `graveyard/`.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
PKG_DIR = REPO_ROOT / "assemblyzero"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import speedrun_new_attempt as sna
import speedrun_reset as srr

from assemblyzero.speedrun.leavings import preserve_and_clear
from assemblyzero.speedrun.worktrees import (
    pipeline_worktree_path,
    sweep_pipeline_worktrees,
)
from assemblyzero.workflows.orchestrator import stages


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

    def test_4883_t1_leavings_preserve_and_clear_uses_snapshot_with_zero_graveyard(
        self, tmp_path: Path
    ):
        """#4883 T1 (R1): preserve_and_clear snapshots locally with zero graveyard/* refs."""
        repo, origin = _make_repo_with_origin(tmp_path)
        rel = "docs/lld/active/LLD-007.md"
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# LLD-007\n\nimportant draft\n", encoding="utf-8")

        res = preserve_and_clear(repo, [rel], log=lambda _m: None)

        assert res.problems == []
        assert res.branch is None
        assert res.preserved_dir is not None
        assert not target.exists()
        preserved = res.preserved_dir / rel
        assert preserved.read_text(encoding="utf-8") == "# LLD-007\n\nimportant draft\n"
        assert _local_graveyard_refs(repo) == []
        assert _remote_graveyard_refs(origin) == []

    def test_4883_t2_worktrees_sweep_keeps_dirty_worktree_with_zero_graveyard(
        self, tmp_path: Path, operator_alerts
    ):
        """#4883 T2 (R2): sweep_pipeline_worktrees keeps dirty worktree intact with zero graveyard/*."""
        repo, origin = _make_repo_with_origin(tmp_path)
        wt_path = pipeline_worktree_path(repo, 9)
        _must(_git(repo, "worktree", "add", "-q", str(wt_path), "-b", "issue-9"))
        (wt_path / "wip.py").write_text("uncommitted = 1\n", encoding="utf-8")

        res = sweep_pipeline_worktrees(repo, log=lambda _m: None)

        assert len(res.entries) == 1
        assert res.entries[0].action == "kept-dirty"
        assert res.entries[0].branch is None
        assert not res.entries[0].ok
        assert (wt_path / "wip.py").read_text(encoding="utf-8") == "uncommitted = 1\n"
        assert _local_graveyard_refs(repo) == []
        assert _remote_graveyard_refs(origin) == []
        assert len(operator_alerts) == 1

    def test_4883_t3_orchestrator_stale_remote_refuses_with_zero_graveyard(
        self, tmp_path: Path, operator_alerts
    ):
        """#4883 T3 (R3): diverged remote branch refuses loudly without parking under graveyard/*."""
        repo, origin = _make_repo_with_origin(tmp_path)
        _must(_git(repo, "checkout", "-b", "issue-11"))
        (repo / "remote_only.py").write_text("remote = True\n", encoding="utf-8")
        _must(_git(repo, "add", "remote_only.py"))
        _must(_git(repo, "commit", "-m", "remote unique commit"))
        remote_tip = _must(_git(repo, "rev-parse", "HEAD"))
        _must(_git(repo, "push", "-u", "origin", "issue-11"))

        # Diverge local issue-11 from origin/issue-11
        _must(_git(repo, "checkout", "main"))
        _must(_git(repo, "branch", "-D", "issue-11"))
        _must(_git(repo, "checkout", "-b", "issue-11"))
        (repo / "local_only.py").write_text("local = True\n", encoding="utf-8")
        _must(_git(repo, "add", "local_only.py"))
        _must(_git(repo, "commit", "-m", "local unique commit"))
        local_tip = _must(_git(repo, "rev-parse", "HEAD"))

        with pytest.raises(RuntimeError, match="diverged"):
            stages._reconcile_stale_remote_branch(str(repo), "issue-11")

        assert _local_graveyard_refs(repo) == []
        assert _remote_graveyard_refs(origin) == []
        assert _must(_git(origin, "rev-parse", "refs/heads/issue-11")) == remote_tip
        assert _must(_git(repo, "rev-parse", "issue-11")) == local_tip
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# T3 (#4797) / T4 (#4883): AST scan over tools/ and assemblyzero/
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


def _referenced_names(node: ast.AST) -> set[str]:
    """Variable names referenced directly or inside f-strings / string additions."""
    return {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}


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

    # Collect variable names assigned a string template containing "graveyard/"
    # (catches indirect patterns like `parked = f"graveyard/{branch}"` passed to
    # `git checkout -b` or `git push origin f"{sha}:refs/heads/{parked}"`).
    graveyard_vars: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            parts = _string_parts(node.value)
            if any("graveyard/" in part for part in parts):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        graveyard_vars.add(target.id)
                        if "GRAVEYARD" in target.id.upper():
                            findings.append(
                                f"{filename}:{node.lineno}: defines {target.id} pointing to graveyard/"
                            )

    for node in ast.walk(tree):
        seq = _list_literal_parts(node)
        if not seq or seq[0] != "git":
            continue
        joined = " ".join(seq)
        has_graveyard = any("graveyard/" in token for token in seq) or any(
            bool(_referenced_names(elt) & graveyard_vars)
            for elt in node.elts
        )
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
    def test_t3_t4_no_file_under_tools_or_assemblyzero_creates_or_pushes_graveyard_ref(self):
        """#4797 T3 / #4883 T4: zero graveyard ref creations/pushes in tools/ or assemblyzero/."""
        violations: list[str] = []
        for root in (TOOLS_DIR, PKG_DIR):
            for path in sorted(root.rglob("*.py")):
                rel = path.relative_to(REPO_ROOT).as_posix()
                source = path.read_text(encoding="utf-8-sig")
                violations.extend(scan_source_for_graveyard_creation(source, rel))
        assert violations == [], (
            "Graveyard ref creation found in tools/ or assemblyzero/:\n"
            + "\n".join(violations)
        )

    def test_t3_t4_scanner_catches_direct_and_variable_bound_graveyard_creation(self):
        """Self-test: prove T3/T4 fails fast on both direct and variable-bound graveyard ops."""
        bad_rename = 'cmd = ["git", "branch", "-m", old, f"graveyard/{old}"]\n'
        bad_push = 'cmd = ["git", "push", "origin", f"{tip}:refs/heads/graveyard/{name}"]\n'
        bad_const = 'GRAVEYARD_PREFIX = "graveyard/"\n'
        bad_indirect_checkout = (
            'grave = f"graveyard/{branch}-{tag}"\n'
            'cmd = ["git", "-C", str(path), "checkout", "-b", grave]\n'
        )
        bad_indirect_push = (
            'parked = f"graveyard/{branch}-{stamp}"\n'
            'cmd = ["git", "push", "origin", f"{sha}:refs/heads/{parked}"]\n'
        )

        assert scan_source_for_graveyard_creation(bad_rename, "fake.py")
        assert scan_source_for_graveyard_creation(bad_push, "fake.py")
        assert scan_source_for_graveyard_creation(bad_const, "fake.py")
        assert scan_source_for_graveyard_creation(bad_indirect_checkout, "fake.py")
        assert scan_source_for_graveyard_creation(bad_indirect_push, "fake.py")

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
