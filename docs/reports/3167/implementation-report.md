# Implementation report: batch D63 (#3167, #3177)

Worktree `../AssemblyZero-3167`, branch `3167-d63-gemini-preview-key-cap`, cut from origin/main `121f5962` (batch D61, which touches none of this batch's files; the order was written at `3fd60f07`).

## #3167: the GEMINI.md cleanup previews its cut, bounds it and merges only with `--merge`

`tools/fix_gemini_ack.py`:
- `fix_repo(repo, token, apply, merge=False)` fetches `GEMINI.md` through `get_gemini_md` first, on every path. No file returns `<repo>: no GEMINI.md (skipped)`; a text the cut leaves unchanged returns `<repo>: no handshake section (skipped)`.
- The dry run returns `<repo>: WOULD remove N line(s) from GEMINI.md` followed by a unified diff of the cut (`difflib.unified_diff`, one line of context, `fromfile` `<repo>/GEMINI.md (main)`, `tofile` `<repo>/GEMINI.md (after the cut)`).
- New `MAX_CUT_LINES = 40`, `CutTooLargeError(ValueError)` and `plan_cut(repo, text)`, which returns the text after the cut and the number of lines it removes, and raises `CutTooLargeError` naming the repo, the count and the bound when the count is over 40. The `HANDSHAKE_RE` comment now says the match runs to EOF when the section is the file's last, so the bound carries the safety.
- The apply path asks `find_open_pr` (`gh pr list --head strip-gemini-handshake-ack --state open`) first. When no PR is open it clones, cuts, commits, pushes and opens one as before, except that the cloned text goes through `plan_cut` again. When one is open it clones and pushes nothing and uses that PR.
- Without `merge` the apply path returns `<repo>: opened <url>; not merged (review it, then re-run with --apply --merge)`, or `<repo>: PR already open at <url>; not merged` for a reused PR. With `merge` it waits for the PR, refuses a stuck state and squash-merges, as before.
- `main` gains `--merge`; `--merge` without `--apply` stops with exit 2 and `--merge requires --apply` before the token is read. The closing line of a dry run says `Re-run with --apply to open N PR(s); nothing is merged without --merge.`; of an `--apply` run without `--merge`, `PRs opened, none merged. Review one diff, then re-run with --apply --merge to merge them.` A `CutTooLargeError` reaches the per-repo handler unchanged: `ERROR:`, one alert, exit 1.

## #3177: the claude-key sweep refuses a repo list over its cap

`tools/fleet_remove_claude_key.py`:
- The slice `repos = repos[: args.limit]` is gone. When `--repos` names more repos than `--limit` (default `MAX_REPOS_PER_RUN`, 100), `main` prints `ERROR: Refusing: N repos given, the cap is L; no repo was processed. Split the list into runs of at most L.` to stderr, alerts once (`what="validate --repos length for fleet_remove_claude_key"`, consequence `sweep aborted with exit code 2`) and returns 2, before the header line, so a refused run prints no `over N repo(s)` line and runs no `gh` command.
- A list exactly at the cap runs as before. `--limit` gains its help text, and the module docstring says a longer list is refused whole with exit 2.

## Departures from the order and the issues

1. #3167, default 1: `fix_repo` fetches `GEMINI.md` itself through `get_gemini_md` on every path, so the dry run has the text in hand; in a fleet run each target's file is then read twice (once by `discover_targets`).
2. #3167, default 2: `--merge` without `--apply` is a command-line error (exit 2, `--merge requires --apply`), raised before the token is read, not a silent dry run.
3. #3167, default 3: the bound is 40 removed lines, the issue's figure, counted as the file's lines before minus after (so the blank lines `strip_handshake` collapses count too). A cut of exactly 40 passes. An over-bound repo is a per-repo failure: `ERROR:`, one alert, exit 1, in a dry run too, and nothing is cloned or changed.
4. #3167, default 4: `HANDSHAKE_RE` is unchanged; the bound, not a narrower pattern, carries the safety.
5. #3167, default 5: the apply path checks the bound again on the cloned text, which is what is pushed.
6. #3167, default 6: `--apply` reuses a PR an earlier run left open on the same branch (`find_open_pr`) instead of cloning and pushing again, so the second run, `--apply --merge`, merges the PRs the first run opened.
7. #3167: the wait, the stuck-state refusal and the squash merge (lines 236-242 before the change) move unchanged into a new helper, `_merge_pr`, which the opened PR and a reused PR both reach. The clone block (206-234, including the temporary-directory line; see #3168) keeps its indentation; only its line 212 changed (`strip_handshake` to `plan_cut`).
8. #3167: the `--apply` help said `actually clone/edit/PR/merge`; it now says `clone/edit/push and open one PR per repo`, since `--apply` alone merges nothing. The order did not name this line.
9. `tests/unit/test_fleet_ops_loud_failure_4051.py` line 150, in `test_site_192_pr_never_mergeable_counts_as_failure_and_exits_one`: the argument list `["--repo", "demo-repo", "--apply"]` became `["--repo", "demo-repo", "--apply", "--merge"]`, since the stuck-PR path it pins is now reached only with `--merge`. Its fake runner answers the new open-PR lookup with an empty stdout, so it opens a PR as before.
10. #3167: the over-cut sweep of each repository's `GEMINI.md` history (the issue's "Not established") was not run: it reads other repositories.
11. #3167: the issue's line numbers were stale; its `:151-153`, `:155-189` and `:53-56` were 202-203, 205-242 and 60-62 at the tip before the change.
12. Tests: two tests beyond the order's (a) to (i): an over-bound repo with `--apply` (exit 1, no command run, no branch in the bare remote) and default 5 (the API copy within the bound, the clone over it: refused after the clone and before any push).
13. #3177, default 7: a list over the cap exits 2, not the issue's suggested 1: the same file returns 2 for an empty `--repos`, and both are a command line the tool will not act on. `ERROR:` on stderr and one alert, as the empty-list refusal does.
14. #3177: the issue's `:301` was 358 at the tip before the change.
15. #3177: the indent note the issue recorded and did not file (the two-space indent in `compute_new_content`) is left as the issue left it; the sibling tool the issue quotes is not edited.

No version bump (0.1.0).
