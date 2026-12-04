# Implementation Report: Working-Directory Independence for Unit Tests

Issue addressed: `#4279`.

## Summary of Changes

Audited all 13 unit test files named in `#4279` plus ran the full `tests/unit/` tier from an empty directory outside the checkout, locating every cwd-dependent failure, silent skip, and silent no-op:

1. **Five of the 13 named files read repository files relative to the working directory:**
   - `tests/unit/test_inventory_node.py`: resolved `tests/fixtures/mock_repo/docs/0003-file-inventory.md` via `Path(__file__).resolve().parents[2]` (previously skipped outside checkout).
   - `tests/unit/test_issue_248.py`: resolved `docs/skills/0702c-LLD-Review-Prompt.md` via `Path(__file__).resolve().parents[2]` in both `test_open_questions_prompt_file` and `test_070` (fixing both the cwd skip and `test_070`'s incorrect `.parent.parent` depth).
   - `tests/unit/test_load_lld.py`: resolved `tests/fixtures/lld_tracking/spec_whitespace.md` and `docs/standards/0701-implementation-spec-template.md` via `Path(__file__).resolve().parents[2]` and asserted template existence (previously silently no-oped outside checkout).
   - `tests/unit/test_review_structured_output.py`: resolved `assemblyzero/workflows/requirements/nodes/review.py` via `Path(__file__).resolve().parents[2]` (previously skipped 2 tests outside checkout).
   - `tests/unit/test_wave1_token_savings.py`: resolved `docs/skills/0702c-LLD-Review-Prompt.md` and `docs/skills/0706c-Test-Plan-Review-Prompt.md` via `Path(__file__).resolve().parents[2]` (previously skipped 3 tests outside checkout).
   - The remaining 8 named files (`test_audit_tracked_log_writers.py`, `test_implement_code_routing.py`, `test_orchestrator_artifacts.py`, `test_orchestrator_repo_targeting.py`, `test_path_constants_absolute.py`, `test_requirements_audit.py`, `test_spelunking/test_extractors.py`, `test_spelunking/test_verifiers.py`) only construct/assert relative `Path` values or pass them with `tmp_path`/`assemblyzero_root` and do not read from `cwd`.

2. **Five additional cwd-sensitive files surfaced by running the full unit tier from an empty outside directory (T2):**
   - `tests/unit/test_cascade_hook_integration.py`: resolved `CLAUDE.md` and `.claude/hooks/post_output_cascade_check.py` via `Path(__file__).resolve().parents[2]` (fixed 7 failures outside checkout).
   - `tests/unit/test_generate_spec_loud_failure.py`: passed `assemblyzero_root=str(Path(__file__).resolve().parents[2])` in `test_425_a_drafter_that_cannot_be_built_halts` (fixed 1 failure outside checkout).
   - `tests/unit/test_speedrun_archive.py`: passed `cwd=str(synthetic_run["repo"])` to `git bundle verify` (fixed 1 failure outside checkout).
   - `tests/unit/test_review_spec_structured_output.py`: resolved `assemblyzero/workflows/implementation_spec/nodes/review_spec.py` via `Path(__file__).resolve().parents[2]` (fixed 3 silent skips outside checkout).
   - `tests/unit/test_lld_parsing_chain.py`: resolved `docs/lld/active/LLD-641.md` and `LLD-642.md` via `Path(__file__).resolve().parents[2]` (fixed 6 silent skips outside checkout).

3. **Regression test added:**
   - `tests/unit/test_cwd_independence_4279.py`: invokes pytest in a subprocess with `cwd=empty_outside_cwd` over all 18 files (the 13 named files plus the 5 T2-fixed files) and asserts exit 0 with zero skips.
