# Implementation Report — Issues 3288, 4896, 4897, 4907

Batch D8, cut from origin/main `f8ce935f` on branch `3288-hook-block-proof`.

## 3288: the cascade-block test could not tell a block from a missing script

PR 4891 had already anchored the hook path to the test file (`_REPO_ROOT / ".claude" / "hooks" / ...`), so the relative-path half of the issue was settled on origin/main. What remained: `test_hook_blocks_cascade_output` asserted only `returncode == 2`, which CPython also returns when it cannot open the script.

- `tests/unit/test_cascade_hook_integration.py`: the block test now asserts `Path(_CASCADE_HOOK).is_file()` before running the hook, and judges the result with `_assert_hook_blocked`, which needs exit 2, no `can't open file` on stderr, and the hook's own `CASCADE DETECTED` banner on stderr (written by `cascade_action.format_block_message`).
- New `test_missing_script_is_not_read_as_a_block` runs the interpreter on a path in `tmp_path` that does not exist, checks that CPython really exits 2, and checks that `_assert_hook_blocked` rejects that result. Under the old assertion that result counted as a block.
- The four `subprocess.run` calls pass `check=False` explicitly, and the import block is sorted. These clear the file's PLW1510 and I001 findings.

## 4896: ten ruff findings in five unit test files

- `test_answer_key.py`: the `datetime` passed to `default_save_path` carries `tzinfo=UTC` (DTZ001); the date in the file name is unchanged.
- `test_arc_doc_sync.py`: the unused `noqa: E402` is gone (RUF100), the quoted annotation is unquoted (UP037), `timezone.utc` is `UTC` and the now-unused `timezone` import is dropped (UP017). The helper `_issue_updated_at` had no caller and dropped its `env` argument, so it was removed along with its RUF034 line.
- `test_issue_161.py`: the import block is sorted (I001).
- `test_validate_mechanical.py`: the three unused unpacked names take a leading underscore (RUF059), and `OBSERVED` is a tuple, not a list (RUF012).
- No `noqa` was added. The five files plus `test_roll_blocker_preflight.py` pass `ruff check` with no findings.

## 4897: three active LLDs did not match the template

- `LLD-190.md` was a mock draft (`# Mock Issue Title`). An identical copy sits at `docs/lld/done/LLD-190.md`, which this change leaves untouched. The active copy was removed with `git rm`, and its row was dropped from `docs/0003-file-inventory.md`.
- `LLD-825.md` and `LLD-1688.md` describe work that has shipped (issues 825 and 1688 are closed). The two LLDs were brought into the template shape rather than moved, because moving them would have meant writing under `docs/lld/done/`. Each gained a `## 3. Requirements` numbered list and a `### 10.1 Test Scenarios` table. Each new section restates what the document already said: for 825, Sections 2.2, 2.3 and 12; for 1688, the Unit list in its Section 10. An italic line in each section says it was added after implementation. No existing text was changed.
- `tests/unit/test_lld_parsing_chain.py`: `NONCONFORMING_LLDS` is now an empty dict and the comment above it records what happened. The import block is sorted.

## 4907: the dry run's own report blocked the tool's `--apply`

- `tools/modernize_dependencies.py`: the default report path stays where it was. `check_apply_preconditions` now passes over untracked status lines that are exactly `?? docs/reports/dep-modernization-*.json` (`_is_own_default_report`, which checks the path's parent, prefix and suffix, with no regex). The status call adds `--untracked-files=all`, so a report inside a new, untracked `docs/reports` shows up under its own name rather than as `docs/`. A staged or modified report, a report-shaped file anywhere else, and every other path still refuse, each line named. The docstring states the choice. The default name's parts are module constants (`REPORT_DIR`, `REPORT_PREFIX`, `REPORT_SUFFIX`), which `_save_report` now uses too.
- `tests/unit/tools/test_modernize_dependencies_safety_3200.py`: new class `TestDryRunReportDoesNotBlockApply4907`, using real git in `tmp_path` and the file's stand-in `poetry`.

## Audits and version

`tools/` changed, so the three audit tests were run: `test_fail_open_audit.py`, `test_gate_registry.py` and `test_audit_gate_hygiene_4248.py`. No `assemblyzero/` code changed. The tool is not part of the distributable package's behaviour, so the version stays at 0.1.0.
