# Implementation report: batch D31 (issues 3041, 3042, 3043)

Module: `assemblyzero/workflows/testing/nodes/implementation/keep_passing_tests.py`, the #2905 keep, the #2910 twin release and the #2912 twin alignment.

Base `eb461b18`; one commit per issue, in the order 3042, 3041, 3043; callers in `orchestrator.py` and `verify_phases.py`, the `contract_tests` comment in `state.py`.

## Issue 3042: the walk sees guarded tests

- `_walk_block` yields each statement of a body and descends through `if`, `try`, `try*`, `with`, `async with`, `for`, `async for` and `while` (bodies, `else`, `finally`, handlers), never into a def or a class. `_test_functions` runs it over the module body and over each class body, keeping the keys `name` and `Class.name`. Choice: the class body is walked too, so a method under a guard inside a class keeps the key `Class.name`. Not built: a class nested in a class (the issue's code does not walk it either), `match` statements, and two tests of one name in the `if` and `else` branches of one guard (the dict keeps the last, as it did for a redefinition).
- `after_classes` in the keep is built with the same walk, so a class under a guard in the revision is still a home for its deleted method.
- Decision 1, a deleted passing test that sat under a guard: it is not appended at the module's end, because without its guard it would run where the guard said it must not. It takes the existing ERROR and ValueError route a removed class takes, and the message now names both causes. The same route covers a method whose class moved to another indentation in the revision.
- Decision 2, `align_spec_twins`: it aligns only functions that are direct children of the module, on both sides, so its verbatim splice never meets an indented def.

## Issue 3041: the passing set holds identities

- `passing_test_names` is renamed `passing_test_ids` (the reversible default the order chose, so no caller can still read bare names by accident). It returns pytest's node id split at the first `[`, so `tests/unit/test_x.py::TestA::test_b[case]` becomes `tests/unit/test_x.py::TestA::test_b`, and a parameter id that holds `::` is dropped whole. The import in `orchestrator.py` and the three call sites and import in `verify_phases.py` use the new name.
- The keep tests `f"{path}::{key.replace('.', '::')}"` against the set. `path` is spelled as pytest spells a node id: backslashes become `/`, and a leading `./` is dropped (`PurePosixPath`).
- No path: the keep with something to decide and no `path` writes an ERROR line and raises ValueError (the order's first option). The check sits after both sides parse, so an unparseable side still reports SyntaxError first. Only `orchestrator.py` calls it in `assemblyzero/`, and it passes `path=filepath`.
- `filepath` is `file_spec["path"]` from the plan's file list, and the write target is `repo_root / filepath`, so it is repo-relative. It equals pytest's node-id prefix when pytest's rootdir is the repository root. Unmet edge: when a nested rootdir puts the ids relative to a subdirectory, the prefixes differ and the keep holds nothing. This batch does not paper over that.
- `release_spec_twins` takes a new `plan_path` (the orchestrator passes `filepath`). It releases the contract ids of the plan file whose function name the spec suite defines, at module level, in a class or under a guard. The order's draft rule (compare the full key) would have broken `test_a_method_in_the_spec_suite_counts`, which pins a spec method releasing a plan function of the same name, so the leaf name is compared, and only within the plan file's ids. With a contract and a spec suite but no `plan_path`, it writes an ERROR line and raises ValueError.
- `Kept.restored` and `Kept.returned` still hold function names, so the orchestrator's printed line is unchanged.
- `contract_tests` now holds node ids, and its declaration's comment says so. No migration: a run resumed from state that holds bare names keeps nothing until its next measurement, like any state key made stale by a code change.

## Issue 3043: imports are compared by what they bind

- `_bound(node)`: `import a.b` binds `a`, and `import a as b` binds `b`. `from x import a` binds `a` (never `x`), and `as b` binds `b`, whether the import is relative or not. A star import stands for itself as `*` plus its level and module, so it equals only a star import from the same place.
- A spec import is copied when any name it binds is unbound by the plan file's module-level imports. Imports under a module-level guard count as bound (the same walk).
- A `from __future__` import is never copied. It binds nothing a copied body resolves, and inserted after the plan file's imports it does not compile. The order's draft rule (copy it unless the plan file has it) would emit a file that fails to compile, so this one rule differs from the order and is pinned by a test.
- The copied text is still the spec's verbatim, and the insertion point is unchanged.

## Not changed

No `except` was added or removed, no halt site was added, and no baseline was changed. No version bump (0.1.0).
