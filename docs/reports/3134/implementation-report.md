# Implementation report: batch D45 (issues 3134, 3136, 3137; serves 3135)

Base: origin/main 2ac0e9d5. Worktree `../AssemblyZero-3134`, branch
`3134-d45-batch-hook-tools-stage-named-paths-dry-run-default-verify-global-refuse-deploy`.
The three tools' files were unchanged between the order's base (a56a961c)
and 2ac0e9d5, so every line number in the order held.

Full unit suite: SUITE_PENDING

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
`settings.json` exists and parses as a JSON object, that a
`hooks.PreToolUse[*].hooks[*].command` names each of `HOOK_FILES_TO_REMOVE`
(the same walk and filename match `clean_settings_json` uses, shared through
two small helpers), and that `hooks/<name>` is a file. It collects every
failure, prints one `ERROR:` line to stderr, alerts the operator and raises
`RuntimeError` naming each failed check.

`main` calls it once, after the banner and before the repository list, dry
runs included; on a raise it returns 1 and no repository is touched. A direct
caller of `cleanup_repo` bypasses the check. The generated PR body's test-plan
line now reads `- [ ] Global registration was verified by the tool before
removal (see the run's output)`.

On a machine where the global registration is missing (the issue's comment
reports this for the machine it checked) the tool now refuses. Reconciling
`~/.claude/` is the operator's step; no agent writes it.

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

1. Test (e) of 3134 keeps the hook file on disk but untracked, not absent.
   With the hook files absent, `cleanup_repo` returns
   `SKIP (no quality hooks found)` before the staging guard, so the test
   could not fail on the old code. An untracked hook file is "absent" from git:
   deleting it changes nothing the tool names, which is the case the guard
   must see.
2. `.claude/settings.json` is staged when `clean_settings_json` returned True
   (the tool changed it), not "when it existed before the run". An untracked
   `settings.json` the tool did not change would otherwise be added to the
   commit.
3. The commit names the staged paths (`git commit -m <msg> -- <paths>`) and
   the guard tests the staged diff at those paths only
   (`git diff --cached --quiet -- <paths>`). The order's guard
   (`git diff --cached --quiet`) and a plain `git commit` would still sweep
   work another session had already staged; a test
   (`test_prestaged_unrelated_work_is_not_committed`) fails on the old code
   and would fail with the order's version.
4. `clean_settings_json` in the security tool is refactored, behaviour
   unchanged, to share its PreToolUse walk and filename match with
   `verify_global_security_hooks` (the order asked for the walk to be
   reused, not written twice, and also listed `clean_settings_json` as not
   changed; sharing the walk needs the extraction).
5. One existing test edited in setup only:
   `tests/unit/test_hooks_usage_loud_failure_4022.py`
   `test_security_289_step_failure_stops_batch_stderr_and_alerts` now points
   `security_cleanup.CLAUDE_HOME` at a valid fake home in `tmp_path`; no
   assertion changed.
6. The refusal of the deprecated deploy tool is at the script entry
   (`refuse_deprecated`), not the first statement of `main`, as the order's
   default says (the issue's own wording was "the first statement of main").

## Not built

The flag inversion in `backfill_telemetry.py` and
`assemblyzero-permissions.py`; the AST classifier; an `--apply` flag; a new
gate module; a guard inside `cleanup_repo` for the global check; any change
to `ensure_cloned`, `list_repos` or `HOOK_FILES_TO_REMOVE`; reconciling
`~/.claude/`; a repair (rather than refusal) of the deploy tool. No version
bump (not a distributable package).
