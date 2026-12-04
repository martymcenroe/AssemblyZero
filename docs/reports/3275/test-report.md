# Test report: verdict-analyzer write gates (issues 3275, 3276, 3277)

## New tests

`tests/unit/test_verdict_analyzer_cli_3275.py`, 8 tests. Each seeds a real SQLite database in tmp_path through `VerdictDatabase` with one verdict holding three `security` blocking issues, which yields one `add_section` recommendation against a template that has no Security Considerations section. Seven run `tools/verdict-analyzer.py` as a real child process with its working directory in tmp_path, HOME set to tmp_path and no alert sender or AWS keys in its environment, so no alert can leave the test. The traversal test calls `main()` in process so that the `operator_alerts` fixture records its one alert.

- 3275 and 3276: `recommend <template> --apply` exits 0, prints `Applied changes to:`, leaves the template as the original plus the recommendation, and leaves the original in `template.md.bak`.
- 3276: `recommend <template>` with no flag exits 0, prints the recommendation and `pass --apply to write`, and leaves the template unchanged with no backup.
- 3276, 2 tests: `--apply --dry-run` and `--apply --no-dry-run` each exit 2 with `unrecognized arguments` and leave the template unchanged.
- 3275: `--apply` on a template outside the working directory exits 1, prints `Path traversal detected` and no recommendation, writes neither the template nor a backup, and alerts once with that cause.
- 3277: `clear` with no flag exits 0, prints `Verdicts: 1` and `Blocking issues: 3`, and the database still holds 1 verdict and 3 issues.
- 3277: `clear --apply` exits 0, prints `Database cleared.`, leaves 0 verdicts and 0 issues, and the same database accepts a new verdict afterwards (the schema survived).
- 3277: `clear` on a database path that does not exist exits 0 and creates neither the file nor its folder.

## Fails without the change

`tools/verdict-analyzer.py` and `tools/verdict_analyzer/database.py` were stashed by name, which restored their origin/main versions, and the new file was run: 8 failed, 0 passed. The `clear` tests failed on `AttributeError: 'VerdictDatabase' object has no attribute 'clear_all'`. The stash was then applied, its diff against the working tree checked empty, and dropped.

## Targeted runs on the branch

- The new file, `test_reporting_tools_loud_failure_4128.py`, `test_verdict_analyzer_database.py` and `test_verdict_analyzer_template_updater.py`: 120 passed.
- The new file, `test_reporting_tools_loud_failure_4128.py`, `test_fail_open_audit.py`, `test_gate_registry.py` and `test_audit_gate_hygiene_4248.py`: 150 passed.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`: 16886 passed, 66 skipped, 7 deselected, 15 xfailed, 0 failed, in 529 seconds.

## Lint

`ruff check` on the 3 touched Python files gives no findings, the same as the two code files on origin/main.
