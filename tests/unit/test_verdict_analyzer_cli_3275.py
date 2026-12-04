"""The verdict-analyzer CLI's write gates (#3275, #3276, #3277).

- #3275: ``recommend --apply`` reaches the write and the path guard gets its
  base directory, so the template is written, and a template outside the
  current directory is refused before anything is printed or written.
- #3276: ``--apply`` alone writes; ``--dry-run`` and ``--no-dry-run`` are gone,
  and without ``--apply`` the template is left as it was.
- #3277: ``clear`` without ``--apply`` reports the row counts and deletes
  nothing; ``clear --apply`` deletes the rows and keeps the schema.

The CLI runs as a real child process against a real SQLite database and real
files in ``tmp_path``. The child's HOME is ``tmp_path`` and it carries no
alert sender or AWS keys, so no alert can leave the test.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools.verdict_analyzer.database import VerdictDatabase
from tools.verdict_analyzer.parser import PARSER_VERSION, BlockingIssue, VerdictRecord

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI = REPO_ROOT / "tools" / "verdict-analyzer.py"

TEMPLATE = "# Template\n\n## Overview\n\nWhat this does.\n"
RECOMMENDATION = "Add Security Considerations section to address common security issues"


def _child_env(home: Path) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AWS_") and key != "AZ_OPERATOR_EMAIL_FROM"
    }
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    return env


def _run(args: list[str], cwd: Path, home: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=cwd,
        env=_child_env(home),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _seed_db(db_path: Path) -> None:
    """One verdict with three security blocking issues: enough for one recommendation."""
    with VerdictDatabase(db_path) as db:
        db.upsert_verdict(
            VerdictRecord(
                filepath="docs/lineage/active/1-lld/verdict.md",
                verdict_type="lld",
                decision="BLOCK",
                content_hash="hash-1",
                parser_version=PARSER_VERSION,
                blocking_issues=[
                    BlockingIssue(tier=1, category="security", description=f"issue {n}")
                    for n in range(3)
                ],
            ),
        )


def _counts(db_path: Path) -> tuple[int, int]:
    with VerdictDatabase(db_path) as db:
        stats = db.get_stats()
    return stats["total_verdicts"], stats["total_issues"]


@pytest.fixture
def workspace(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    db_path = work / "verdicts.db"
    _seed_db(db_path)
    template = work / "template.md"
    template.write_text(TEMPLATE, encoding="utf-8")
    return work, db_path, template


class TestRecommendApply3275And3276:
    def test_apply_alone_writes_the_template(self, workspace, tmp_path):
        work, db_path, template = workspace
        result = _run(
            ["--db", str(db_path), "recommend", str(template), "--apply"], work, tmp_path,
        )
        assert result.returncode == 0, result.stderr
        assert f"Applied changes to: {template}" in result.stdout
        assert template.read_text(encoding="utf-8") == f"{TEMPLATE}\n\n{RECOMMENDATION}"
        backup = template.with_suffix(".md.bak")
        assert backup.read_text(encoding="utf-8") == TEMPLATE

    def test_without_apply_previews_and_leaves_the_template(self, workspace, tmp_path):
        work, db_path, template = workspace
        result = _run(["--db", str(db_path), "recommend", str(template)], work, tmp_path)
        assert result.returncode == 0, result.stderr
        assert RECOMMENDATION in result.stdout
        assert "pass --apply to write" in result.stdout
        assert template.read_text(encoding="utf-8") == TEMPLATE
        assert not template.with_suffix(".md.bak").exists()

    @pytest.mark.parametrize("flag", ["--dry-run", "--no-dry-run"])
    def test_dry_run_flags_are_refused(self, workspace, tmp_path, flag):
        work, db_path, template = workspace
        result = _run(
            ["--db", str(db_path), "recommend", str(template), "--apply", flag], work, tmp_path,
        )
        assert result.returncode == 2
        assert f"unrecognized arguments: {flag}" in result.stderr
        assert template.read_text(encoding="utf-8") == TEMPLATE

    def test_apply_refuses_a_template_outside_the_current_directory(
        self, workspace, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        work, db_path, _ = workspace
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        outside = elsewhere / "template.md"
        outside.write_text(TEMPLATE, encoding="utf-8")

        spec = importlib.util.spec_from_file_location("tool_3275_verdict_analyzer", CLI)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        monkeypatch.chdir(work)

        rc = module.main(["--db", str(db_path), "recommend", str(outside), "--apply"])

        assert rc == 1
        captured = capsys.readouterr()
        assert "Path traversal detected" in captured.err
        assert "recommendation" not in captured.out
        assert outside.read_text(encoding="utf-8") == TEMPLATE
        assert not outside.with_suffix(".md.bak").exists()
        assert len(operator_alerts) == 1
        assert "Path traversal detected" in operator_alerts[0]["cause"]


class TestClearGate3277:
    def test_without_apply_reports_counts_and_deletes_nothing(self, workspace, tmp_path):
        work, db_path, _ = workspace
        result = _run(["--db", str(db_path), "clear"], work, tmp_path)
        assert result.returncode == 0, result.stderr
        assert "Verdicts: 1" in result.stdout
        assert "Blocking issues: 3" in result.stdout
        assert "pass --apply to delete" in result.stdout
        assert "Database cleared." not in result.stdout
        assert _counts(db_path) == (1, 3)

    def test_apply_deletes_every_row_and_keeps_the_schema(self, workspace, tmp_path):
        work, db_path, _ = workspace
        result = _run(["--db", str(db_path), "clear", "--apply"], work, tmp_path)
        assert result.returncode == 0, result.stderr
        assert "Verdicts: 1" in result.stdout
        assert "Database cleared." in result.stdout
        assert _counts(db_path) == (0, 0)
        _seed_db(db_path)
        assert _counts(db_path) == (1, 3)

    def test_missing_database_is_not_created(self, tmp_path):
        db_path = tmp_path / "absent" / "verdicts.db"
        result = _run(["--db", str(db_path), "clear"], tmp_path, tmp_path)
        assert result.returncode == 0, result.stderr
        assert "nothing to clear" in result.stdout
        assert not db_path.exists()
        assert not db_path.parent.exists()
