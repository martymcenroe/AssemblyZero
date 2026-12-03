"""Inventory-as-Code Node for LangGraph.

Issue #599: Automatically discovers .md files and updates docs/0003-file-inventory.md.
"""

import logging
import sys
from pathlib import Path
from typing import Any

from assemblyzero.core import alert as _alert
from assemblyzero.utils.markdown_inventory import (
    InventoryItem,
    categorize_file,
    extract_existing_inventory,
    inject_inventory_table,
)

logger = logging.getLogger(__name__)


def alert_operator(*args, **kwargs):
    return _alert.alert_operator(*args, **kwargs)


def _emit_error(message: str) -> None:
    logger.error("%s", message)
    print(f"ERROR: {message}", file=sys.stderr, flush=True)


def scan_docs_directory(docs_dir: Path) -> list[Path]:
    """Returns a list of all .md files in the docs directory."""
    if not docs_dir.exists() or not docs_dir.is_dir():
        msg = f"Docs directory missing or not a directory: {docs_dir}"
        _emit_error(msg)
        raise FileNotFoundError(msg)
    return list(docs_dir.rglob("*.md"))


def update_inventory_node(state: dict[str, Any]) -> dict[str, Any]:
    """LangGraph node execution: orchestrates the scan, diff, and update process.

    Requires `state["repo_path"]`. A missing or empty repo_path raises
    ValueError -- the previous default to "." (cwd) silently scanned
    and WROTE to whatever directory the caller happened to be in,
    which dirtied audit worktrees and blocked the dependabot review
    tool's cleanup step (#1155). Callers that genuinely want to scan
    cwd must now pass repo_path=Path.cwd() explicitly.

    A repo_path that is not an existing directory raises ValueError too
    (#4703): the write builds docs/ with mkdir(parents=True), so the node
    used to create the whole path. On Windows a test's
    "/path/that/does/not/exist" resolved to C:\\path\\that\\does\\not\\exist
    and was rewritten on every run.
    """
    print("[Inventory] Starting documentation inventory scan...")

    # Validate required state BEFORE the try/except wrapper below. The
    # except block exists to soften I/O errors during the scan (missing
    # dirs, permission denied, etc.) and turn them into structured
    # {"errors": [...]} return values. A missing repo_path is NOT a
    # runtime I/O issue -- it's a caller bug (a test that forgot to
    # set up state, a workflow graph that didn't wire the input). Fast
    # fail with a clear message so callers see it instead of silently
    # scribbling on cwd.
    repo_path_str = state.get("repo_path")
    if not repo_path_str:
        raise ValueError(
            "update_inventory_node requires 'repo_path' in state. "
            "The previous default of '.' silently scanned and wrote to "
            "the caller's cwd, which dirtied worktrees and broke "
            "cleanup-by-removal (#1155). Pass an explicit Path."
        )
    if not Path(repo_path_str).is_dir():
        raise ValueError(
            f"update_inventory_node: repo_path {repo_path_str} is not a "
            "directory. The node writes docs/0003-file-inventory.md under "
            "it and would build the whole path to do so (#4703)."
        )

    try:
        repo_path = Path(repo_path_str)
        docs_dir = repo_path / "docs"
        inventory_file = docs_dir / "0003-file-inventory.md"

        existing_items = extract_existing_inventory(inventory_file)
        existing_map = {item["path"]: item for item in existing_items}

        md_files = scan_docs_directory(docs_dir)

        updated_items: list[InventoryItem] = []
        entries_added = 0

        for file_path in md_files:
            # Use posix paths for consistency in markdown output
            rel_path = file_path.relative_to(repo_path).as_posix()

            if rel_path in existing_map:
                updated_items.append(existing_map[rel_path])
            else:
                updated_items.append({
                    "path": rel_path,
                    "filename": file_path.name,
                    "category": categorize_file(
                        file_path.relative_to(repo_path)
                    ),
                    "status": "Active",
                })
                entries_added += 1

        # Sort by Category, then Filename
        updated_items.sort(key=lambda x: (x["category"], x["filename"]))

        inject_inventory_table(inventory_file, updated_items)

        print(
            f"[Inventory] Updated successfully. Added {entries_added} new entries."
        )
        return {
            "inventory_updated": True,
            "inventory_entries_added": entries_added,
            "errors": [],
        }

    except Exception as e:  # noqa: BLE001 - logged, alerted, returns error_message to route to HALT
        error_msg = f"Failed to update inventory: {type(e).__name__}: {e}"
        _emit_error(error_msg)
        alert_operator(
            what="update documentation inventory failed",
            where="assemblyzero.nodes.inventory:update_inventory_node",
            cause=f"{type(e).__name__}: {e}",
            consequence="returning error_message to HALT workflow",
            repo=str(repo_path_str),
        )
        return {
            "inventory_updated": False,
            "inventory_entries_added": 0,
            "errors": [error_msg],
            "error_message": error_msg,
        }