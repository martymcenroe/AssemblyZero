"""Tests for tools/lint_per_repo_claude_md.py (#1290)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from lint_per_repo_claude_md import (
    _strip_identifiers_block,
    detect_drift,
    format_json,
    format_text,
    load_allowlist,
    load_unleashed_assemblyzero,
    scan_fleet,
)

# ────────────────────────────────────────────────────────────────────
# Fixture helpers
# ────────────────────────────────────────────────────────────────────


def make_repo(tmp_path: Path, name: str, claude_md: str | None,
              unleashed: dict | None = None,
              git_kind: str = "dir") -> Path:
    """Create a fake repo dir with optional CLAUDE.md and .unleashed.json.

    git_kind controls the .git presence:
    - "dir": .git/ directory (normal repo). Default — matches real repos.
    - "file": .git file containing 'gitdir: ...' (worktree of a parent repo).
    - "none": no .git anywhere (not a git repo at all).
    """
    repo = tmp_path / name
    repo.mkdir()
    if git_kind == "dir":
        (repo / ".git").mkdir()
    elif git_kind == "file":
        (repo / ".git").write_text(
            f"gitdir: /some/parent/.git/worktrees/{name}\n",
            encoding="utf-8",
        )
    elif git_kind == "none":
        pass
    else:
        raise ValueError(f"Unknown git_kind: {git_kind}")
    if claude_md is not None:
        (repo / "CLAUDE.md").write_text(claude_md, encoding="utf-8")
    if unleashed is not None:
        (repo / ".unleashed.json").write_text(json.dumps(unleashed), encoding="utf-8")
    return repo


def lean_template(name: str = "test-repo") -> str:
    """Return a 25-line lean CLAUDE.md per ADR 0219 (passes all detectors)."""
    return f"""# CLAUDE.md - {name} Project

You are a team member on the {name} project, not a tool.

## Project Identifiers

- **Repository:** `martymcenroe/{name}`
- **Project Root (Windows):** `C:\\Users\\someone\\Projects\\{name}`
- **Project Root (Unix):** `/c/Users/someone/Projects/{name}`
- **Worktree Pattern:** `{name}-{{IssueID}}`

## Project-Specific Context

_TODO: Add tech stack, architecture, file map, project-type-specific notes,
and any workflow overrides specific to this project. The universal CLAUDE.md
(auto-loaded) covers all fleet-wide rules; this file only adds what is true
for THIS repo specifically._

## Notes

- Some specific note here
- Another note
- Filler to clear the stub threshold
- More filler
- Even more filler so we exceed 20 lines
"""


# ────────────────────────────────────────────────────────────────────
# Marker tests
# ────────────────────────────────────────────────────────────────────


def test_lean_template_passes(tmp_path: Path) -> None:
    """Lean reference template per ADR 0219 must trip zero detectors."""
    # Note: the lean template's C:\Users\<user>\ path sits in the Project
    # Identifiers block, which marker 9 skips (#3609 generalised the pattern).
    repo = make_repo(tmp_path, "lean-repo", lean_template("lean-repo"))
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert result.status == "PASS", f"Expected PASS, got {result.status}, findings: {[(f.marker, f.description) for f in result.findings]}"
    assert result.findings == []


def test_marker_1_false_az_rules_list(tmp_path: Path) -> None:
    content = lean_template() + """

## False claim

The AssemblyZero/CLAUDE.md file contains bash-command rules and visible self-check
patterns plus worktree isolation and decision-making protocol.
"""
    repo = make_repo(tmp_path, "drifted", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert result.status == "DRIFT"
    assert any(f.marker == 1 for f in result.findings)


def test_marker_2_orchestrator_gate(tmp_path: Path) -> None:
    content = lean_template() + """

## PRE-MERGE GATE

Wait for orchestrator review before merging.
"""
    repo = make_repo(tmp_path, "drifted", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert any(f.marker == 2 for f in result.findings)


def test_marker_3_wrong_report_format(tmp_path: Path) -> None:
    content = lean_template() + "\n\nReport filenames are `1{IssueID}-foo.md`.\n"
    repo = make_repo(tmp_path, "drifted", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert any(f.marker == 3 for f in result.findings)


def test_marker_4_session_logs_as_source(tmp_path: Path) -> None:
    content = lean_template() + (
        "\n\nFor cross-session continuity, read docs/session-logs/ first.\n"
    )
    repo = make_repo(tmp_path, "drifted", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert any(f.marker == 4 for f in result.findings)


def test_marker_5_first_read_az(tmp_path: Path) -> None:
    content = lean_template() + "\n\n## FIRST: Read AssemblyZero Core Rules\n"
    repo = make_repo(tmp_path, "drifted", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert any(f.marker == 5 for f in result.findings)


def test_marker_6_az_refs_when_opted_out(tmp_path: Path) -> None:
    content = lean_template() + "\n\nThis repo references AssemblyZero workflows.\n"
    repo = make_repo(
        tmp_path, "opted-out", content,
        unleashed={"assemblyZero": False},
    )
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert any(f.marker == 6 for f in result.findings)


def test_marker_6_skipped_when_no_unleashed_json(tmp_path: Path) -> None:
    """No .unleashed.json = no signal; marker 6 should NOT fire even with AZ refs."""
    content = lean_template() + "\n\nThis repo references AssemblyZero workflows.\n"
    repo = make_repo(tmp_path, "no-config", content)  # no .unleashed.json
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert not any(f.marker == 6 for f in result.findings)


def test_marker_6_skipped_when_opted_in(tmp_path: Path) -> None:
    """assemblyZero=true => AZ refs are legitimate, marker 6 must not fire."""
    content = lean_template() + "\n\nUses AssemblyZero workflows for X.\n"
    repo = make_repo(
        tmp_path, "opted-in", content,
        unleashed={"assemblyZero": True},
    )
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert not any(f.marker == 6 for f in result.findings)


def test_marker_7_universal_dupe_no_override(tmp_path: Path) -> None:
    """Phrases like 'merge sequence' without nearby 'override' qualifier fire."""
    content = lean_template() + (
        "\n\n## Process\n\nFollow the standard merge sequence on every PR.\n"
    )
    repo = make_repo(tmp_path, "drifted", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert any(f.marker == 7 for f in result.findings)


def test_marker_7_skipped_in_explanatory_todo(tmp_path: Path) -> None:
    """#1307: 'merge sequence' near 'auto-loaded' is descriptive, not drift. (Tests are careful to avoid the word 'override' in appended content — the existing override-proximity hedge would mask this test otherwise.)"""
    content = lean_template() + (
        "\n\n## Project Notes\n\n"
        "_TODO: Document repo specifics. The universal CLAUDE.md (auto-loaded) "
        "covers fleet-wide rules like the merge sequence and banned commands._\n"
    )
    repo = make_repo(tmp_path, "explanatory-todo", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert not any(f.marker == 7 for f in result.findings), \
        f"M7 should be skipped due to 'auto-loaded' proximity; findings: {[(f.marker, f.description) for f in result.findings]}"


def test_marker_7_skipped_near_adr_0219(tmp_path: Path) -> None:
    """#1307: 'enforce_admins true' near 'ADR 0219' is descriptive."""
    content = lean_template() + (
        "\n\n## Notes\n\n"
        "Per ADR 0219, fleet rules like enforce_admins=true on branch protection "
        "live in the universal layer, not here.\n"
    )
    repo = make_repo(tmp_path, "adr-0219-mention", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert not any(f.marker == 7 for f in result.findings)


def test_marker_7_skipped_near_universal_claude_md(tmp_path: Path) -> None:
    """#1307: 'banned commands' near 'universal CLAUDE.md' is descriptive."""
    content = lean_template() + (
        "\n\n## Workflow\n\n"
        "The universal CLAUDE.md is authoritative on banned commands.\n"
    )
    repo = make_repo(tmp_path, "universal-mention", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert not any(f.marker == 7 for f in result.findings)


def test_marker_7_still_fires_when_explanation_keywords_absent(tmp_path: Path) -> None:
    """#1307 regression guard: M7 must STILL fire when 'merge sequence' appears without any explanatory keywords nearby."""
    content = lean_template() + (
        "\n\n## How To Merge\n\n"
        "Step 1: poll mergeable_state. Step 2: gh pr merge --squash. Step 3: clean up.\n"
        "This is the standard merge sequence we use on every PR in this repo.\n"
    )
    repo = make_repo(tmp_path, "no-hedge", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert any(f.marker == 7 for f in result.findings), \
        "M7 must still fire when 'merge sequence' appears without override/auto-loaded/ADR 0219/universal CLAUDE.md nearby"


def test_marker_7_skipped_when_override_nearby(tmp_path: Path) -> None:
    """Aletheia-style: 'merge sequence override' must not trip marker 7."""
    content = lean_template() + (
        "\n\n## Override\n\n"
        "This repo overrides the universal merge sequence — use tools/merge_pr.py instead.\n"
    )
    repo = make_repo(tmp_path, "aletheia-like", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert not any(f.marker == 7 for f in result.findings)


def test_marker_8_stub_under_threshold(tmp_path: Path) -> None:
    content = "# CLAUDE.md\n\nStub.\n"  # 3 lines
    repo = make_repo(tmp_path, "stub", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert result.status == "STUB"
    assert any(f.marker == 8 for f in result.findings)


def test_marker_9_hardcoded_user_path(tmp_path: Path) -> None:
    content = lean_template() + "\n\nSee C:\\Users\\dev\\Projects\\X\\foo.md\n"
    repo = make_repo(tmp_path, "drifted", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert any(f.marker == 9 for f in result.findings)


def test_marker_9_skipped_when_only_in_identifiers(tmp_path: Path) -> None:
    """Scaffolder-emitted path in Identifiers block must NOT trip marker 9 (#1300)."""
    content = """# CLAUDE.md - test Project

You are a team member on the test project, not a tool.

## Project Identifiers

- **Repository:** `martymcenroe/test`
- **Project Root (Windows):** `C:\\Users\\dev\\Projects\\test`
- **Project Root (Unix):** `/c/Users/dev/Projects/test`
- **Worktree Pattern:** `test-{IssueID}`

## Project-Specific Context

Filler so we clear stub threshold.
More filler.
Even more.
Filler line.
Another line.
And another.
And more.
Last filler.
"""
    repo = make_repo(tmp_path, "ident-only", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert not any(f.marker == 9 for f in result.findings), (
        f"Marker 9 fired on Identifiers-only path: {[(f.marker, f.description) for f in result.findings]}"
    )


def test_marker_9_fires_outside_identifiers_even_when_also_inside(tmp_path: Path) -> None:
    """Identifiers + body occurrence => marker 9 fires (on the body one)."""
    content = """# CLAUDE.md - test Project

You are a team member on the test project, not a tool.

## Project Identifiers

- **Repository:** `martymcenroe/test`
- **Project Root (Windows):** `C:\\Users\\dev\\Projects\\test`
- **Project Root (Unix):** `/c/Users/dev/Projects/test`
- **Worktree Pattern:** `test-{IssueID}`

## Notes

For more info see `C:\\Users\\dev\\Projects\\SomeOther\\bar.md` in the body.
Filler to clear stub threshold.
More filler.
And more.
"""
    repo = make_repo(tmp_path, "both", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert any(f.marker == 9 for f in result.findings)


def test_marker_9_fires_when_no_identifiers_heading(tmp_path: Path) -> None:
    """No `## Project Identifiers` heading => no exception, marker 9 fires on any match."""
    content = """# CLAUDE.md - test Project

Body content with no Identifiers heading.

See `C:\\Users\\dev\\Projects\\X\\foo.md` for details.
Filler to clear stub threshold.
More filler.
And more.
And more lines.
Even more.
"""
    repo = make_repo(tmp_path, "no-ident", content)
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert any(f.marker == 9 for f in result.findings)


def test_strip_identifiers_block_removes_section(tmp_path: Path) -> None:
    text = """# Title

Body before.

## Project Identifiers

- a
- b
- c

## Next Section

Body after.
"""
    out = _strip_identifiers_block(text)
    assert "## Project Identifiers" not in out
    assert "- a" not in out
    assert "Body before" in out
    assert "Body after" in out
    assert "## Next Section" in out


def test_strip_identifiers_block_no_heading_returns_unchanged(tmp_path: Path) -> None:
    text = "# Title\n\nBody with no Identifiers heading.\n"
    assert _strip_identifiers_block(text) == text


def test_strip_identifiers_block_at_eof(tmp_path: Path) -> None:
    """Identifiers block at EOF (no following h2) is stripped to EOF."""
    text = """# Title

Body before.

## Project Identifiers

- a
- b
"""
    out = _strip_identifiers_block(text)
    assert "## Project Identifiers" not in out
    assert "- a" not in out
    assert "Body before" in out


def test_missing_claude_md(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "empty", None)  # no CLAUDE.md
    result = detect_drift(repo / "CLAUDE.md", repo)
    assert result.status == "MISSING"
    assert result.findings == []


# ────────────────────────────────────────────────────────────────────
# Helper / config tests
# ────────────────────────────────────────────────────────────────────


def test_load_unleashed_missing(tmp_path: Path) -> None:
    repo = tmp_path / "norepo"
    repo.mkdir()
    assert load_unleashed_assemblyzero(repo) is None


def test_load_unleashed_present(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "r", lean_template(), unleashed={"assemblyZero": True})
    assert load_unleashed_assemblyzero(repo) is True


def test_load_unleashed_missing_key(tmp_path: Path) -> None:
    repo = make_repo(tmp_path, "r", lean_template(), unleashed={"other": "thing"})
    assert load_unleashed_assemblyzero(repo) is None


def test_load_allowlist_strips_comments_and_blanks(tmp_path: Path) -> None:
    allow = tmp_path / "allow.txt"
    allow.write_text("# comment\nrepo-a\n\nrepo-b\n# another comment\n", encoding="utf-8")
    assert load_allowlist(allow) == {"repo-a", "repo-b"}


def test_load_allowlist_none_returns_empty() -> None:
    assert load_allowlist(None) == set()


def test_load_allowlist_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_allowlist(tmp_path / "nonexistent.txt")


# ────────────────────────────────────────────────────────────────────
# scan_fleet integration
# ────────────────────────────────────────────────────────────────────


def test_scan_fleet_mixed(tmp_path: Path) -> None:
    """Mixed fleet: one pass, one stub, one missing, one allowlisted."""
    make_repo(tmp_path, "good", lean_template("good"))
    make_repo(tmp_path, "stubby", "# Tiny\n")
    make_repo(tmp_path, "noclaude", None)
    make_repo(tmp_path, "skipme", "# Whatever\n" * 50)
    (tmp_path / ".hidden").mkdir()  # hidden dir; should be ignored

    results = scan_fleet(tmp_path, {"skipme"})
    status_by_name = {r.repo_name: r.status for r in results}
    assert status_by_name["good"] == "PASS"
    assert status_by_name["stubby"] == "STUB"
    assert status_by_name["noclaude"] == "MISSING"
    assert status_by_name["skipme"] == "SKIPPED"
    assert ".hidden" not in status_by_name


# ────────────────────────────────────────────────────────────────────
# Output formatting
# ────────────────────────────────────────────────────────────────────


def test_format_text_summary(tmp_path: Path) -> None:
    make_repo(tmp_path, "good", lean_template())
    make_repo(tmp_path, "stub", "# tiny\n")
    results = scan_fleet(tmp_path, set())
    out = format_text(results)
    assert "good: PASS" in out
    assert "stub: STUB" in out
    assert "Summary:" in out


def test_format_json_is_valid(tmp_path: Path) -> None:
    make_repo(tmp_path, "good", lean_template())
    results = scan_fleet(tmp_path, set())
    parsed = json.loads(format_json(results))
    assert isinstance(parsed, list)
    assert parsed[0]["repo"] == "good"
    assert parsed[0]["status"] == "PASS"
    assert parsed[0]["findings"] == []


# ────────────────────────────────────────────────────────────────────
# #1343 — noise-filter tests (worktree, non-git, wiki-sidecar)
# ────────────────────────────────────────────────────────────────────


def test_scan_fleet_skips_non_git_dirs(tmp_path: Path) -> None:
    """Directory without .git is silently excluded (default show_skipped=False)."""
    make_repo(tmp_path, "real", lean_template("real"), git_kind="dir")
    make_repo(tmp_path, "notrepo", lean_template("notrepo"), git_kind="none")
    results = scan_fleet(tmp_path, set())
    names = {r.repo_name for r in results}
    assert "real" in names
    assert "notrepo" not in names


def test_scan_fleet_skips_worktree_dirs(tmp_path: Path) -> None:
    """Directory with .git as a file (worktree pointer) is silently excluded."""
    make_repo(tmp_path, "parent", lean_template("parent"), git_kind="dir")
    make_repo(tmp_path, "parent-123", lean_template("parent-123"), git_kind="file")
    results = scan_fleet(tmp_path, set())
    names = {r.repo_name for r in results}
    assert "parent" in names
    assert "parent-123" not in names


def test_scan_fleet_skips_wiki_sidecars(tmp_path: Path) -> None:
    """Directory name ending in .wiki is silently excluded."""
    make_repo(tmp_path, "real", lean_template("real"), git_kind="dir")
    make_repo(tmp_path, "Repo.wiki", lean_template("Repo.wiki"), git_kind="dir")
    results = scan_fleet(tmp_path, set())
    names = {r.repo_name for r in results}
    assert "real" in names
    assert "Repo.wiki" not in names


def test_scan_fleet_does_not_skip_repos_with_wiki_in_name(tmp_path: Path) -> None:
    """Repo named HermesWiki (no .wiki suffix) is NOT skipped — only the .wiki suffix triggers the filter."""
    make_repo(tmp_path, "HermesWiki", lean_template("HermesWiki"), git_kind="dir")
    make_repo(tmp_path, "wiki-content", lean_template("wiki-content"), git_kind="dir")
    results = scan_fleet(tmp_path, set())
    names = {r.repo_name for r in results}
    assert "HermesWiki" in names
    assert "wiki-content" in names


def test_scan_fleet_show_skipped_includes_filtered_with_reason(tmp_path: Path) -> None:
    """When show_skipped=True, filtered entries appear as SKIPPED with skipped_reason populated."""
    make_repo(tmp_path, "real", lean_template("real"), git_kind="dir")
    make_repo(tmp_path, "notrepo", None, git_kind="none")
    make_repo(tmp_path, "worktree-dir", None, git_kind="file")
    make_repo(tmp_path, "Sidecar.wiki", None, git_kind="dir")
    results = scan_fleet(tmp_path, set(), show_skipped=True)
    by_name = {r.repo_name: r for r in results}
    assert "real" in by_name
    assert by_name["real"].status == "PASS"
    assert by_name["notrepo"].status == "SKIPPED"
    assert by_name["notrepo"].skipped_reason == "not-a-git-repo"
    assert by_name["worktree-dir"].status == "SKIPPED"
    assert by_name["worktree-dir"].skipped_reason == "worktree"
    assert by_name["Sidecar.wiki"].status == "SKIPPED"
    assert by_name["Sidecar.wiki"].skipped_reason == "wiki-sidecar"


def test_scan_fleet_show_skipped_default_filters_silently(tmp_path: Path) -> None:
    """Without show_skipped, filtered entries don't appear in results at all."""
    make_repo(tmp_path, "notrepo", None, git_kind="none")
    make_repo(tmp_path, "worktree-dir", None, git_kind="file")
    make_repo(tmp_path, "Sidecar.wiki", None, git_kind="dir")
    results = scan_fleet(tmp_path, set())
    assert len(results) == 0


def test_scan_fleet_allowlisted_still_shows_with_reason(tmp_path: Path) -> None:
    """Existing allowlist behavior: SKIPPED with skipped_reason='allowlisted'. Visible regardless of show_skipped."""
    make_repo(tmp_path, "skipme", lean_template("skipme"), git_kind="dir")
    results = scan_fleet(tmp_path, {"skipme"})
    by_name = {r.repo_name: r for r in results}
    assert by_name["skipme"].status == "SKIPPED"
    assert by_name["skipme"].skipped_reason == "allowlisted"


# ────────────────────────────────────────────────────────────────────
# #1302: source=origin-main reads from canonical branch, not working tree
# ────────────────────────────────────────────────────────────────────


def test_origin_main_source_ignores_working_tree_drift(tmp_path: Path) -> None:
    """#1302: with source='origin-main', drift on a feature branch's working
    tree must NOT appear in the lint result — origin/main is the source of truth."""
    import subprocess as sp
    repo = tmp_path / "test-repo"
    repo.mkdir()

    def git(*args: str) -> None:
        sp.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    # Clean lean template at the initial commit
    (repo / "CLAUDE.md").write_text(lean_template(), encoding="utf-8")
    git("init", "-q", "-b", "main")
    git("config", "user.email", "test@test.local")
    git("config", "user.name", "test")
    git("add", "CLAUDE.md")
    git("commit", "-q", "-m", "init")
    # Fake origin/main remote-tracking ref (no real remote needed for `git show`)
    git("update-ref", "refs/remotes/origin/main", "HEAD")

    # Pollute working tree with marker-5 drift (simulates a stale feature branch)
    drifted = lean_template() + "\n\n## FIRST: Read AssemblyZero Core Rules\n"
    (repo / "CLAUDE.md").write_text(drifted, encoding="utf-8")

    # source=origin-main: must not see the drift
    result_om = detect_drift(repo / "CLAUDE.md", repo, source="origin-main")
    assert result_om.status == "PASS", (
        f"Expected PASS reading origin/main, got {result_om.status}; "
        f"findings markers={[f.marker for f in result_om.findings]}"
    )

    # source=working-tree (legacy): must see marker 5
    result_wt = detect_drift(repo / "CLAUDE.md", repo, source="working-tree")
    assert result_wt.status == "DRIFT"
    assert any(f.marker == 5 for f in result_wt.findings)


def test_origin_main_source_missing_when_no_origin_ref(tmp_path: Path) -> None:
    """source='origin-main' returns MISSING when origin/main ref doesn't exist
    (e.g., repo has no remote or no `git fetch` has run yet). The working-tree
    CLAUDE.md is NOT a fallback — the strict semantic is 'origin/main is truth.'"""
    import subprocess as sp

    repo = tmp_path / "no-origin"
    repo.mkdir()
    sp.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True, capture_output=True)
    (repo / "CLAUDE.md").write_text(lean_template(), encoding="utf-8")
    result = detect_drift(repo / "CLAUDE.md", repo, source="origin-main")
    assert result.status == "MISSING"
