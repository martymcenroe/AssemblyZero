# Test report: batch D63 (#3167, #3177)

Logs are in `data/scratch-2026-12-04-d63/` of the primary checkout. The #3167 tests build a bare git repository in pytest's `tmp_path`, seed `GEMINI.md` on its `main` from a work clone, and run the real `fix_repo`, `plan_cut` and `main`. Only the GitHub boundary is patched: `get_gemini_md` (the Contents read), `_gh_token`, `_wait_mergeable` (its poll) and, inside `_run`, the `gh` commands; the original `_run` is kept and every `git` command goes through it, so the clone, branch, add, commit and push run for real against the bare repository (`gh repo clone` is answered by a real `git clone` of it). `tempfile.tempdir` points into `tmp_path` and the four git identity variables are set, so the tool's clone stays in `tmp_path`. Nothing reaches GitHub. The `operator_alerts` fixture records alerts.

New files:
- `tests/unit/test_fix_gemini_ack_preview_bound_merge_3167.py`, 13 tests: (a) the dry run over the 10-line seed says `WOULD remove 4 line(s)` and its diff removes the handshake header and `Say ACK.` and not `## Rules`, with `_run` failing the test if called; (b) a handshake section that is the file's last with 45 body lines (46 removed): `plan_cut` raises `CutTooLargeError` naming `repo-a`, 46 and 40, and the dry run of `main` exits 1 with `ERROR: repo-a` and an alert naming the repo; (b, apply) the same seed with `--apply` exits 1 with no command run and no branch in the bare remote; (default 5) the API copy within the bound and the clone over it: refused after the clone, before any push, no branch in the bare remote; (c) 39 body lines, 40 removed: passes, `WOULD remove 40 line(s)`; (d) `--apply` without `--merge`: the result names PR 7 and `not merged`, no merge command, and `git show strip-gemini-handshake-ack:GEMINI.md` in the bare remote holds `## Rules` and not `Session Initialization`; (e) with `merge=True`: the last command is the squash merge of PR 7 and the result begins `repo-a: fixed via`; (f) an open PR 9 from an earlier run: with `merge=True` no clone and no push, the wait and the merge name PR 9; with `merge=False` the result says `already open` and `not merged`; (g) `--fleet --merge` exits 2 with `--merge requires --apply` before the token is read; (h) the dry run's closing line says `nothing is merged without --merge`, and `--apply`'s says `none merged`, exit 0; (i) no `GEMINI.md`: the dry run returns `repo-a: no GEMINI.md (skipped)` and runs nothing.

- `tests/unit/test_fleet_remove_claude_key_cap_3177.py`, 4 tests. The module's runner `run` is replaced by a recorder that answers every call `HTTP 404: Not Found` with exit 1, as the 4051 file's #4054 tests do: (j) three names with `--limit 2` exit 2, the recorder holds no call, stderr holds `ERROR: Refusing: 3 repos given, the cap is 2`, stdout has no `key=effort over` header, one alert; (k) the same with `--apply`; (l) three names with `--limit 3` run: each name reaches the recorder and the summary, exit 1 (each repo is a 404); (m) the same with the default cap.

Changed: `tests/unit/test_fleet_ops_loud_failure_4051.py` line 150, the argument list `["--repo", "demo-repo", "--apply"]` to `["--repo", "demo-repo", "--apply", "--merge"]`.

## Before the fix (untouched code), `before-fix.txt`

The two new files and the changed 4051 test: 16 failed, 2 passed. Each #3167 test failed for the reason the change addresses: (a) and (i) the one-line `WOULD strip handshake/ACK` return; (b), default 5 and (c) no `CutTooLargeError` or `plan_cut`; (b, apply), (d), (f, without merge) and (h, apply) the run reached the mergeable wait; (e) and (f, with merge) `fix_repo() got an unexpected keyword argument 'merge'`; (g) argparse's `unrecognized arguments: --merge`; (h, dry run) the old closing line. The changed 4051 test failed with `SystemExit: 2` (`--merge` unknown). (j) and (k) failed with exit 1 for 2: two repos were processed and the third dropped without a word; (l) and (m), the controls, passed.

## After #3167, `after-fix-3167.txt`

The #3167 file with `test_fleet_ops_loud_failure_4051.py` whole, `test_path_constants_absolute.py` and `test_cwd_independence_4279.py`, unchanged but for line 150: 81 passed, 0 failed.

## After #3177, `after-fix.txt`

Both new files with `test_fleet_remove_claude_key.py` whole, `test_fleet_ops_loud_failure_4051.py` whole, `test_path_constants_absolute.py` and `test_cwd_independence_4279.py`: 108 passed, 0 failed (17 new, 91 existing).

## Audits and ruff

`audits.txt`: `test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`: 108 passed, 0 failed.

`ruff-after.txt`: the two tools, the 4051 file and the two new test files: all checks passed. The first run found 2 findings, both RUF100 on an unneeded `# noqa: E402` in the two new test files' tool imports; the comments were removed and the targeted tests rerun, `after-ruff-fix.txt`: 108 passed, 0 failed. `ruff-origin.txt`: origin/main's copies of the three existing files: all checks passed. The change adds no finding.

## Full unit suite

Run by the lander after rebasing the branch onto origin/main `9ec89d87`, in the worktree (`rootdir: /home/mcwiz/Projects/AssemblyZero-3167`), log `full-suite.txt`: 18071 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 39 warnings in 667.12s (0:11:07).
