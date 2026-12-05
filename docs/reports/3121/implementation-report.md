# Implementation report: batch D58 (#3121, #3122)

Worktree `../AssemblyZero-3121`, branch `3121-d58-audit-output-and-schedule-root`, cut from origin/main `488d97d8`.

## #3121: two fleet audits document and default their TSV under `data/`

`tools/audit_tracked_log_writers.py` and `tools/audit_fleet_rulesets.py`:
- The usage examples said `--output /tmp/writers.tsv` and `--output /tmp/rulesets.tsv`; they now say `--output data/scratch-YYYY-MM-DD-writers/writers.tsv` and `--output data/scratch-YYYY-MM-DD-rulesets/rulesets.tsv`. The tracked-writers docstring's `Run from the AssemblyZero checkout root.` is what puts the relative example in the checkout's `data/`.
- The `DEFAULT_OUTPUT` constants (a bare file name, so the TSV landed in whatever directory the tool was started from) are removed. In their place `default_output()` returns `<the tool's own checkout>/data/scratch-<today>-tracked-log-writers/audit_tracked_log_writers_results.tsv` and `<checkout>/data/scratch-<today>-fleet-rulesets/audit_fleet_rulesets_results.tsv`, reading `REPO_ROOT` / `_REPO_ROOT` when called. `data/` is gitignored.
- `--output` defaults to `None`, and its help names the default's pattern in words. Inside the existing `try`, `main` resolves `output = args.output or default_output()`, creates its parent folder, writes there and prints that path. An output that cannot be written still exits 1 with one alert.
- The sweep: `git grep -n -F "/tmp" origin/main -- tools` found these two usage lines and two lines that do not write there (`tools/agy_exit_probe.py` 212, a prefix test on a path it reads; `tools/dependabot_review.py` 402, a comment). After the change no file under `tools/` contains `--output /tmp`, and test (b) keeps it so.

## #3122: the audit-schedule gate takes `--root` and compares its matrix with the index's links

`tools/audit_schedule_check.py`:
- `main(argv=None)` parses one option, `--root` (`type=Path`, default the working directory when `main` is called); `main(None)` parses an empty list, never `sys.argv`, and the `__main__` block passes `sys.argv[1:]`. `docs/` is read under the root, and the missing-`docs/` cause names the root (`docs/ directory missing in <root>`). The index and `audits_dir` follow, since `detect_audit_index` already takes `docs_dir`.
- `parse_frequency_matrix`'s section find, row parse and number pattern move unchanged into a module helper, `_matrix_rows`, which yields `(lower-cased label, [numbers])` for every parsed row. `parse_frequency_matrix` keeps its frequency filter and its exact return.
- New `matrix_audit_numbers(content)`: every number from every parsed row, whatever its frequency (the header row yields none). New `linked_audit_numbers(content, index_number)`: every Markdown link target in the index (the text between `](` and the next `)`) that holds no `/`, ends `.md` and whose part before its first `-` is all digits, without the index's own number; string methods only, no new regular expression.
- After the empty-matrix exit and before any audit file is read, the matrix's numbers, mapped through `to_project_number`, are compared with the linked numbers. When they differ, `main` prints `ERROR:` to stderr naming the index file, both counts and the numbers on each side only, alerts once (`where="tools/audit_schedule_check.py:main"`, consequence `schedule check did not run; exited 1`) and returns 1. When they agree it prints `  Matrix audits: N (all linked from the index)`.
- The live `docs/audits/0800-audit-index.md` agrees: 41 numbers in its matrix and 41 linked (test (k)).
- Requirement 1 (the three "skipping" exits return nonzero) was met before this batch by PR #4849 and is not rebuilt.

## Departures from the order and the issues

1. #3121, default 1: the default output is `<the tool's own checkout>/data/scratch-<today>-<topic>/<the old file name>`, a dated folder computed when `default_output()` is called; the `DEFAULT_OUTPUT` constants are removed (nothing else read them).
2. Today's date is taken as `datetime.now(UTC).astimezone().date()`, the idiom `assemblyzero/core/alert.py` uses, not the order's `date.today()`: the same local date, and ruff's DTZ011 adds no finding (the two new test files use the same).
3. #3121, default 2: the output's parent folder is created for any `--output`, an explicit one included, so the documented example works on a fresh checkout; an output that cannot be written still exits 1 with one alert.
4. #3121, default 4: `tools/audit_fleet_auto_merge_readiness.py` (its line 74, the issue's 51) and `tools/audit_fleet_branch_protection.py` (75) keep their working-directory `--output` default; the lander files follow-up A for them.
5. #3121: the TSV goes in the tool's own checkout, never under the tracked-writers tool's `--root`, which may be another repository.
6. #3121: `.gitignore` line 30 (`audit_tracked_log_writers_results.tsv`) and the dated record `docs/audit-results/2026-05-12-tracked-log-writers-audit.md` line 58 still name the old working-directory file; both are outside the order's files and left as they are.
7. #3121: the issue's line 47 had moved to 53 at the tip, and the readiness tool's 51 to 74.
8. #3122, default 7: "the audit files the index references" is read as the audit numbers the index links to as files in its own folder (`<number>-<name>.md`), its own number excluded, compared as sets after mapping every matrix row's numbers (enforced or not) through `to_project_number`, so a five-digit index whose matrix says `0816` and links `10816-...md` agrees.
9. #3122, default 8: a disagreement is exit 1, `ERROR:` on stderr, one alert worded as "did not run", checked before any audit file is read. `tests/unit/test_remaining_audits_loud_failure_4650.py`'s `_SAMPLE_INDEX` gains one line, `- [0816 - Sample](0816-audit-sample.md)`, directly under its table, so its 289 and 348 tests still reach the failures they pin.
10. #3122: `--root` is made absolute (`Path.absolute()`, no symlink resolution) before use, so the missing-`docs/` cause names an absolute path when a relative root is given.
11. #3122: a row whose frequency label is not recognised is still skipped by `parse_frequency_matrix` while the link check agrees; the lander files follow-up B for it.
12. #3122: requirement 1 was already met by PR #4849 (`1f32e1fa`): the three exits print `ERROR:`, alert and return 1.
13. #3122: the issue's lines had moved at the tip (246-265 to 267-314, 74-78 to 80-85, 96-99 to 95-107).
14. Tests: test (e) asserts exit 0 as well as the TSV's place (reading `main` showed a repository with no rulesets returns 0); the new #3121 file loads the tracked-writers tool by file path as the 4666 file does, under its own module name (`tool_audit_tracked_log_writers_3121`), so it does not replace that file's module entry.

No change to either fleet tool's audit logic or exit-code rules, the frequency filter, `check_audit_schedule`, `get_latest_audit_date` or the index document. No version bump (0.1.0).
