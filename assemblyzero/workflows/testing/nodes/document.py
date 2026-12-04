"""N8: Document node for TDD Testing Workflow.

Issue #93: N8 Documentation Node

Auto-generates documentation artifacts after successful implementation:
- Wiki page (for significant features)
- Runbook (for operational features)
- Lessons learned (always)
- README updates (for major features)
- c/p documentation (for CLI tools)
"""

import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any

from assemblyzero.workflows.testing.audit import (
    gate_log,
    get_repo_root,
    log_workflow_execution,
)
from assemblyzero.workflows.testing.state import TestingWorkflowState
from assemblyzero.workflows.testing.templates import (
    generate_cli_doc,
    generate_lessons_learned,
    generate_prompt_doc,
    generate_runbook,
    generate_wiki_page,
    get_next_doc_number,
    update_wiki_sidebar,
)


def detect_doc_scope(lld_content: str) -> str:
    """Detect documentation scope from LLD content.

    Args:
        lld_content: Full LLD content.

    Returns:
        "full", "minimal", or "none".
    """
    content_lower = lld_content.lower()

    # Check for explicit markers
    if "<!-- doc-scope: full -->" in lld_content:
        return "full"
    if "<!-- doc-scope: none -->" in lld_content:
        return "none"
    if "<!-- doc-scope: minimal -->" in lld_content:
        return "minimal"

    # Heuristics
    is_bugfix = any(kw in content_lower for kw in ["bugfix", "hotfix", "fix #", "bug fix"])
    is_new_feature = any(kw in content_lower for kw in ["new feature", "implement ", "add feature"])
    is_workflow = any(kw in content_lower for kw in ["workflow", "state machine", "langgraph"])
    is_significant = any(kw in content_lower for kw in ["major", "significant", "breaking"])

    if is_bugfix and not is_new_feature:
        return "minimal"
    if is_workflow or is_new_feature or is_significant:
        return "full"
    return "minimal"


def should_generate_wiki(state: TestingWorkflowState) -> bool:
    """Check if wiki page should be generated.

    Args:
        state: Current workflow state.

    Returns:
        True if wiki page should be generated.
    """
    lld_content = state.get("lld_content", "")

    # Skip for bugfixes
    if "bugfix" in lld_content.lower() or "hotfix" in lld_content.lower():
        return False

    # Generate for features with significant scope
    has_new_feature = "new feature" in lld_content.lower()
    has_workflow = "workflow" in lld_content.lower()
    has_architecture = "architecture" in lld_content.lower()

    return has_new_feature or has_workflow or has_architecture


def is_operational_feature(state: TestingWorkflowState) -> bool:
    """Check if this feature needs a runbook.

    Args:
        state: Current workflow state.

    Returns:
        True if runbook should be generated.
    """
    lld_content = state.get("lld_content", "").lower()
    impl_files = state.get("implementation_files", [])

    has_workflow = "workflow" in lld_content or "langgraph" in lld_content
    has_cli = any("tools/" in f for f in impl_files)
    has_runbook_indicator = "runbook" in lld_content or "operational" in lld_content

    return has_workflow or has_cli or has_runbook_indicator


def is_cli_tool(state: TestingWorkflowState) -> bool:
    """Check if implementation includes a CLI tool.

    Decided on path components (#3023): a file is a CLI entry point when
    ``tools`` is one of its directory components, never because its name
    holds the letters ``cli`` (every ``*client*.py`` does) or ``tools``.

    Args:
        state: Current workflow state.

    Returns:
        True if c/p documentation should be generated.
    """
    impl_files = state.get("implementation_files", [])
    return any(
        "tools" in PurePosixPath(f.replace("\\", "/")).parts[:-1]
        for f in impl_files
    )


def should_update_readme(state: TestingWorkflowState) -> bool:
    """Check if README should be updated.

    Args:
        state: Current workflow state.

    Returns:
        True if README should be updated.
    """
    lld_content = state.get("lld_content", "")

    # Check for explicit marker
    if "<!-- update-readme: true -->" in lld_content:
        return True
    if "<!-- update-readme: false -->" in lld_content:
        return False

    # Heuristics: major features warrant README update
    is_major = any(kw in lld_content.lower() for kw in [
        "major feature", "breaking change", "new workflow", "new tool"
    ])

    return is_major


def extract_feature_name(state: TestingWorkflowState) -> str:
    """Extract feature name from LLD content.

    Args:
        state: Current workflow state.

    Returns:
        Feature name string.
    """
    lld_content = state.get("lld_content", "")

    # Try to extract from title. #3025: the first heading (a line that opens
    # with one to three "#" and a space or tab), never the first "#"
    # anywhere; "[ \t]*" around the hyphen or en dash, never "\s*", so the
    # match cannot run across a newline and promote the next line.
    title_match = re.search(
        r"^#{1,3}[ \t]+(?:\d+[ \t]*[-–][ \t]*)?(.+)$",
        lld_content,
        re.MULTILINE,
    )
    if title_match:
        title = title_match.group(1).strip()
        # Clean up common prefixes
        title = re.sub(r"^(?:LLD|Feature|Issue)[\s:]*", "", title, flags=re.IGNORECASE)
        if title and len(title) > 3:
            return title

    # Fallback to issue number
    issue_number = state.get("issue_number", 0)
    return f"Feature-{issue_number}"


class DocumentationError(RuntimeError):
    """A documentation artifact N8 set out to write could not be written.

    Raised, never reported as "SKIPPED" (ledger 0908, lines 292, 308, 338,
    350): N8 has no route to HALT, so the raise reaches the run's entry
    point, which reports and alerts it.
    """


def update_readme(state: TestingWorkflowState, repo_root: Path) -> bool:
    """Update README.md with new feature entry.

    Args:
        state: Current workflow state.
        repo_root: Repository root path.

    Returns:
        True if README was updated; False when the feature is already
        listed under the README's Features section ("already listed"), or
        the README keeps no Features section to add it to ("no Features
        section"). `_readme_update` says which.

    Raises:
        FileNotFoundError: there is no README.md, naming it (ledger 0908,
            line 182). It used to return False, reported as "no update
            needed".
    """
    return _readme_update(state, repo_root)[0]


def _readme_update(state: TestingWorkflowState, repo_root: Path) -> tuple[bool, str]:
    """`update_readme`, with what happened in words for N8 to print.

    A README with no "## Features" section keeps no feature list, so there
    is no list to add the entry to, and it is left alone (ledger 0908, line
    215, kept): most READMEs in the fleet, AssemblyZero's among them, have
    none, and N8 decides to update one from keywords in the LLD. It is said
    as that, never as "no update needed".

    "Already listed" is read from the Features list alone (#3026): an entry
    whose name is the feature's, never the name anywhere in the README.
    """
    readme_path = repo_root / "README.md"
    if not readme_path.is_file():
        raise FileNotFoundError(
            f"N8 decided the README needs a feature entry, and {readme_path} "
            f"does not exist"
        )

    feature_name = extract_feature_name(state)
    issue_number = state.get("issue_number", 0)

    readme_content = readme_path.read_text(encoding="utf-8")

    # Find Features section and add entry
    features_pattern = r"(##\s*Features\s*\n)(.*?)(?=\n##|\Z)"
    match = re.search(features_pattern, readme_content, re.DOTALL | re.IGNORECASE)

    if match:
        features_header = match.group(1)
        features_content = match.group(2)

        # #3026: already listed means a list item under Features whose name
        # is the feature's, bold optional and case ignored, followed by the
        # line's end or a dash or colon. A longer entry name that begins
        # with it ("- Widget workflow engine") is another entry.
        entry_pattern = (
            r"^[ \t]*[-*][ \t]+(?:\*\*)?"
            + re.escape(feature_name)
            + r"(?:\*\*)?[ \t]*(?:$|[-:–—])"
        )
        if re.search(entry_pattern, features_content, re.MULTILINE | re.IGNORECASE):
            return False, (
                f"no update needed: {feature_name} is already listed under Features"
            )

        new_entry = f"- **{feature_name}** - See [Issue #{issue_number}](https://github.com/issues/{issue_number})\n"

        # Add at end of features list
        if features_content.strip():
            new_features_content = features_content.rstrip() + "\n" + new_entry
        else:
            new_features_content = new_entry

        readme_content = readme_content.replace(
            match.group(0),
            features_header + new_features_content,
        )
        readme_path.write_text(readme_content, encoding="utf-8")
        return True, "updated"

    return False, f"{readme_path} has no Features section, so no entry was added"


def _failed(issue_number: int, artifact: str, exc: Exception) -> DocumentationError:
    """The ERROR line for an artifact N8 could not write, and the error to raise."""
    message = (
        f"[N8] issue #{issue_number}: {artifact} could not be written: "
        f"{type(exc).__name__}: {exc}. N8 stops; the documentation is not complete."
    )
    print(f"ERROR {message}", file=sys.stderr)
    return DocumentationError(message)


def document(state: TestingWorkflowState) -> dict[str, Any]:
    """N8: Generate documentation artifacts.

    Args:
        state: Current workflow state.

    Returns:
        State updates with documentation paths.
    """
    gate_log("[N8] Generating documentation...")

    # Issue #547: Skip-on-resume — don't re-call Claude if docs already generated
    if state.get("doc_lessons_path"):
        gate_log("[N8] Documentation already generated — skipping")
        return {}

    issue_number = state.get("issue_number", 0)
    repo_root_str = state.get("repo_root", "")
    repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()
    lld_content = state.get("lld_content", "")
    implementation_files = state.get("implementation_files", [])
    audit_dir = Path(state.get("audit_dir", ""))

    # Ensure audit dir exists
    if not audit_dir.exists():
        audit_dir.mkdir(parents=True, exist_ok=True)

    # 1. Analyze LLD for doc scope
    doc_scope = state.get("doc_scope", "auto")
    if doc_scope == "auto":
        doc_scope = detect_doc_scope(lld_content)
    print(f"    Doc scope: {doc_scope}")

    # 2. Generate lessons learned (always)
    lessons_path = generate_lessons_learned(
        issue_number=issue_number,
        audit_dir=audit_dir,
        state=dict(state),
        repo_root=repo_root,
    )
    print(f"    Lessons learned: {lessons_path}")

    if doc_scope == "none":
        # Log and return early
        log_workflow_execution(
            target_repo=repo_root,
            issue_number=issue_number,
            workflow_type="testing",
            event="doc_complete",
            details={"scope": "none", "lessons_path": str(lessons_path)},
        )
        return {
            "doc_lessons_path": str(lessons_path),
            "doc_wiki_path": "",
            "doc_runbook_path": "",
            "doc_readme_updated": False,
            "doc_cp_paths": [],
        }

    feature_name = extract_feature_name(state)

    # Ledger 0908, lines 292, 308, 338, 350: an artifact N8 set out to write
    # that raises stops the node, named, instead of printing "SKIPPED" and
    # going on.

    # 3. Generate wiki page (if full scope and appropriate)
    wiki_path = ""
    if doc_scope == "full" and should_generate_wiki(state):
        try:
            wiki_path_obj = generate_wiki_page(
                feature_name=feature_name,
                lld_content=lld_content,
                issue_number=issue_number,
                repo_root=repo_root,
                # #3068: the canonical LLD, not lld_path (the spec here).
                lld_path=state.get("original_lld_path", ""),
            )
            sidebar_updated = update_wiki_sidebar(wiki_path_obj)
        except Exception as e:
            raise _failed(issue_number, "the wiki page", e) from e
        wiki_path = str(wiki_path_obj)
        print(f"    Wiki page: {wiki_path}")
        # Ledger 0908, line 289 (kept): None is "no _Sidebar.md in this
        # wiki" and False is "the page is already listed"; both are absences,
        # not failures, and each is named. generate_wiki_page makes the wiki
        # directory itself, so a repository with no wiki gets a page and no
        # sidebar. A sidebar that cannot be read or written raises above.
        if sidebar_updated:
            print("    Wiki sidebar: updated")
        elif sidebar_updated is None:
            print(
                f"    Wiki sidebar: no _Sidebar.md in {wiki_path_obj.parent}, so "
                f"the page is not linked from a sidebar"
            )
        else:
            print("    Wiki sidebar: not changed (the page is already listed)")

    # 4. Generate runbook (if operational feature)
    runbook_path = ""
    if is_operational_feature(state):
        try:
            runbook_path_obj = generate_runbook(
                feature_name=feature_name,
                lld_content=lld_content,
                issue_number=issue_number,
                repo_root=repo_root,
                implementation_files=implementation_files,
                lld_path=state.get("original_lld_path", ""),
            )
        except Exception as e:
            raise _failed(issue_number, "the runbook", e) from e
        runbook_path = str(runbook_path_obj)
        print(f"    Runbook: {runbook_path}")

    # 5. Generate c/p docs (if new CLI tool). Issue #1627: the 907/908 c/p docs
    # are AZ-internal boilerplate (they assume an AssemblyZero context and target
    # docs/skills/), so skip them for external-repo builds. The orchestrator sets
    # skip_cp_docs when target_repo != assemblyzero_root. wiki/runbook/README are
    # kept (they are useful feature docs) and committed via the post-document
    # checkpoint (#1631).
    cp_paths: list[str] = []
    if is_cli_tool(state) and not state.get("skip_cp_docs"):
        try:
            # #3074: the pair's number is taken once, before either file
            # exists, and passed to both; each generator used to take its
            # own, so the p document got the next number and both
            # cross-links named files that were never written.
            doc_num = get_next_doc_number(repo_root / "docs" / "skills")
            cli_path = generate_cli_doc(
                tool_name=feature_name,
                lld_content=lld_content,
                issue_number=issue_number,
                repo_root=repo_root,
                implementation_files=implementation_files,
                doc_num=doc_num,
            )
            cp_paths.append(str(cli_path))

            prompt_path = generate_prompt_doc(
                tool_name=feature_name,
                lld_content=lld_content,
                issue_number=issue_number,
                repo_root=repo_root,
                implementation_files=implementation_files,
                doc_num=doc_num,
            )
            cp_paths.append(str(prompt_path))
        except Exception as e:
            raise _failed(issue_number, "the c/p docs", e) from e
        print(f"    c/p docs: {len(cp_paths)} files")

    # 6. Update README (if major feature)
    readme_updated = False
    if should_update_readme(state):
        try:
            readme_updated, readme_note = _readme_update(state, repo_root)
        except Exception as e:
            raise _failed(issue_number, "the README entry", e) from e
        print(f"    README: {readme_note}")

    # Log completion
    log_workflow_execution(
        target_repo=repo_root,
        issue_number=issue_number,
        workflow_type="testing",
        event="doc_complete",
        details={
            "scope": doc_scope,
            "lessons_path": str(lessons_path),
            "wiki_path": wiki_path,
            "runbook_path": runbook_path,
            "readme_updated": readme_updated,
            "cp_paths": cp_paths,
        },
    )

    print("\n    Documentation COMPLETE!")

    return {
        "doc_wiki_path": wiki_path,
        "doc_runbook_path": runbook_path,
        "doc_lessons_path": str(lessons_path),
        "doc_readme_updated": readme_updated,
        "doc_cp_paths": cp_paths,
    }
