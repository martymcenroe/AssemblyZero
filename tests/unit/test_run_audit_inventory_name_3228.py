"""#3228: audit 0844 reads the file inventory under either name.

Standard 0009 gives child repositories the 5-digit
docs/00003-file-inventory.md that tools/new_repo.py writes; AssemblyZero
itself keeps the 4-digit docs/0003-file-inventory.md. Audit 0844 looked only
for the 4-digit name, so it SKIPped on every scaffolded repository. It now
looks for 00003 first, then 0003, says which one it read, and words the skip
for a repository that has no inventory under either name.

The in-process tests build real files in pytest's tmp_path; the CLI test runs
tools/run_audit.py as a real child process against a real git repository.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from tools import run_audit
from tools.run_audit import check_0844_file_inventory_drift

REPO_ROOT = Path(__file__).resolve().parents[2]
RUN_AUDIT = REPO_ROOT / "tools" / "run_audit.py"

FIVE_DIGIT = "00003-file-inventory.md"
FOUR_DIGIT = "0003-file-inventory.md"


def _inventory(commands: int) -> str:
    return (
        "# Inventory\n"
        "## Summary Statistics\n"
        "| Category | Count | Status |\n"
        "|----------|-------|--------|\n"
        f"| Commands | {commands} | All stable |\n"
    )


def _repo_with_two_commands(root: Path) -> Path:
    (root / "docs").mkdir(parents=True, exist_ok=True)
    cmd_dir = root / ".claude" / "commands"
    cmd_dir.mkdir(parents=True)
    (cmd_dir / "a.md").write_text("cmd a", encoding="utf-8")
    (cmd_dir / "b.md").write_text("cmd b", encoding="utf-8")
    return root


def _messages(result) -> list[str]:
    return [f.message for f in result.findings]


def test_five_digit_inventory_is_audited_not_skipped(tmp_path):
    repo = _repo_with_two_commands(tmp_path)
    (repo / "docs" / FIVE_DIGIT).write_text(_inventory(2), encoding="utf-8")

    result = check_0844_file_inventory_drift(repo)

    assert result.status == "PASS"
    assert "Inventory file: docs/00003-file-inventory.md" in _messages(result)


def test_five_digit_inventory_drift_is_reported(tmp_path):
    repo = _repo_with_two_commands(tmp_path)
    (repo / "docs" / FIVE_DIGIT).write_text(_inventory(5), encoding="utf-8")

    result = check_0844_file_inventory_drift(repo)

    assert result.status == "WARN"
    assert "Drift in Commands: inventory says 5, found 2" in _messages(result)


def test_four_digit_inventory_still_read_and_named(tmp_path):
    repo = _repo_with_two_commands(tmp_path)
    (repo / "docs" / FOUR_DIGIT).write_text(_inventory(2), encoding="utf-8")

    result = check_0844_file_inventory_drift(repo)

    assert result.status == "PASS"
    assert "Inventory file: docs/0003-file-inventory.md" in _messages(result)


def test_five_digit_name_is_looked_for_first(tmp_path):
    repo = _repo_with_two_commands(tmp_path)
    (repo / "docs" / FIVE_DIGIT).write_text(_inventory(2), encoding="utf-8")
    (repo / "docs" / FOUR_DIGIT).write_text(_inventory(9), encoding="utf-8")

    result = check_0844_file_inventory_drift(repo)

    assert result.status == "PASS"
    assert "Inventory file: docs/00003-file-inventory.md" in _messages(result)


def test_skip_says_the_repository_has_no_inventory_under_either_name(tmp_path):
    result = check_0844_file_inventory_drift(tmp_path)

    assert result.status == "SKIP"
    assert _messages(result) == [(
        "This repository has no file inventory: neither "
        "docs/00003-file-inventory.md nor docs/0003-file-inventory.md exists"
    )]


def test_unparseable_five_digit_inventory_names_the_file(tmp_path, capsys, operator_alerts):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / FIVE_DIGIT).write_text("# no table here\n", encoding="utf-8")

    result = check_0844_file_inventory_drift(tmp_path)

    assert result.status == "ERROR"
    assert "Could not parse summary statistics from docs/00003-file-inventory.md" in _messages(result)
    assert "ERROR: [0844]" in capsys.readouterr().err
    assert len(operator_alerts) == 1


def test_names_are_ordered_five_digit_first():
    assert run_audit.INVENTORY_FILE_NAMES == (FIVE_DIGIT, FOUR_DIGIT)


def _child_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "CLAUDECODE"):
        env.pop(name, None)
    home.mkdir(parents=True, exist_ok=True)
    gh_config = home / "gh-config"
    gh_config.mkdir(exist_ok=True)
    env.update({
        "HOME": str(home),
        "USERPROFILE": str(home),
        "GH_CONFIG_DIR": str(gh_config),
        "ASSEMBLYZERO_TELEMETRY": "1",
        "PYTHONUNBUFFERED": "1",
    })
    return env


def test_cli_audits_a_scaffolded_repository_and_exits_zero(tmp_path):
    """A repository with only the 5-digit inventory used to exit 3 (skipped)."""
    repo = _repo_with_two_commands(tmp_path / "scaffolded")
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    (repo / "docs" / FIVE_DIGIT).write_text(_inventory(2), encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, str(RUN_AUDIT), "0844", "--repo", str(repo), "--no-save"],
        cwd=str(tmp_path),
        env=_child_env(tmp_path / "home"),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "SKIP" not in proc.stdout
    assert "PASS" in proc.stdout
