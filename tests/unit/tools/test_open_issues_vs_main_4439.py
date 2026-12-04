"""#4439: a read-only tool compares every open issue with the code at HEAD.

The tool runs as a child process against a real git repository in pytest's
``tmp_path``. A stand-in ``gh`` on ``PATH`` answers ``gh issue list`` from a
fixture and fails, and records the call, on any other command, so a write to
GitHub cannot pass unseen.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TOOL = REPO_ROOT / "tools" / "open_issues_vs_main.py"
SWEEP_LEDGER = REPO_ROOT / "docs" / "audits" / "0908-loud-failure-sweep-ledger.md"

ALIVE = '''\
def handler(event):
    if event["kind"] == "UNVERIFIED":
        return reject(event)
    return accept(event)
'''

REMOVED = '''\
def old_path():
    return "retired"
'''

FENCE = "```"

ISSUES = [
    {
        "number": 11,
        "title": "handler rejects only UNVERIFIED",
        "body": (
            "`src/alive.py:2` still reads:\n\n"
            f"{FENCE}python\n"
            '    if event["kind"] == "UNVERIFIED":\n'
            "        return reject(event)\n"
            f"{FENCE}\n"
        ),
    },
    {
        "number": 12,
        "title": "handler refuses with a reason",
        "body": (
            "In `src/alive.py` the check is:\n\n"
            f"{FENCE}\n"
            'if event["kind"] in ("VERIFIED", "EXPECTED"):\n'
            "    return refuse(event, reason)\n"
            f"{FENCE}\n"
        ),
    },
    {
        "number": 13,
        "title": "old path returns a literal",
        "body": "`src/removed.py:2` does `return \"retired\"`.",
    },
    {
        "number": 14,
        "title": "a plan that names no file",
        "body": "We should write a better tool someday.",
    },
    {
        "number": 15,
        "title": "add a new module",
        "body": "Create `src/proposed_new.py` holding `def proposed_entry_point():`.",
    },
]

STAND_IN_GH = '''\
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
args = sys.argv[1:]
with (HERE / "gh-calls.txt").open("a", encoding="utf-8") as log:
    log.write(" ".join(args) + "\\n")
if args[:2] == ["issue", "list"]:
    sys.stdout.write((HERE / "issues.json").read_text(encoding="utf-8"))
    sys.exit(0)
with (HERE / "gh-refused.txt").open("a", encoding="utf-8") as log:
    log.write(" ".join(args) + "\\n")
sys.stderr.write("stand-in gh refuses: " + " ".join(args) + "\\n")
sys.exit(97)
'''


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "checkout"
    (repo / "src").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "src" / "alive.py").write_text(ALIVE, encoding="utf-8")
    (repo / "src" / "removed.py").write_text(REMOVED, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "first")
    _git(repo, "rm", "-q", "src/removed.py")
    _git(repo, "commit", "-q", "-m", "remove old path")
    return repo


@pytest.fixture
def gh_bin(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n" + STAND_IN_GH, encoding="utf-8")
    gh.chmod(0o755)
    (bin_dir / "issues.json").write_text(json.dumps(ISSUES), encoding="utf-8")
    return bin_dir


def _run(checkout: Path, gh_bin: Path, *extra: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PATH"] = str(gh_bin) + os.pathsep + env.get("PATH", "")
    return subprocess.run(
        [sys.executable, str(TOOL), "--repo", "owner/name", "--checkout", str(checkout), *extra],
        capture_output=True,
        text=True,
        env=env,
        cwd=checkout,
        check=False,
    )


def _groups(stdout: str) -> dict[str, list[int]]:
    """Issue numbers under each group heading of the report."""
    groups: dict[str, list[int]] = {}
    current = None
    for line in stdout.splitlines():
        if line.startswith("## "):
            current = line[3:].split(" (", 1)[0]
            groups[current] = []
        elif current is not None and line.startswith("#"):
            groups[current].append(int(line[1:].split(" ", 1)[0]))
    return groups


class TestGroups:
    """T1 (R1, R2): each fixture issue lands in its group."""

    def test_each_issue_lands_in_its_group(self, checkout, gh_bin):
        result = _run(checkout, gh_bin)

        assert result.returncode == 0, result.stderr
        assert _groups(result.stdout) == {
            "Names a file that is gone": [13],
            "Quotes code that has mostly changed": [12],
            "Quotes code that still stands": [11],
        }

    def test_issues_it_cannot_judge_are_counted_not_grouped(self, checkout, gh_bin):
        result = _run(checkout, gh_bin)

        assert result.returncode == 0, result.stderr
        assert "Not judged: 2 of 5 open issues" in result.stdout

    def test_it_asks_for_open_issues_only(self, checkout, gh_bin):
        _run(checkout, gh_bin)

        calls = (gh_bin / "gh-calls.txt").read_text(encoding="utf-8").splitlines()
        assert len(calls) == 1
        assert calls[0].startswith("issue list --repo owner/name --state open")

    def test_a_full_page_is_refused_not_truncated(self, checkout, gh_bin):
        result = _run(checkout, gh_bin, "--limit", "5")

        assert result.returncode == 1
        assert "--limit" in result.stderr


class TestReadOnly:
    """T2 (R2): the tool makes no write call to GitHub."""

    def test_no_mutating_gh_command_is_run(self, checkout, gh_bin):
        result = _run(checkout, gh_bin)

        assert result.returncode == 0, result.stderr
        assert not (gh_bin / "gh-refused.txt").exists()

    def test_the_stand_in_does_refuse_a_mutating_command(self, gh_bin):
        result = subprocess.run(
            [str(gh_bin / "gh"), "issue", "close", "11"],
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 97
        assert (gh_bin / "gh-refused.txt").read_text(encoding="utf-8") == "issue close 11\n"


class TestProvenance:
    """T3 (R4): the report's first line carries the HEAD commit."""

    def test_first_line_names_head(self, checkout, gh_bin):
        head = _git(checkout, "rev-parse", "HEAD")

        result = _run(checkout, gh_bin)

        assert result.returncode == 0, result.stderr
        assert head in result.stdout.splitlines()[0]


class TestNoRegex:
    """R3: the tool judges issues without a regular expression."""

    def test_tool_imports_no_regex_module(self):
        source = TOOL.read_text(encoding="utf-8")
        imports = [
            line.split()
            for line in source.splitlines()
            if line.startswith(("import ", "from "))
        ]
        modules = {words[1].split(".")[0] for words in imports}
        assert "re" not in modules
        assert "regex" not in modules


class TestSweepClosingStep:
    """T4 (R5): the sweep's closing procedure names the tool."""

    def test_closing_procedure_names_the_tool(self):
        text = SWEEP_LEDGER.read_text(encoding="utf-8")
        header = text.split("\n## Files", 1)[0]
        closing = header.split("**Closing a batch.**", 1)
        assert len(closing) == 2, "the ledger header has no closing procedure"
        assert "tools/open_issues_vs_main.py" in closing[1].split("\n\n", 1)[0]
