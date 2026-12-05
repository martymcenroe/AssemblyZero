# Implementation report: batch D56 (#3108, #3110)

Worktree `../AssemblyZero-3108`, branch `3108-d56-permissions-apply-unclear-held`, cut from origin/main `44c5a4ef`.

## #3108: the permissions tool previews by default and writes only with `--apply`

`tools/assemblyzero-permissions.py`:
- `main` now holds `--dry-run`/`-n` and a new `--apply` in one mutually exclusive group. After parsing, `--apply` with `--audit` or `--quick-check` is a `parser.error` (exit 2), then `dry_run = not args.apply`, and the four calls that took `dry_run=args.dry_run` (`--clean`, both `--merge-up` steps, `--repair`) take `dry_run=dry_run`. A run with no flag now writes nothing.
- `--restore` keeps its missing-backup check first; without `--apply` it prints `Would restore <file> from <backup>` and copies nothing; with `--apply` it copies as before.
- Every preview ends with one line naming `--apply`: `repair_settings`' summary (it said `Run without --dry-run to apply repairs.`), `clean_project`'s dry-run branch, `merge_up`'s dry-run branch and `--restore`.
- `quick_check`'s `Consider:` line says the suggested `--clean` previews and `--apply` writes.
- The module docstring, which is also the `--help` epilog, gains a Modes line saying `--clean`, `--merge-up`, `--restore` and `--repair` preview unless `--apply` is given, and its usage lines give a preview line and an `--apply` line for each command meant to write.

Text:
- `docs/skills/0620c-sync-permissions-cli.md`: every command meant to write gains `--apply` (the clean-all example, the clean, merge-up, restore and repair examples, and the troubleshooting commands); the usage block shows `[--dry-run | --apply]` and an `--apply` line; the `--dry-run` commands are unchanged.
- `docs/skills/0620p-sync-permissions-prompt.md`: step 4 names `--clean --all-projects --apply`.
- `.claude/templates/commands/cleanup.md.template`: the permission suggestion says the command previews the clean and `--apply` writes it. The quick-check line the generate tests pin is untouched.

## #3110: merge-up never promotes a permission it cannot classify

`merge_up` puts a permission that is neither a session vend nor a pattern `is_reusable_pattern` recognises into a new `held_unclear` list instead of `to_merge_allow`, so it is never written to master or copied to the Projects-level file; "unclear" now means keep-local in `merge_up` as it already did in `audit_project`. The report gains `### Not merged, unclassified (promote by hand): N` after the skipped vends, listing every entry in full as `  [project] permission`, or `  (none)`; a permission held from one project is not listed again for another, as `to_merge_allow` already did for merged ones. Every return dict gains `held_unclear`. The `Would merge` count and the `+N allow patterns merged` line now count only what is merged, and when only unclassified entries are new the run reports nothing to merge and writes nothing. The docstring says the rest is listed, not merged, and `0620c` says the same under the locked steps.

## Departures from the order and the issues

1. `--apply`, not the `--execute` flag with a typed confirmation that #3108 calls the closer fit: the law's Destructive Scripts rule gives `--execute` and the typed phrase only to a script whose source holds a command from the banned table, and this tool's source holds none (`shutil.copy` and `Path.unlink` are Python calls).
2. `--dry-run`/`-n` stays as an accepted spelling of the default, mutually exclusive with `--apply`, so every documented and installed command stays valid.
3. `--restore` also previews without `--apply`, though #3108 does not name it: it overwrites a project's file. Its missing-backup error still comes first.
4. `--apply` with `--audit` or `--quick-check` is refused with exit 2: those modes write nothing, and a flag that does nothing is not taken silently.
5. The unclassified list is printed in full, one line per entry, with no truncation, since it exists to be promoted from.
6. Entries an earlier run already promoted into master are neither removed nor counted: #3110 leaves that count not established, and answering it needs the real master file, which this change never reads.
7. The installed `/sync-permissions` skill outside this repository is not edited; its confirmed `--clean` and `--merge-up` steps run with no flag and now only preview until a follow-up issue gives them `--apply`.
8. Test (j) also asserts argparse's mutual-exclusion message, so it fails on the untouched code (`unrecognized arguments: --apply`); the order expected it to pass there.
9. Three checks beyond the order's list: a 90-character unclassified entry printed whole in test (e), test (f2) (only unclassified entries new: nothing written, nothing to merge) and test (f3) (no unclassified entry: `(none)`).
10. `wiki/Tools-Reference.md` (55 `--merge-up --all-projects`, 58 `--repair --all-projects`) is outside the order's files and is not changed; those two commands now only preview.

No change to `audit_project`, `is_reusable_pattern`, `is_session_vend`, the locked-step order, the backup's file name (see #3109) or the functions' own `dry_run=True` defaults. No version bump (0.1.0).
