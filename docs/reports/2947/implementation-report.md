# Implementation report: batch D29 (#2947, #2966, #2967, #2956, #2972)

Lead issue: #2947. Built on origin/main `611da5c9`.

## #2947: the harvest probe's interpreter

- Requirement (1), the interpreter: `probe_harvest` now runs the script as
  `[sys.executable, script_path]` (`assemblyzero/workflows/janitor/probes/harvest.py`).
  `sys.executable` is the interpreter running the janitor, the project's own
  Poetry environment under `poetry run`. A named absolute path (the issue's
  `bootstrap.sh` example) was not chosen: it would pin one machine's layout
  into the code, and on this Ubuntu root the interpreter that runs the probe
  is by construction the project's. The docstring says so in one clause.
- Requirement (2), the return code: already met at the tip.
  `harvest.py` `if result.returncode != 0:` logs, prints an ERROR line,
  alerts and raises `RuntimeError`; the timeout and generic-exception paths
  also alert and raise. Nothing built; guard test (c) keeps it.

## #2966: the binding ledger credits per row

- `binding_ledger` (`assemblyzero/workflows/requirements/contract_fidelity.py`)
  no longer joins every referencing row into one `scoped` string. For each
  sub-binding it credits the first-cell IDs of the rows in `rows` whose ID is
  in `rows_referencing(...)` and whose own joined, normalised text contains
  the normalised name. An empty normalised name yields `[]`. The `scoped`
  join had no other consumer and is gone. One docstring paragraph says
  attribution is per row.
- Order: `named_by` follows `rows`, which is also the order
  `rows_referencing` returns. Duplicates: a row ID that repeats in `rows` is
  credited once per row that names the binding; the old code repeated it
  once per referencing entry too, so nothing about duplicates changed.
- The existing tests at `test_contract_fidelity.py` 309, 322 and 509 pass
  unchanged; none pinned the all-or-nothing credit.

## #2967: superseded, a guard test only

- No code. The fail-closed ruling (#2474) and the #3585 work reversed the
  issue's premise: `check_contract_fidelity_at_preflight` wraps
  `review_fidelity`, and its `except Exception` (line 1167 on origin/main,
  1170 after the #2966 edit) alerts the operator and returns a refusal.
- DEFAULT CHOSEN, reversible: the handler is not moved into
  `review_fidelity`; it would add an `except` for no change in outcome.
- `tests/unit/test_preflight_invoke_raises_2967.py` drives an `invoke` that
  raises `RuntimeError("503 upstream")`: the preflight refuses, names the
  cause, and raises exactly one alert; `review_fidelity` itself propagates.

## #2956: stage catch-alls are not retried

- DEFAULT CHOSEN, reversible (the issue's first option): the four
  `except Exception` results in `run_lld_stage`, `run_spec_stage`,
  `run_impl_stage` and `run_pr_stage` (`assemblyzero/workflows/orchestrator/stages.py`)
  pass `transient=False`. `graph.py` reads an absent key as "retry", so each
  deterministic failure, such as the #2310 divergent branch, was tried three
  times. `_make_stage_result`'s default stays `None`; its docstring gains one
  sentence saying the four catch-alls pass False.
- The trade: a truly transient exception that reaches a catch-all (for
  example a provider timeout raised out of a sub-workflow) is no longer
  retried at the stage level. The sub-workflows keep their own retries and
  the pr stage's `CalledProcessError` branch keeps classifying.
- Left as they were: the impl stage's `except subprocess.CalledProcessError`
  handler (it classifies by exception type and is not one of the four), the
  pr stage's `CalledProcessError` branch, and every log, print and
  `alert_operator` call in the handlers. No `except` added or removed; no
  baseline changed.

## #2972: the LLD worktree measures what it adopts

- Where the classifier is reached from: `setup_lld_worktree`
  (`assemblyzero/workflows/requirements/git_operations.py`) imports
  `_classify_leftover_branch` from `orchestrator.stages` inside the function,
  at call time, the way `stages.py` imports `git_operations`. It is not
  moved: `test_orchestrator_loud_failure_4599.py` patches
  `stages.run_command` to test it. No import cycle appeared.
- Path one (the worktree directory exists): `git symbolic-ref -q --short
  HEAD` in the worktree must name `<N>-lld`; another branch or a detached
  HEAD raises `GitOperationError` naming the worktree path and what it
  holds. With a base, `lld_start_point` (which fetches) and the existing
  `_require_branch_on_arc` merge-base test refuse a branch that no longer
  descends from the arc. Divergence is NOT refused on this path: the
  worktree N0b cut is reused by `lld_write_root` and finalize, and it
  legitimately carries draft commits ahead of the arc. The HEAD check also
  runs without a base; a worktree on its own branch is reused exactly as
  before.
- Path two (the branch exists, no worktree): after `_require_branch_on_arc`,
  the classifier decides. `divergent` raises naming the branch, the count of
  its own commits and the base, with the impl stage's pointer to
  `tools/speedrun_archive.py` (not its withdrawn-ADR clause). `reusable`
  (zero commits of its own and descending from the arc, so pointer-identical)
  is adopted and reported. `absent` cannot happen after the arc check; a
  comment says the retry runs as before if it ever does. Without a base,
  today's behaviour is kept and reported as not measured.
- `_require_branch_on_arc`'s last parameter is now `why`, the clause that
  ends its refusal: path two passes `worktree add said: <stderr>` (the old
  text, unchanged), path one names the existing worktree.
- How the adoption is reported: an optional keyword
  `report: list[str] | None = None`. The return stays `(Path, str)`. Each
  outcome appends one phrase (`cut from <start>`, `adopted leftover branch
  <b> (pointer-identical to <start>)`, `adopted existing worktree <path> on
  <b>`) and logs it at INFO. `analyze_codebase.py` passes a list and prints
  the old `[BASE] LLD analysis reads origin/<base> via <path>` line only for
  a cut; otherwise `[BASE] LLD analysis <phrase>, reading <path>`.
- Not built: whether an LLD PR has ever carried foreign commits this way;
  the issue says it is not established.
