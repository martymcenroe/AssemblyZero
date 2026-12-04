# Implementation report: batch D45 (issues 3134, 3136, 3137; serves 3135)

Base: origin/main 2ac0e9d5. Worktree `../AssemblyZero-3134`, branch
`3134-d45-batch-hook-tools-stage-named-paths-dry-run-default-verify-global-refuse-deploy`.
The three tools' files were unchanged between the order's base (a56a961c)
and 2ac0e9d5, so every line number in the order held.

Full unit suite: 17715 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed (994.08s), on the branch rebased onto origin/main 199d6f34, rootdir the worktree (`full-suite.txt`)

## Commits (one per step, in the order's sequence)

1. `81d4d20e` step 1, issue 3134: named-path staging in the three tools, its
   test file and these two reports.
2. `393743b2` step 2, issue 3137: `refuse_deprecated` at the script entry and
   the dry run that returns before the clone, with its test file.
3. `5533e23b` step 3, issue 3136: `verify_global_security_hooks`, the shared
   walk, the PR-body line, the test 289 setup edit, with its test file.
4. `e6cf7c0c` step 4, serves issue 3135: `--execute` with the typed phrase in
   the three tools, with its test file.
5. `4f22fcdb` step 5: the ruff findings the batch added, removed.
6. The commit holding this correction of the two reports.

## Issue 3134: stage the named paths only

All three tools (`tools/batch_cleanup_quality_hooks.py`,
`tools/batch_cleanup_security_hooks.py`, `tools/batch_deploy_hooks.py`) gain
`stage_changed_paths(repo_path, relpaths)`. It stages exactly the paths the
tool changed with `git add -A -- <path> ...`, so a deleted file is staged as a
deletion, and leaves out any path that is neither on disk nor listed by
`git ls-files -- <path>` (a hook file that was never tracked and has been
deleted), because `git add -A --` refuses such a path.

- Quality and security: `.claude/hooks/<name>` for each removed hook, plus
  `.claude/settings.json` when `clean_settings_json` changed it.
- Deploy: `.claude/hooks/<name>` for each of `HOOK_FILES`, plus
  `.claude/settings.json`.

The old `git status --porcelain` guard is replaced by `has_staged_changes`,
which runs `git diff --cached --quiet -- <staged paths>` (exit 1: changes;
exit 0: none; anything else raises). The `SKIP (no changes after cleanup)`
branch now fires when the named paths changed nothing, whatever else is
dirty, and keeps its checkout of the default branch and `git branch -d`.

The commit is `git commit -m <msg> -- <staged paths>` in all three tools, so
work another session had already staged stays staged and out of the commit.
The empty `.claude/hooks` and `.claude` directories removed by `rmdir` need no
staging.

## Issue 3137: the deprecated deploy tool refuses; its dry run does not clone

- `refuse_deprecated()` prints
  `ERROR: batch_deploy_hooks.py is DEPRECATED (#872); use batch_cleanup_security_hooks.py`
  to stderr and returns 1. The `__main__` guard is
  `sys.exit(refuse_deprecated())`. `main` stays callable: the refusal is at
  the script entry, not the first statement of `main`, because the existing
  tests at `tests/unit/test_hooks_usage_loud_failure_4022.py` 292 and 303
  drive `main(["--repo", "RepoA"])`, and a `main` that refused first would
  pass them by accident while no longer testing what they name.
- `deploy_to_repo` with `dry_run` true locates the repository the way
  `ensure_cloned` does (the same roots and `locate_repo`); when it is not
  cloned it returns `WOULD DEPLOY (not cloned; a dry run does not clone)`
  without calling `ensure_cloned`. A cloned repository keeps the old flow;
  `ensure_cloned` is unchanged.
- The docstring says the script refuses; the old usage lines are gone.
- The hardcoded-path item was already met: `generate_settings_json` writes
  `$CLAUDE_PROJECT_DIR` paths; a test pins that `/c/Users` is absent.

## Issue 3136: verify the global hooks before deleting

`verify_global_security_hooks(claude_home=None)` in
`tools/batch_cleanup_security_hooks.py` reads the home from its argument, the
module override `CLAUDE_HOME`, or `Path.home() / ".claude"`. It checks that
`settings.json` can be read and parses (`json.JSONDecodeError`, `OSError`),
that a `hooks.PreToolUse[*].hooks[*].command` names each of
`HOOK_FILES_TO_REMOVE`, and that `hooks/<name>` is a file. The walk and the
filename match are one helper, `_walk_pre_tool_use`, which
`clean_settings_json` now also calls (departure 4). It collects every
failure, prints one `ERROR:` line to stderr, alerts the operator and raises
`RuntimeError` naming each failed check.

`main` calls it once, after the banner and before the repository list, dry
runs included; on a raise it returns 1 and no repository is touched. A direct
caller of `cleanup_repo` bypasses the check. The generated PR body's test-plan
line now reads `- [ ] Global registration was verified by the tool before
removal (see the run's output)`.

On a machine where the global registration is missing (the issue's comment
reports this for the machine it checked) the tool now refuses. Reconciling
`~/.claude/` is the operator's step; no agent writes it. That deferred scope
needs its own follow-up issue, filed by the lander before issue 3136 is
closed (law rule 47); no builder filed it.

## Issue 3135 (served, stays open): dry run by default in the three batch tools

Each `main` takes `--execute` (store_true) and keeps `--dry-run` as an
accepted alias that changes nothing, the two in a mutually exclusive group;
`dry_run = not args.execute`. The banner prints
`DRY RUN (default; pass --execute to make changes)` or `EXECUTE`. With
`--execute`, `main` calls `_gate.require_confirmation(OPERATION, args.owner)`
once, after the banner (in the security tool also after the global check) and
before the repository loop; a wrong phrase or end of input exits 2 from the
gate. `OPERATION` is `clean-quality-hooks`, `clean-security-hooks` and
`deploy-hooks`; the phrase is `approve forbidden <OPERATION> for <owner>`.

`--execute` rather than the issue's `--apply`: the law's "Destructive
Scripts" section requires `--execute` and the typed phrase for a script whose
source holds a banned command, and all three run `git checkout`. No `--apply`
was added. `backfill_telemetry.py`, `assemblyzero-permissions.py` and the AST
classifier are other open issues and are not touched.

## Departures from the order

Each is marked with what exists.

1. Built (`81d4d20e`). Test (e) of 3134 keeps the hook file on disk but untracked, not absent.
   With the hook files absent, `cleanup_repo` returns
   `SKIP (no quality hooks found)` before the staging guard, so the test
   could not fail on the old code. An untracked hook file is "absent" from git:
   deleting it changes nothing the tool names, which is the case the guard
   must see.
2. Built (`81d4d20e`). `.claude/settings.json` is staged when `clean_settings_json` returned True
   (the tool changed it), not "when it existed before the run". An untracked
   `settings.json` the tool did not change would otherwise be added to the
   commit.
3. Built (`81d4d20e`). The commit names the staged paths (`git commit -m <msg> -- <paths>`) and
   the guard tests the staged diff at those paths only
   (`git diff --cached --quiet -- <paths>`). The order's guard
   (`git diff --cached --quiet`) and a plain `git commit` would still sweep
   work another session had already staged; a test
   (`test_prestaged_unrelated_work_is_not_committed`) fails on the old code
   and would fail with the order's version.
4. Built (`5533e23b`). The order asked for the PreToolUse walk to be reused,
   not written twice, and also listed `clean_settings_json` as unchanged. The
   coordinator's reversible default: add the walk as a helper the new check
   uses, and have `clean_settings_json` call it only if every existing test
   of `clean_settings_json` then passed unchanged. They did (it has no direct
   test; the security-tool tests in `test_hooks_usage_loud_failure_4022.py`,
   `test_projects_roots_conversion_4774.py` and the 3134 file drive it
   through `cleanup_repo`, and all passed unchanged), so `clean_settings_json`
   now calls `_walk_pre_tool_use`, with the same behaviour. One helper, not
   the two this report first planned.
5. Built (`5533e23b`). One existing test edited in setup only:
   `tests/unit/test_hooks_usage_loud_failure_4022.py`
   `test_security_289_step_failure_stops_batch_stderr_and_alerts` now points
   `security_cleanup.CLAUDE_HOME` at a valid fake home in `tmp_path`; no
   assertion changed. The test gains the `tmp_path` fixture for it.
6. Built (`393743b2`). The refusal of the deprecated deploy tool is at the script entry
   (`refuse_deprecated`), not the first statement of `main`, as the order's
   default says (the issue's own wording was "the first statement of main").
7. Built (`5533e23b`). A global `settings.json` that parses but is not the
   expected shape (for example a JSON list, so the walk raises
   `AttributeError` or `TypeError`) is reported as a failed check naming the
   file, not left to crash `main`. The order listed only "missing or
   unparseable".
8. Built (`4f22fcdb`). The ruff step changed the 3134 helper
   `stage_changed_paths` in all three tools: its two branches are one
   condition (SIM114); the `git ls-files` read still runs only for a path not
   on disk. The new tests dropped ten unused `E402` markers, the 3134 test's
   repo makers take a module constant as their default (B006), and the 3137
   child-process run says `check=False` (PLW1510).
9. Between `5533e23b` and `e6cf7c0c` one case was red:
   `test_main_with_failing_home_returns_1_and_touches_nothing[execute]` in
   the 3136 file passes `--execute`, which step 4 adds. It passes from
   `e6cf7c0c` on.

## Not built

The flag inversion in `backfill_telemetry.py` and
`assemblyzero-permissions.py`; the AST classifier; an `--apply` flag; a new
gate module; a guard inside `cleanup_repo` for the global check; any change
to `ensure_cloned`, `list_repos` or `HOOK_FILES_TO_REMOVE`; reconciling
`~/.claude/`; a repair (rather than refusal) of the deploy tool. No version
bump (not a distributable package).
