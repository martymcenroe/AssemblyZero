# Implementation report: verdict-analyzer write gates (issues 3275, 3276, 3277)

Code changed in `tools/verdict-analyzer.py` and `tools/verdict_analyzer/database.py`. Nothing under `assemblyzero/` changed. `tools/verdict_analyzer/template_updater.py` was read and left alone: `validate_template_path` and `atomic_write_template` needed no change. Runbook 0910 and the wiki page "How the AssemblyZero Learns" named the removed `--no-dry-run` flag and the ungated `clear`; both now give the new commands.

## 3275: the path guard gets its base directory

`cmd_recommend` called `validate_template_path(template_path)`, and the function takes `(filepath, base_dir)`, so every write raised `TypeError` after the report was printed.

- The call is now `validate_template_path(template_path, Path.cwd())`: the template must lie under the directory the command runs in. The boundary is explicit and is not derived from the template path, as the issue asks.
- The check runs as soon as the template is found to exist and `--apply` is given, before the recommendations are computed and printed. A refused path prints `ERROR: verdict-analyzer failed: ValueError: Path traversal detected: ...`, alerts the operator once and exits 1, with no report and nothing written.

## 3276: `--apply` alone writes

- `--dry-run` (which defaulted to `True`) and `--no-dry-run` are deleted. `--apply` writes; without it the command previews and prints `(dry run - no changes made; pass --apply to write the template)`.
- Passing either removed flag is now an argparse error (exit 2, `unrecognized arguments`), not a silent no-op.
- The `--apply` help says it writes and that the template must lie under the current directory.

## 3277: `clear` is gated

- Found while reading `database.py`, as the issue asked: `VerdictDatabase` has never had a `clear_all` method (`git log -S "def clear_all"` finds it only in a lineage document). So `clear` on origin/main wiped nothing: it raised `AttributeError`, alerted and exited 1. The ungated call was still there to wipe the database once the method existed.
- `VerdictDatabase.clear_all` now deletes every row from `blocking_issues` and then from `verdicts` and commits. It deletes rows and keeps the schema and `schema_version`; `blocking_issues` is emptied by its own statement so orphaned rows in an older database go too.
- `clear` takes `--apply`. Without it, it prints the database path, `Verdicts: N` and `Blocking issues: N` from `get_stats()`, then `(dry run - nothing deleted; pass --apply to delete these rows)`, and exits 0. With `--apply` it prints the same counts, deletes the rows and prints `Database cleared.`
- When the database file does not exist, `clear` says `No database at <path>; nothing to clear.` and exits 0 without creating it (opening `VerdictDatabase` creates the file and its folder).
- Law rule 16 calls for `--apply` here: the script runs no banned command, so neither `--execute` nor the typed confirmation phrase applies. The typed phrase the issue offered as optional was not added.

## Left as found

- `cmd_recommend` writes only `add_section` recommendations; `add_checklist_item` ones are printed but not written. That is the existing design and none of the three issues asks to change it.
- `docs/audits/0853-fleet-mutation-flag-audit-2026-05-23.md` marked this file conformant; it is a dated audit record and was not edited.
