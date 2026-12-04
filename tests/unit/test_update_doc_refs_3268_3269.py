"""update-doc-refs.py resolves each reference once, and the scan is the apply.

#3268: --apply fed each replacement into the next, so every run added another
destination prefix and counted it as a fix.

#3269: the scan and --apply used different regexes, so the scan reported a
bare KEY.md that --apply never fixed, missed text --apply rewrote, and chose
which files --apply opened.

Every fixture is a markdown file in pytest's tmp_path; the CLI runs as a
child process.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOL = REPO_ROOT / "tools" / "update-doc-refs.py"


def _load():
    spec = importlib.util.spec_from_file_location("update_doc_refs_3268", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(project: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [sys.executable, str(TOOL), "--project", str(project), *extra],
        capture_output=True,
        text=True,
        cwd=project,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result


# The fixture of #3268 and #3269, verbatim in substance.
ISSUE_FIXTURE = (
    "A backtick reference to the audit index: `docs/0800-common-audits.md`\n"
    "\n"
    "An already-migrated meta-audit reference: `AssemblyZero:audits/0899-meta-audit`\n"
    "\n"
    "A runbook index: `docs/0900-runbook-index.md`\n"
    "\n"
    "A bare dot-md reference the scan matches: 0810-audit-privacy.md\n"
)

ISSUE_FIXTURE_MIGRATED = (
    "A backtick reference to the audit index: `AssemblyZero:audits/0800-audit-index`\n"
    "\n"
    "An already-migrated meta-audit reference: `AssemblyZero:audits/0899-meta-audit`\n"
    "\n"
    "A runbook index: `AssemblyZero:runbooks/0900-runbook-index`\n"
    "\n"
    "A bare dot-md reference the scan matches: AssemblyZero:audits/0802-privacy-audit\n"
)


class TestApplyIsIdempotent:
    """#3268."""

    def test_two_apply_runs_on_the_issue_fixture(self, tmp_path: Path) -> None:
        doc = tmp_path / "doc.md"
        doc.write_text(ISSUE_FIXTURE, encoding="utf-8")

        first = _run(tmp_path, "--apply")
        assert doc.read_text(encoding="utf-8") == ISSUE_FIXTURE_MIGRATED
        assert "Found 3 references in 1 files" in first.stdout
        assert "Modified 1 files with 3 replacements." in first.stdout

        second = _run(tmp_path, "--apply")
        assert doc.read_text(encoding="utf-8") == ISSUE_FIXTURE_MIGRATED
        assert "No old references found!" in second.stdout
        assert "Modified" not in second.stdout

    def test_every_destination_is_left_alone_in_every_form(self) -> None:
        # Covers the three keys that reappear inside their own values and the
        # 0800-common-audits value that contains the 0800-audit-index key.
        mod = _load()
        for new_path in set(mod.REFERENCE_MAP.values()):
            text = (
                f"`{new_path}` and [link]({new_path}) and {new_path}.md "
                f"and `docs/x/{new_path}.md`\n"
            )
            assert mod.rewrite_references(text) == (text, []), new_path

    def test_one_reference_is_one_replacement(self) -> None:
        mod = _load()
        new, found = mod.rewrite_references("`docs/0800-common-audits.md`\n")
        assert new == "`AssemblyZero:audits/0800-audit-index`\n"
        assert found == [
            ("0800-common-audits", "AssemblyZero:audits/0800-audit-index", 1)
        ]


# One reference per numbered line below, in every form the matcher rewrites,
# plus lines it must leave alone.
RICH_FIXTURE = (
    "[Coding](docs/0002-coding-standards.md)\n"  # 1 link
    "Run `../docs/0005-testing-strategy-and-protocols.md --all` first\n"  # 2 code span
    "See docs/0009-session-closeout-protocol for the rules.\n"  # 3 docs/ path
    "(see docs/0010-standard-labels.md)\n"  # 4 parenthetical
    "Bare: 0809-audit-security.md\n"  # 5 bare .md
    "Code with prefix: `../0002-coding-standards`\n"  # 6 code span, key mid-span
    "Left alone: 0002-coding-standards in prose\n"  # bare key, not a doc reference
    "Left alone: docs/10800-common-audits.md\n"  # 10xxx is project-specific
    "Left alone: docs/0815-audit-claude-capabilities-v2.md\n"  # a longer file name
    "Left alone: `AssemblyZero:audits/0899-meta-audit`\n"  # already migrated
)


class TestScanIsTheApply:
    """#3269."""

    def test_scan_reports_exactly_what_apply_rewrites(self, tmp_path: Path) -> None:
        mod = _load()
        doc = tmp_path / "doc.md"
        doc.write_text(RICH_FIXTURE, encoding="utf-8")

        scanned = mod.find_references(RICH_FIXTURE)
        assert [line for _, _, line in scanned] == [1, 2, 3, 4, 5, 6]

        applied = mod.apply_fixes(doc, tmp_path)
        assert applied == len(scanned)

        after = doc.read_text(encoding="utf-8").splitlines()
        before = RICH_FIXTURE.splitlines()
        changed = [n for n, (a, b) in enumerate(zip(before, after), 1) if a != b]
        assert changed == [line for _, _, line in scanned]
        assert after[:6] == [
            "[Coding](AssemblyZero:standards/0002-coding-standards)",
            "Run `../AssemblyZero:standards/0007-testing-strategy --all` first",
            "See AssemblyZero:standards/0005-session-closeout-protocol for the rules.",
            "(see AssemblyZero:standards/0006-standard-labels)",
            "Bare: AssemblyZero:audits/0801-security-audit",
            "Code with prefix: `../AssemblyZero:standards/0002-coding-standards`",
        ]
        assert mod.find_references(doc.read_text(encoding="utf-8")) == []

    def test_cli_found_count_equals_replacement_count(self, tmp_path: Path) -> None:
        (tmp_path / "doc.md").write_text(RICH_FIXTURE, encoding="utf-8")
        result = _run(tmp_path, "--apply")
        assert "Found 6 references in 1 files" in result.stdout
        assert "Modified 1 files with 6 replacements." in result.stdout

    def test_bare_dot_md_reference_is_fixed_not_just_reported(self, tmp_path: Path) -> None:
        doc = tmp_path / "doc.md"
        doc.write_text("Privacy: 0810-audit-privacy.md\n", encoding="utf-8")
        scan = _run(tmp_path)
        assert "Found 1 references in 1 files" in scan.stdout
        _run(tmp_path, "--apply")
        assert doc.read_text(encoding="utf-8") == "Privacy: AssemblyZero:audits/0802-privacy-audit\n"

    def test_a_file_only_apply_could_see_is_now_scanned_and_fixed(self, tmp_path: Path) -> None:
        # The old scan wanted the key at the start of a code span, so this file
        # was never in the scan's results and --apply never opened it.
        doc = tmp_path / "doc.md"
        doc.write_text("Path: `../0002-coding-standards`\n", encoding="utf-8")
        result = _run(tmp_path, "--apply")
        assert "Found 1 references in 1 files" in result.stdout
        assert doc.read_text(encoding="utf-8") == (
            "Path: `../AssemblyZero:standards/0002-coding-standards`\n"
        )

    def test_scan_only_leaves_the_file_untouched(self, tmp_path: Path) -> None:
        doc = tmp_path / "doc.md"
        doc.write_text(ISSUE_FIXTURE, encoding="utf-8")
        result = _run(tmp_path)
        assert "Found 3 references in 1 files" in result.stdout
        assert "[SCAN ONLY] No files were modified." in result.stdout
        assert doc.read_text(encoding="utf-8") == ISSUE_FIXTURE
