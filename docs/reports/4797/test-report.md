# Test Report — Issue 4797

## Checks Executed

1. **Ruff lint on all 12 touched Python files:**
   - `All checks passed!`
2. **AC1 verification:**
   - `grep -rn "branch -m" tools/speedrun_new_attempt.py tools/speedrun_reset.py` returned zero matches.
3. **New regression suite (`tests/unit/test_purge_graveyard_creators_4797.py`):**
   - T1 & T2: real git + bare origin runs for `speedrun_new_attempt` and `speedrun_reset` against divergent branches verify zero `graveyard/*` refs locally or on origin, clear refusals, and intact commit reachability.
   - T3: AST source scan over all `tools/*.py` files verifies zero `graveyard/` ref creations/pushes/renames (plus self-test proving synthetic rename/push/constant violations fail fast) and AC1 verifies zero `branch -m` in attempt/reset tools.
   - T4: verifies ADR-0217 Option G' withdrawal notice and confirms ADR-0217, Standard 0027, Standard 0030, and Runbook 0952 carry no parking instructions.
4. **Targeted speedrun, ADR-0217, standards, runbook, and interaction-matrix suites:**
   - `331 passed in 63.98s`.
5. **Full `AssemblyZero` unit suite (uncontended, worktree Poetry venv):**
   - `PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`
   - Result: `16530 passed, 67 skipped, 7 deselected, 7 xfailed in 553.71s (0:09:13)`.
