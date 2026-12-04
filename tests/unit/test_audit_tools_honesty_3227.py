"""Regression tests for tools/run_audit.py and tools/view_audit.py.

- #3227 audit 0836 reads only the repository's own .gitignore.
- #3229 the terminal summary counts every status; a skip is never a pass.
- #3230 telemetry names the audited repository; --repo must be a git work tree.
- #3280 view_audit --live retries a partly written line and numbers lines
  from the start of the file.

Real files, real git and real child processes in tmp_path. The child runs
get a home directory of their own, so their telemetry lands in tmp_path and
the gh they call finds no login and never reaches GitHub.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from tools import run_audit, view_audit

REPO_ROOT = Path(__file__).resolve().parents[2]
RUN_AUDIT = REPO_ROOT / "tools" / "run_audit.py"

COMPLETE_README = (
    "# Demo\n\n## Overview\n\n## Status\n\n## Quick Start\n\n"
    "## Project Structure\n\n## Documentation\n\n## Development\n\n## License\n"
)
# One required section (License) missing: audit 0837 WARNs.
README_MISSING_LICENSE = COMPLETE_README.replace("## License\n", "")


def _git_init(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    return path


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


def _run_cli(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(RUN_AUDIT), *args],
        cwd=str(tmp_path),
        env=_child_env(tmp_path / "home"),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


# ---------------------------------------------------------------------------
# #3227 audit 0836 reads only the repository's own .gitignore
# ---------------------------------------------------------------------------


class TestGitignoreOutsideRepoNeverCounts3227:
    def test_parent_holding_env_does_not_cover_the_repo(self, tmp_path):
        projects = tmp_path / "projects"
        projects.mkdir()
        (projects / ".gitignore").write_text(".env\n", encoding="utf-8")
        repo = _git_init(projects / "repo")
        (repo / ".gitignore").write_text(
            "*.pem\n*.key\ncredentials.json\nsecrets.json\n", encoding="utf-8",
        )

        result = run_audit.check_0836_gitignore_consistency(repo)

        assert result.status == "FAIL"
        assert [f.message for f in result.findings] == ["Missing security pattern: .env"]
        assert "does not travel with a clone" in result.findings[0].details

    def test_repo_own_gitignore_alone_passes(self, tmp_path):
        repo = _git_init(tmp_path / "repo")
        (repo / ".gitignore").write_text(
            "\n".join(run_audit.SECURITY_PATTERNS) + "\n", encoding="utf-8",
        )

        result = run_audit.check_0836_gitignore_consistency(repo)

        assert result.status == "PASS"


# ---------------------------------------------------------------------------
# #3229 every status counted; a skip is never a pass
# ---------------------------------------------------------------------------


class TestSummaryCountsEveryStatus3229:
    def test_skip_and_warn_are_counted_and_exit_three(self, tmp_path):
        # No .claude/commands: 0832 SKIPs. README lacks License: 0837 WARNs.
        repo = _git_init(tmp_path / "repo")
        (repo / "README.md").write_text(README_MISSING_LICENSE, encoding="utf-8")

        proc = _run_cli(tmp_path, "0832", "0837", "--repo", str(repo), "--no-save")

        assert proc.returncode == 3, proc.stdout + proc.stderr
        assert "All audits passed" not in proc.stdout
        assert "2 audit(s): 0 passed, 0 failed, 1 warned, 1 skipped, 0 errored." in proc.stdout
        assert "NOT VERIFIED: 1 audit(s) skipped (0832)" in proc.stdout
        assert "WARNING: NOT VERIFIED" in proc.stderr
        assert (
            "| 0832 Cost Optimization | SKIP | Not run: No .claude/commands/ directory found |"
            in proc.stdout
        )

    def test_warn_alone_exits_zero_without_claiming_all_passed(self, tmp_path):
        repo = _git_init(tmp_path / "repo")
        (repo / "README.md").write_text(README_MISSING_LICENSE, encoding="utf-8")

        proc = _run_cli(tmp_path, "0837", "--repo", str(repo), "--no-save")

        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "All audits passed" not in proc.stdout
        assert "1 audit(s): 0 passed, 0 failed, 1 warned, 0 skipped, 0 errored." in proc.stdout
        assert "No audit failed; 1 audit(s) warned (0837)." in proc.stdout

    def test_every_audit_passing_still_says_all_passed(self, tmp_path):
        repo = _git_init(tmp_path / "repo")
        (repo / "README.md").write_text(COMPLETE_README, encoding="utf-8")

        proc = _run_cli(tmp_path, "0837", "--repo", str(repo), "--no-save")

        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "1 audit(s): 1 passed, 0 failed, 0 warned, 0 skipped, 0 errored." in proc.stdout
        assert "All audits passed." in proc.stdout


# ---------------------------------------------------------------------------
# #3230 telemetry names the audited repository; --repo must be a git work tree
# ---------------------------------------------------------------------------


class TestTelemetryNamesAuditedRepo3230:
    def test_events_carry_the_repo_named_by_repo_flag(self, tmp_path):
        repo = _git_init(tmp_path / "audited-target")
        commands = repo / ".claude" / "commands"
        commands.mkdir(parents=True)
        (commands / "small.md").write_text("# small command\n", encoding="utf-8")

        proc = _run_cli(tmp_path, "0832", "--repo", str(repo), "--no-save")

        assert proc.returncode == 0, proc.stdout + proc.stderr
        buffer_dir = tmp_path / "home" / ".assemblyzero" / "telemetry-buffer"
        events = [
            json.loads(line)
            for path in sorted(buffer_dir.glob("*.jsonl"))
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert [e["event_type"] for e in events] == ["tool.start", "tool.complete"]
        assert {e["repo"] for e in events} == {"audited-target"}
        assert {e["metadata"]["tool_name"] for e in events} == {"run_audit"}
        assert "duration_ms" in events[1]["metadata"]

    def test_directory_that_is_not_a_git_repo_is_refused(
        self, tmp_path, monkeypatch, capsys, operator_alerts,
    ):
        plain = tmp_path / "plain-dir"
        plain.mkdir()
        (plain / "README.md").write_text(COMPLETE_README, encoding="utf-8")
        # git must not find a repository above tmp_path.
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
        monkeypatch.setattr(
            sys, "argv", ["run_audit.py", "0837", "--repo", str(plain), "--no-save"],
        )

        rc = run_audit.main()

        assert rc == 1
        err = capsys.readouterr().err
        assert f"Repository path is not a git work tree: {plain}" in err
        assert len(operator_alerts) == 1
        assert operator_alerts[0]["repo"] == str(plain)


# ---------------------------------------------------------------------------
# #3280 view_audit --live: partial lines retried, lines numbered from the top
# ---------------------------------------------------------------------------


def _entry_line(issue_id: int, critique: str = "") -> str:
    return json.dumps(
        {"issue_id": issue_id, "verdict": "APPROVED", "node": "review", "critique": critique},
        ensure_ascii=False,
    ) + "\n"


class TestLiveViewerRetriesPartialLine3280:
    def test_partial_line_is_retried_from_its_start(self, tmp_path, capsys):
        log = tmp_path / "audit.jsonl"
        first = _entry_line(5, critique="naïve café")  # non-ASCII: offsets are bytes
        second = _entry_line(8)
        cut = len(second) // 2
        log.write_bytes((first + second[:cut]).encode("utf-8"))

        position = view_audit._read_new_lines(log, 0, False)

        assert position == len(first.encode("utf-8"))
        out = capsys.readouterr().out
        assert "#5" in out
        assert "#8" not in out

        with open(log, "ab") as f:
            f.write(second[cut:].encode("utf-8"))
        position = view_audit._read_new_lines(log, position, False)

        assert position == log.stat().st_size
        assert "#8" in capsys.readouterr().out

    def test_polling_viewer_survives_a_partial_write(self, tmp_path, monkeypatch, capsys):
        log = tmp_path / "audit.jsonl"
        log.write_text("", encoding="utf-8")
        monkeypatch.setitem(sys.modules, "watchdog", None)
        monkeypatch.setitem(sys.modules, "watchdog.events", None)
        monkeypatch.setitem(sys.modules, "watchdog.observers", None)
        line = _entry_line(42)
        stages = iter([line[:10], line[10:]])

        def writer_appends(_seconds: float) -> None:
            chunk = next(stages, None)
            if chunk is None:
                raise KeyboardInterrupt
            with open(log, "a", encoding="utf-8") as f:
                f.write(chunk)

        with patch.object(view_audit.time, "sleep", side_effect=writer_appends):
            view_audit.watch_live(log, False)

        captured = capsys.readouterr()
        assert "#42" in captured.out
        assert "Stopped watching." in captured.out
        assert "ERROR" not in captured.err

    def test_corrupt_line_names_its_line_counted_from_file_start(self, tmp_path, capsys):
        log = tmp_path / "audit.jsonl"
        good = _entry_line(1) + _entry_line(2)
        log.write_text(good + "{corrupt json\n", encoding="utf-8")

        with pytest.raises(ValueError, match="at line 3:"):
            view_audit._read_new_lines(log, len(good.encode("utf-8")), False)
        assert "at line 3:" in capsys.readouterr().err
