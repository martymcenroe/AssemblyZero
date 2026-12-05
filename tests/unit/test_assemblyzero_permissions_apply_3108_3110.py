"""The permissions tool previews by default and writes only with --apply (#3108),
and merge-up never promotes a permission it cannot classify (#3110).

Every test builds its own Projects folder, master file and Projects-level file
under pytest's tmp_path and points the tool's two path getters at them; the
real permission files are never read or written. The real ``main()`` runs in
process with nothing patched but ``sys.argv`` and those two getters.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"

_spec = importlib.util.spec_from_file_location(
    "az_permissions_3108_test", TOOLS_DIR / "assemblyzero-permissions.py"
)
assert _spec is not None and _spec.loader is not None
perms_mod = importlib.util.module_from_spec(_spec)
sys.modules["az_permissions_3108_test"] = perms_mod
_spec.loader.exec_module(perms_mod)

VEND = "Bash(gh pr merge 12)"
REUSABLE = "Bash(git status:*)"
UNCLEAR_READ = "Read(/home/dev/notes.txt)"
UNCLEAR_BASH = "Bash(ls /home/dev/x)"
UNCLEAR_LONG = "Read(/home/dev/" + "notes-" * 14 + "end.txt)"
MASTER_ALLOW = ["Bash(git log:*)"]


def _write(path: Path, allow: list[str], deny: list[str] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"permissions": {"allow": list(allow), "deny": list(deny or [])}}
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    return path


def _setup(tmp_path: Path, monkeypatch, project_allow: list[str]) -> dict[str, Path]:
    """Write the three permission files under tmp_path and point the tool at them."""
    projects = tmp_path / "Projects"
    project = _write(projects / "repo-a" / ".claude" / "settings.local.json", project_allow)
    master = _write(tmp_path / "home" / ".claude" / "settings.local.json", MASTER_ALLOW)
    projects_level = _write(projects / ".claude" / "settings.local.json", [])
    monkeypatch.setattr(perms_mod, "get_projects_roots", lambda: [projects])
    monkeypatch.setattr(perms_mod, "get_master_settings_path", lambda: master)
    return {"project": project, "master": master, "projects_level": projects_level}


def _snapshot(root: Path) -> dict[str, bytes]:
    """Every file under root, by relative path, with its bytes."""
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _allow(path: Path) -> list[str]:
    return json.loads(path.read_text(encoding="utf-8"))["permissions"]["allow"]


def _run(monkeypatch, *args: str):
    """Run the real main() with these arguments; return its exit code (0 when it returns)."""
    monkeypatch.setattr(sys, "argv", ["assemblyzero-permissions.py", *args])
    try:
        perms_mod.main()
    except SystemExit as exc:
        return exc.code
    return 0


# --- #3108: --clean -------------------------------------------------------


def test_a_clean_with_no_flag_previews_and_writes_nothing(tmp_path, monkeypatch, capsys):
    paths = _setup(tmp_path, monkeypatch, [VEND, REUSABLE])
    before = _snapshot(tmp_path)
    folder_before = sorted(p.name for p in paths["project"].parent.iterdir())

    assert _run(monkeypatch, "--clean", "--project", "repo-a") == 0

    assert _snapshot(tmp_path) == before
    assert sorted(p.name for p in paths["project"].parent.iterdir()) == folder_before
    assert "--apply" in capsys.readouterr().out


def test_b_clean_with_apply_removes_the_vend_and_keeps_the_pattern(tmp_path, monkeypatch):
    paths = _setup(tmp_path, monkeypatch, [VEND, REUSABLE])

    assert _run(monkeypatch, "--clean", "--project", "repo-a", "--apply") == 0

    assert _allow(paths["project"]) == [REUSABLE]


# --- #3108: --merge-up ----------------------------------------------------


def test_c_merge_up_with_no_flag_writes_no_file(tmp_path, monkeypatch, capsys):
    _setup(tmp_path, monkeypatch, [VEND, REUSABLE])
    before = _snapshot(tmp_path)

    assert _run(monkeypatch, "--merge-up", "--project", "repo-a") == 0

    assert _snapshot(tmp_path) == before
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "--apply" in out


def test_d_merge_up_with_apply_merges_and_syncs_the_projects_level(tmp_path, monkeypatch):
    paths = _setup(tmp_path, monkeypatch, [VEND, REUSABLE])

    assert _run(monkeypatch, "--merge-up", "--project", "repo-a", "--apply") == 0

    master_allow = _allow(paths["master"])
    assert REUSABLE in master_allow
    assert VEND not in master_allow
    assert paths["projects_level"].read_bytes() == paths["master"].read_bytes()


# --- #3110: unclassified permissions are held, not merged -----------------


def test_e_merge_up_apply_holds_unclassified_permissions_and_lists_them_in_full(
    tmp_path, monkeypatch, capsys
):
    paths = _setup(tmp_path, monkeypatch, [REUSABLE, UNCLEAR_READ, UNCLEAR_BASH, UNCLEAR_LONG])

    assert _run(monkeypatch, "--merge-up", "--project", "repo-a", "--apply") == 0

    master_allow = _allow(paths["master"])
    assert REUSABLE in master_allow
    for held in (UNCLEAR_READ, UNCLEAR_BASH, UNCLEAR_LONG):
        assert held not in master_allow
        assert held not in _allow(paths["projects_level"])
    out = capsys.readouterr().out
    assert "### Not merged, unclassified (promote by hand): 3" in out
    assert f"  [repo-a] {UNCLEAR_READ}\n" in out
    assert f"  [repo-a] {UNCLEAR_BASH}\n" in out
    assert f"  [repo-a] {UNCLEAR_LONG}\n" in out


def test_f_merge_up_dry_run_counts_only_what_it_would_merge(tmp_path, monkeypatch, capsys):
    _setup(tmp_path, monkeypatch, [REUSABLE, UNCLEAR_READ, UNCLEAR_BASH])

    result = perms_mod.merge_up(["repo-a"], dry_run=True)

    assert result.get("merged_allow") == 1
    assert result.get("held_unclear") == 2
    assert "Would merge: +1 allow" in capsys.readouterr().out


def test_f2_merge_up_apply_with_only_unclassified_entries_writes_nothing(
    tmp_path, monkeypatch, capsys
):
    _setup(tmp_path, monkeypatch, [UNCLEAR_READ])
    before = _snapshot(tmp_path)

    assert _run(monkeypatch, "--merge-up", "--project", "repo-a", "--apply") == 0

    assert _snapshot(tmp_path) == before
    out = capsys.readouterr().out
    assert "Nothing to merge" in out
    assert "### Not merged, unclassified (promote by hand): 1" in out


def test_f3_merge_up_with_nothing_unclassified_says_none(tmp_path, monkeypatch, capsys):
    _setup(tmp_path, monkeypatch, [REUSABLE])

    result = perms_mod.merge_up(["repo-a"], dry_run=True)

    assert result.get("held_unclear") == 0
    out = capsys.readouterr().out
    heading = "### Not merged, unclassified (promote by hand): 0\n  (none)\n"
    assert heading in out


# --- #3108: --repair ------------------------------------------------------


def test_g_repair_deletes_a_broken_file_only_with_apply(tmp_path, monkeypatch, capsys):
    paths = _setup(tmp_path, monkeypatch, [REUSABLE])
    paths["projects_level"].write_text("{bad", encoding="utf-8")

    assert _run(monkeypatch, "--repair") == 0
    assert paths["projects_level"].read_text(encoding="utf-8") == "{bad"
    assert "--apply" in capsys.readouterr().out

    assert _run(monkeypatch, "--repair", "--apply") == 0
    assert not paths["projects_level"].exists()


# --- #3108, default 3: --restore ------------------------------------------


def test_h_restore_copies_the_backup_only_with_apply(tmp_path, monkeypatch, capsys):
    paths = _setup(tmp_path, monkeypatch, [VEND, REUSABLE])
    backup = paths["project"].with_suffix(".local.json.bak")
    _write(backup, [REUSABLE, "Bash(git diff:*)"])
    original = paths["project"].read_bytes()
    assert original != backup.read_bytes()

    assert _run(monkeypatch, "--restore", "--project", "repo-a") == 0
    assert paths["project"].read_bytes() == original
    out = capsys.readouterr().out
    assert "Would restore" in out
    assert "--apply" in out

    assert _run(monkeypatch, "--restore", "--project", "repo-a", "--apply") == 0
    assert paths["project"].read_bytes() == backup.read_bytes()


# --- default 4 and default 2: the flag's guards ---------------------------


@pytest.mark.parametrize("mode", ["--audit", "--quick-check"])
def test_i_apply_with_a_read_only_mode_is_refused(tmp_path, monkeypatch, capsys, mode):
    _setup(tmp_path, monkeypatch, [VEND, REUSABLE])
    before = _snapshot(tmp_path)

    assert _run(monkeypatch, mode, "--project", "repo-a", "--apply") == 2

    assert _snapshot(tmp_path) == before
    assert "--apply" in capsys.readouterr().err


def test_j_dry_run_still_previews_and_cannot_be_paired_with_apply(tmp_path, monkeypatch, capsys):
    _setup(tmp_path, monkeypatch, [VEND, REUSABLE])
    before = _snapshot(tmp_path)

    assert _run(monkeypatch, "--clean", "--project", "repo-a", "--dry-run") == 0
    assert _snapshot(tmp_path) == before
    capsys.readouterr()

    code = _run(monkeypatch, "--clean", "--project", "repo-a", "--dry-run", "--apply")
    assert code == 2
    assert _snapshot(tmp_path) == before
    assert "not allowed with argument" in capsys.readouterr().err
