# Test report: batch D29 (#2947, #2966, #2967, #2956, #2972)

Run logs: `data/scratch-2026-12-04-d29/` in the primary checkout (not
committed).

## Before the fix (`01-new-tests-before-fix.txt`)

The five new files against untouched code: 20 failed, 10 passed.

- #2947 (a) passed before the fix: under `poetry run`, PATH resolves bare
  `python` to the same venv interpreter pytest runs under. (b) is the failing
  test, as the order provides: with an empty PATH the bare `python` child
  could not start (`FileNotFoundError: 'python'`). (c) is a guard and passed.
- #2966: (a), (d) and (e) failed (the ledger credited `S3, S4, S9`; the
  `scoped` local was assigned). (b) and (c) are guards and passed.
- #2967: both tests passed before any change. They are guards: the
  preflight handler already alerts and refuses.
- #2956: all four stage cases (a), both (b) cases and the four `ast` (c)
  cases failed (`transient` absent; the real retry node ran the impl stage
  three times). The (d) guard passed.
- #2972: (a), (b), (c), both (e) cases and (f) failed. (d) ahead-of-the-arc
  failed only on the new `report=` keyword (`TypeError`); its reuse is a
  guard. (d) second call and (g) passed.

## The seams each new test uses

- #2956: each stage is driven to its catch-all by a real exception from
  real code, nothing patched to raise: impl by the #2310 guard against a
  real git repo, lld by a malformed `config["stages"]`, spec by a `docs`
  that is a file, pr by a worktree path that does not exist.
- #2956 gap: the pr stage's non-fast-forward `CalledProcessError` half is
  not tested. The stage no longer pushes (the merge driver does, #3717), its
  only `check=True` git call is `rev-parse`, and
  `_reconcile_stale_remote_branch` runs git with `check=False`. A test would
  have to fake git's stderr, so the first draft's wrapped `run_command` case
  was removed. The "any other `CalledProcessError` stays unset" half runs
  real git in a directory that is not a repository.
- #2972: real git in `tmp_path` throughout, nothing patched.
- #2967: the provider is a stub whose `invoke` raises; no model is called.

## After the fix

- `after-2966.txt`: the #2966 file with `test_contract_fidelity.py`, 55 passed.
- `after-2967.txt`: the #2967 file with `test_contract_fidelity_loud_failure.py`, 18 passed.
- `after-2956.txt`: the #2956 file with `test_orchestrator_stages.py`,
  `test_orchestrator_lands_through_driver.py` and
  `test_orchestrator_loud_failure_4599.py`, 101 passed.
- `after-2972.txt`: the #2972 file with every named `setup_lld_worktree`
  test file, `test_orchestrator_loud_failure_4599.py` and
  `test_restore_branch_disposition.py`, 266 passed. No existing test needed
  a change.
- `audits.txt`: `test_fail_open_audit.py`, `test_gate_registry.py`,
  `test_audit_gate_hygiene_4248.py`, 108 passed. No baseline changed.
- `ruff check` on the five touched source files: 11 findings on the branch,
  the same 11 (by file, rule and message) on origin/main; the five new test
  files have none.
- Full unit suite (`full-suite.txt`): 17316 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed (615.58s, exit 0)
