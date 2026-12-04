# Implementation report: batch D23 (issues 2952, 2957, 2965, 2964)

Four findings of the #2927 audit, each re-checked on origin/main at 17bd0240 before any edit. PR #4955, which moved origin/main from c12ead8e to 17bd0240, touched none of the four sites.

## 2952: a tracked, zero-byte module that nothing imports

`assemblyzero/workflows/orchestrator/orchestrator.py` was 0 bytes and is removed with `git rm`. No tracked file under `assemblyzero/`, `tools/` or `tests/` imports it: the new test parses each with `ast` and reads its import statements, so a comment or string that names the module does not count. The remaining mentions are history and stay as they are: `docs/lld/active/LLD-838.md`, the lineage folders and the audit ledger. `docs/0003-file-inventory.md` has no row for the file.

## 2957: the triage brief was written to the OS temp directory

`assemblyzero/workflows/orchestrator/stages.py`, `_fetch_issue_body_to_temp_brief`, wrote the brief with `tempfile.mkstemp` and never removed it. It now writes the target repo's `docs/lineage/{N}/issue-brief.md` directly: it creates the parent folder, writes `issue-brief.md.tmp` in that folder and renames it into place with `os.replace`, then returns the canonical path. A write that fails removes the staging file if it exists, logs the cause, alerts the operator and returns `("", cause)`. `import tempfile` is gone; nothing else in the file used it. The function keeps its name, because the fail-open baseline keys on it.

`run_triage_stage` no longer copies a temp file to the canonical path, since the helper has already written there; the path the helper returns is the stage's `artifact_path`. A brief that cannot be written fails the stage through the existing `failed` result, whose error message still points at the hand-authored workaround.

Already met before this change: the issue's second half, that a failed copy left the stage `passed` with an address in the temp directory. On origin/main, `run_triage_stage` already alerted and returned `failed` when the copy raised. A new test pins that, and it passed on the code before this change. The alert now comes from the helper, where the write happens.

The helper's third exception handler now alerts the operator, so the fail-open audit no longer counts it as a finding. `tools/audit_fail_open.py --write-baseline`, the route `test_the_baseline_is_not_stale` names, removed its entry `stages.py::_fetch_issue_body_to_temp_brief::except_handler::2` from `tests/fixtures/fail_open_baseline.json`. Handlers 0 and 1 are unchanged and keep their entries. The same run rewrote the baseline's stated denominator to the live tree: sites examined 11507 to 12263, findings 92 to 91, files scanned unchanged at 320. The 756 extra sites came from code that landed earlier; this batch did not add them.

## 2965: the Gemini review detector was a bare substring test

`assemblyzero/workflows/requirements/audit.py`, `detect_gemini_review`, returned `"### Gemini Review" in lld_content`. It now scans the document line by line and tracks code fences: three or more backticks or tildes, indented at most three spaces, closed by the same character at least as long. It returns True only for a line that is exactly `### Gemini Review`, outside a fence, with nothing after it but whitespace. A mention in prose, a heading inside a fence, an indented heading and a longer heading starting with the same words all return False. The scan uses no regular expression.

The function has no production caller. Production takes the flag from workflow state (`assemblyzero/workflows/requirements/nodes/finalize.py`, `"has_gemini_review": verdict_count > 0`), the route the issue prefers, and `update_lld_status` only reads the `review_info` it is given. The fix is to the detector itself. `update_lld_status` is unchanged.

## 2964: the approval-cache write was not atomic

Already met on origin/main: the failed read no longer collapses to an empty cache. `_read_status_file` alerts the operator and raises `ValueError` ("cannot be read") on a `JSONDecodeError` or `OSError`, and `save_lld_tracking` reads before it writes, so an unreadable cache stops the save and stays untouched. The existing tests in `tests/unit/test_requirements_audit_loud_failure.py` (`TestApprovalCache`) pin it. Nothing is renamed aside, because nothing overwrites the file.

Still live, and fixed here: `save_lld_tracking` wrote the live cache path with `write_text`. It now writes `<cache>.tmp` in the same folder and renames it over the cache with `os.replace`. On any `OSError` after the write starts, it removes the staging file and re-raises; nothing is swallowed. The `mkdir` and `encoding="utf-8"` are kept.

## Version

No version bump: the package version stays 0.1.0, as in earlier batches.
