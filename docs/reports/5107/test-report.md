# Test report: #5107, #5108, #5109, the dependabot nightly's daily noise (parent: #4949)

## New tests

Fifteen tests in `tests/unit/test_dependabot_nightly_cleanup.py`, committed first (f72f73bd) and failing before the code.

- #5107: `test_prepass_refused_repo_is_not_processed_again_by_the_sweep` runs `main` with `--limit 5`, a pre-pass entry, and a lookup raising `DuplicateTargetRepoError`. Before the fix it failed with `Errored:  ['o/r#duplicate-clone', 'o/r#duplicate-clone']`; after it, one entry and one lookup. Also `test_repo_level_errors_names_only_repository_entries` and `test_prepass_pr_errors_do_not_stop_the_sweep`.
- #5108, with the real `alert_operator` and a fake SES client: `email=False` is loud and logged but sends nothing; a failure during a run is collected, not emailed; outside a run the wrapper emails as before; three merge failures give exactly one email naming each; no failures send nothing; an errored item with no failure alert sends today's alert with identical what, where, cause, consequence and repo; a run that raises after one failure sends one email naming it and the exception; failures with no errored item still reach one email.
- #5109: the default folder is the checkout's `data/scratch-<date>-dependabot-bodies/` and not under `tempfile.gettempdir()`; after `gh` returns or raises, neither the file nor the empty folder is left; another body in the folder keeps the folder.

## Targeted run

The new file plus `tests/unit/tools/test_dependabot_review.py`, `test_dependabot_multi_root_4779.py`, `test_dependabot_review_loud_failure_4038.py`, `test_dependabot_outcomes.py`, `test_alert.py`, `test_dependabot_public_only.py`, `test_loud_failure_check.py`, `test_fail_open_audit.py`, `test_audit_gate_hygiene_4248.py`, `test_fleet_outcome_3124.py`: all passed.

## Lint

`ruff check` on the three changed Python files: 5 findings, all `DTZ005` in `tools/dependabot_review.py`, the same 5 that `origin/main`'s copy has.

## Full suite

`poetry run pytest -q -p no:cacheprovider`, log `data/full-suite-5107.txt` in the worktree: see the PR body for the counts.
