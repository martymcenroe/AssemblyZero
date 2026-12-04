# Implementation Report — Issue 4797

## Summary

Purged `graveyard/*` branch creation and pushing from `tools/` and amended ADR-0217, Standard 0027, Standard 0030, and Runbook 0952 per the 2026-11-15 operator ruling.

### Replacement Design (recorded in ADR-0217)
- **Zero commits beyond base:** safe-delete the branch (`git branch -d` locally, `git push origin --delete` on origin).
- **One or more commits beyond base (or count unavailable):** refuse loudly with a clear message naming the branch, commit count, and tip SHA, leaving the branch untouched in place — zero silent loss, zero `-D`, and zero parked `graveyard/*` refs.

### Changes Made
- **`tools/speedrun_new_attempt.py`:** Removed `GRAVEYARD_PREFIX`, removed the `git branch -m` rename step from `plan_steps()`, removed graveyard reporting and verification from `main()`, and added a precondition refusal when the checkout stands on a non-default branch holding commits beyond `origin/<base>`.
- **`tools/speedrun_reset.py`:** Removed `GRAVEYARD_PREFIX`, replaced `git branch -m` in `dispose_pipeline_branches()` with loud refusal leaving the branch untouched, replaced the remote `refs/heads/graveyard/*` push in `_secure_remote_tip()` with loud refusal (`ResetPreservationError` + operator alert) leaving the remote branch untouched, and updated `reset_plan()` wording.
- **`tools/speedrun_archive.py` & `tools/speedrun_clean_check.py`:** Updated docstrings, comments, and `--branch` help text to describe legacy pre-existing graveyard handling as temporary until fleet-wide removal lands, while preserving runtime handling of existing legacy branches as required.
- **`tools/speedrun_roll.py`:** Removed operator instructions telling users to rename branches under `graveyard/` in `replace_or_refuse()`, `_dispose_after_kill()`, and `--fresh` help text.
- **Docs & Interaction Matrix:** Amended `docs/adrs/0217-squash-merge-orphan-graft-cleanup.md` Option G' as `WITHDRAWN` (2026-11-15) with the replacement design; updated `docs/standards/0027-idempotent-rolls.md`, `docs/standards/0030-guard-interaction-matrix.md`, and `docs/runbooks/0952-speedrun-operator-solo.md`; renamed `tests/unit/test_restore_from_graveyard.py` to `tests/unit/test_restore_preserved_leavings.py` and updated `assemblyzero/core/interaction_matrix.py`.
- **Follow-up filed:** Opened #4883 for the three remaining `graveyard/*` branch creators inside the `assemblyzero/` package (`leavings.py`, `worktrees.py`, `stages.py`).
