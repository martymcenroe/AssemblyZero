# Implementation report: batch D60 (#3130, #3131, #3133, #3140)

Built from origin/main `f5f381fd` in worktree `AssemblyZero-3130`, branch `3130-d60-flag-config-audit-counts-console`. All four issues were open with no comments when the build began. Three source files change; three test files are new; no existing test file changes. No version bump (0.1.0).

## #3130: an unreadable flag config file gets its own status

`tools/backfill_assemblyzero_flag.py`: `process_repo` (303-314) now calls `_classify_and_flip` (317), which holds the function's former body with every line unchanged, and its `except ValueError as exc:` returns `RepoResult(repo_path.name, "ERROR_UNREADABLE_CONFIG", str(exc))` when `_raised_in` (293-300) finds `needs_flip`'s frame in the exception's traceback, and re-raises any other `ValueError`. One import line (47) adds `Callable`. Nothing else in the file changes. `main`'s existing `ERROR_` path prints the line to stderr, tallies the status in the summary, alerts once and exits 2, and the loop goes on to the repositories after the bad one. Before, the `ValueError` left `process_repo` and reached `main`'s whole-run catch: exit 1, no summary, and the later repositories were never classified.

## #3131: created and updated come from whether the directory existed

`tools/backfill_issue_audit.py`, `backfill_issue`: `existed = audit_dir.exists()` is read once, before the existing-directory check and before the `mkdir`; the check reads `if existed:` and the status is `"updated" if existed else "created"`. A dry run now reports the status the real run would.

## #3133: the issue list is fetched to its end, or refused at the ceiling

`tools/backfill_issue_audit.py`: a module constant `ISSUE_FETCH_CEILING = 100_000`. `fetch_issues` with no `limit` asks `gh issue list` for `--limit 100000` (was `1000`) and raises `RuntimeError("Failed to fetch issues: ...")` naming the repository, the count and the ceiling when the returned list reaches the ceiling; the text holds neither `rate limit` nor `429`, so `fetch_with_backoff` does not retry it. The list call's timeout rises from 60 to 600 seconds. `backfill_repo`'s existing catch prints `ERROR:`, alerts once and raises `_AlertedBackfillError` (exit 1 from `main`). With an explicit `--limit N` and exactly N issues returned, the `Found` line reads `Found N issues (stopped at --limit N; the repository may hold more)`.

## #3140: the collector widens its console before it logs

`tools/collect_cross_project_metrics.py`, `main`: before `# Configure logging`, it imports `install` from `assemblyzero.core.utf8_console` and calls it, with a comment naming #1493 and #3140. stdout and stderr are reconfigured in place to UTF-8 with `errors="replace"`. The check mark at the per-repository line stays.

## Departures and choices

1. Default 1 (#3130): `process_repo` catches only `ValueError` from `needs_flip` (which wraps both the parse and the read failure) and returns `ERROR_UNREADABLE_CONFIG` with the error text as its detail; the run goes on to the next repository. `main` is unchanged: its existing `ERROR_` path prints, tallies, alerts once and exits 2, as for every other per-repository error (the issue asks only for non-zero). An `OSError` from `Path.exists()` itself (a directory that cannot be listed) still stops the whole run through `main`'s catch.
2. #3130's first requirement (`needs_flip` returns a three-way answer, or raises) was already met at the tip by #4662 (PR #4851): `needs_flip` raises `ValueError` for a parse or read error. It is unchanged.
3. Default 4 (#3133): no second API call and no search API. With no `--limit`, `gh issue list` is asked for up to `ISSUE_FETCH_CEILING` (100,000) and pages until the list ends; a list shorter than the ceiling proves the end was reached, and a list that reaches it is refused loudly.
4. Default 5 (#3133): an explicit `--limit N` stays a partial run by request: no raise, and the `Found` line says it stopped at the limit when the list holds exactly N.
5. Default 6 (#3133): the list call's timeout rises from 60 to 600 seconds, since a full fetch of this repository is about three times the old cap; a timeout stays loud (`main`'s catch, exit 1, one alert). Not tried against live GitHub.
6. Default 7 (#3140): the console is widened inside `main`, not at import, because the tests import the module and an import-time call would reconfigure pytest's streams at collection; the check mark stays.
7. #3140's cross mark was already gone at the tip: PR #4856 made the failure line `logger.exception("ERROR: Failed to collect %s", ...)`.
8. The order's note on #3140 said a failed handler write does not propagate out of `logger.info` but is lost under a `--- Logging error ---` block. The before-fix log (`tests-before-fix.txt`) shows otherwise when the handler's stream is `sys.stderr` itself, as `logging.basicConfig` sets it up: the write raises `UnicodeEncodeError`, `handleError` writes `--- Logging error ---` and then prints the call stack, whose source line for 136 carries the check mark, to the same cp1252 stream; that second `UnicodeEncodeError` is not an `OSError`, so it escapes `handleError` and `logger.info`. The loop's `except Exception` catches it, and its `logger.exception` fails the same way inside `handleError`'s traceback print and escapes `main`. The issue's description (the exception propagates and the run dies partway) holds on Python 3.14; the order's correction does not.
9. Tests (g) and (h) set `ISSUE_FETCH_CEILING` with `monkeypatch.setattr(..., raising=False)`, so before the fix they fail for the stated reason (no raise) rather than for the missing attribute.
10. Test (e)'s `gh` answer spells the state `OPEN`, as `gh issue list --json state` does; the test reads the audit directory through `get_audit_dir`, so it does not depend on the spelling. See item 11.
11. Defect noticed and not fixed: `tools/backfill_issue_audit.py` compares `issue.state` with lowercase `"open"` (`get_audit_dir`, 458; the progress line, 688), but `gh issue list --json state` returns `OPEN` (read live for one open issue of this repository), so every issue a real run fetches is filed under `docs/audit/done/` and printed `[CLOSED]`. The before-fix log shows `[CLOSED]` for the two open rows. Left for the lander to file as a follow-up; the builder was told to file no issue.
12. Follow-ups for the lander (default 9): (A) run `tools/backfill_assemblyzero_flag.py` in its default preview over the Projects roots and repair any `ERROR_UNREADABLE_CONFIG` it lists, the count recorded without naming a private repository (#3130's "not established"); (B) count the audit directories missing under `docs/audit/active/` and `docs/audit/done/` against the full issue list, now that the backfill fetches every issue, and run a backfill if any (#3133's "not established").
13. The 4662 file was run whole, not only its two named ranges, and `test_analytics_tools_loud_failure_4033.py` whole, not only its collector class; both are unchanged in this worktree.
14. The worktree had no Poetry environment; `poetry install` created one before the first test run (log `poetry-install.txt`).
15. Mend before landing: the first draft's added lines, one commit subject and the PR body spelled the flag config file's name, which carries a private repository's name. The prose now says "the flag config file". The test reads the file's name off the path the real `process_repo` asks `exists()` of, through a path subclass on a probe directory (fixture `config_name`). In the tool, the `needs_flip` call line and every other line that names the file stay byte for byte: Python cannot wrap a line in `try:` without indenting it, so the body moved, unchanged, into `_classify_and_flip`, and `process_repo` wraps it, catching only a `ValueError` raised inside `needs_flip`. This adds lines outside the order's 296-299 boundary. The #3130 commit's subject was reworded. Logs: `tests-mend-targeted.txt`, `audits-mend.txt`, `ruff-mend.txt`.

## Unchanged

The flag tool's PR flow and `main`; the issue-audit tool's file contents and summary; the collector's collection and output; `assemblyzero/`; every existing test file.
