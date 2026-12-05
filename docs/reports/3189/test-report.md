# Test report: batch D52 (issues 3189, 3190, 3192)

Every new test calls the real tool: its functions directly, or the script as
a real child process (`sys.executable`, the script path) over verdict files
written to pytest's `tmp_path`. Nothing is patched; no model, no live GitHub.
Logs are kept in the batch's scratch folder (`data/scratch-2026-12-04-d52/` in
the primary checkout).

Full unit suite: 17813 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed in 822.59s, exit 0 (`full-suite.txt`, rootdir the worktree, run by the lander after rebasing onto origin/main `65688c31`)

## New test file, run against the untouched code

`tests/unit/test_mine_verdict_patterns_3189_3190_3192.py`, 7 tests.
`tests-before.txt`: 6 failed, 1 passed. The one that passes before the change
is the guard designed to (test d). Each failure, from the log:

- (a) `AttributeError: module 'tools.mine_verdict_patterns' has no attribute 'UNCATEGORIZED_DESCRIPTION'`.
- (b) the bucket's description was `- [ ] Walrus...ample wording`, the last
  member's text, not `Blocking issues no classifier matched`.
- (c) `assert not out.exists()`: `--dry-run --output r.md` wrote `r.md`.
- (e) the docstring line was `--dry-run            Print report without writing files`.
- (f) `vague_assertions is under ['Candidates for new Ponder rules', 'Requires human judgment (not auto-fixable)']`.
- (g) `- **low_coverage** (2x):` was in the Candidates section: the double
  print, observed on the untouched code.

## The tests

Issue 3189:
- (a) `classify_issue` on two different neutral texts returns
  `[("uncategorized", UNCATEGORIZED_DESCRIPTION)]` for both; the constant is
  `Blocking issues no classifier matched` and holds neither text.
- (b) `mine_patterns` over two BLOCK verdicts with different neutral issues
  gives an `uncategorized` pattern of 2 whose description is the constant and
  whose examples hold both texts; `format_report`'s only Description line is
  `**Description:** Blocking issues no classifier matched`.

Issue 3190:
- (c) child process `--lineage-dir <lineage> --dry-run --output <tmp>/r.md`:
  exit 0, no `r.md`, stdout holds `# Verdict Pattern Mining Report` and
  `Dry run: report not written to <path>`.
- (d) guard: the same without `--dry-run` writes `r.md` holding the report
  heading (passes before and after).
- (e) the module docstring's `--dry-run` line and the child process's
  `--help` line for `--dry-run` (environment `COLUMNS=200`) both contain
  `write no file`. The help line did not wrap, so no shorter phrase was
  needed.

Issue 3192:
- (f) `format_report([], patterns)` with four patterns whose rules are
  `_suggest_ponder_rule` of `section_heading_format`, `invalid_paths`,
  `vague_assertions`, and `None`: the text after `## Recommendations`, split on
  `"\n### "` (string split, no regular expression), puts each
  `- **<category>**` line in exactly one subsection, the right one, and the
  rule-less pattern in none.
- (g) child process over two BLOCK verdicts at 60% and 80% coverage with
  neutral issues: `- **low_coverage** (2x):` appears once in the
  Recommendations part, under `Requires human judgment (not auto-fixable)`,
  and not under `Candidates for new Ponder rules`.

## After each fix

- `tests-after-3189.txt` (new file and `test_mine_verdict_patterns.py`): 17
  passed, 4 failed, the four being the 3190 and 3192 tests.
- `tests-after-3190.txt` (adding `test_mine_low_coverage_3193.py`): 22
  passed, 2 failed, the two 3192 tests.
- `tests-after.txt`: 28 passed, 0 failed: the 7 new tests, the 14 in
  `tests/unit/test_mine_verdict_patterns.py`, the 3 in
  `tests/unit/test_mine_low_coverage_3193.py` and the 4 in
  `tests/unit/test_analytics_tools_loud_failure_4033.py::TestMineVerdictPatterns4080`,
  all existing tests unchanged.

## Audits and lint

- `audit-tests.txt`: `tests/unit/test_fail_open_audit.py`,
  `tests/unit/test_gate_registry.py` and
  `tests/unit/test_audit_gate_hygiene_4248.py`, 108 passed, 0 failed. The
  change adds no `except` and no `error_message` site; no baseline was edited.
- `ruff check` on `tools/mine_verdict_patterns.py` and the new test file: all
  checks passed. origin/main's copy of the tool (written by `>` redirect to
  the scratch folder): all checks passed. The change adds no finding.
- The tool's `re.search` calls are the same seven as on origin/main; the
  change adds no regular expression.
