# Implementation report: batch D51 (issue 3059)

Branch `3059-d51-n4-one-test-file-rule`, cut from origin/main `3af69954`
(the merge of batch D47, PR #5026). One source file changed,
`assemblyzero/workflows/testing/nodes/implementation/orchestrator.py`, and
one new test file, `tests/unit/test_n4_one_test_file_rule_3059.py`. No
existing test was edited.

Full unit suite (after the rebase onto origin/main `be76b903`, run once by
the lander in the worktree, `full-suite.txt`): 17779 passed, 0 failed,
66 skipped, 7 deselected, 6 xfailed, 39 warnings, in 751.80s.

## What the issue asked, checked at origin/main 3af69954

- The issue body's requirement, one predicate for the #2064 freeze and the
  #2866 failed-patch guard so that a `test/` layout gets both, was already
  met by PR #4841 (issue 4697), which gave both the configuration-derived
  matcher. As they stand on this branch:
  - 1346: `if freeze_tests and test_matcher.is_protected_test_file(filepath):`
  - 1663-1667: `if (` / `code is None` / `and target_path.exists()` /
    `and test_matcher.is_protected_test_file(filepath)` / `):`
  - The matcher reads pytest's `testpaths` (or matches `test_*.py` and
    `*_test.py` anywhere when none is set) and the spec's own `test_files`,
    so a `test/` layout is covered. No test pinned that layout until now;
    test (d) does.
- The comment's line-1158 join was already met by issue 4243:
  `registered_test_files` builds the scaffold path with
  `scaffold_path_for(issue_number, repo_root, run.config)` (line 2005 on this
  branch), the function N2 writes with.
- Still live, and fixed here: the comment's third rule, and its line-1101
  join.

## The change

1. A new module-level helper, `_is_test_file(path, repo_root, test_matcher)`,
   placed just before `merge_test_files`. It is True when
   `test_matcher.is_protected_test_file(path)` is True, or when
   `is_test_path` is True for the path made repo-relative: an absolute path
   under `repo_root` is made relative with `Path.is_relative_to` and
   `relative_to(...).as_posix()` on the paths as built, not resolved; any
   other path is judged as given. Its docstring says it is the one rule for
   "is this a test file N4 wrote or was shown", judged on the repo-relative
   path so the checkout's location cannot change the answer.
2. Line 1797 (`real_test_files`) calls it in place of
   `framework_ownership.is_test_file` on the absolute written path. So a
   Python test N4 writes on a `test/` layout now joins `test_files`, and a
   checkout under a folder named `tests` no longer registers every
   `test_*.py` it writes, source included.
3. Line 1276 (the #4694 attribution test over plan paths) calls it in place
   of `test_matcher.is_protected_test_file(p) or is_test_path(p)`, which is
   the helper's own rule; behaviour on plan paths is unchanged.
4. `is_test_file` leaves the `framework_ownership` import;
   `ProjectTestMatcher` joins the `test_locations` import for the helper's
   annotation (the module has no `from __future__ import annotations`, so the
   import is a real use).
5. Line 1727 (the #2910 spec-suite read) calls
   `scaffold_path_for(state.get("issue_number", 0), repo_root)` in place of
   the literal `repo_root / "tests" / f"test_issue_{...}.py"`, imported inside
   `implement_code` next to the use, as `registered_test_files` does, because
   the nodes package imports this module while it loads. The lines after it,
   `release_spec_twins(contract, spec_source,` and the `(#2910)` print, are
   word for word as they were.

## Defaults chosen

1. The helper's name is the issue's, `_is_test_file`, at module level.
2. The helper is the union of the #4697 matcher and `is_test_path`, not the
   matcher alone. The union is exactly the rule line 1276 already used, so
   plan paths are judged as before; and the issue-4245 halt still stands,
   because a JavaScript test written outside every framework directory is
   still counted (the suffix rule) and `owner_of` still raises on it.
3. The protection sites (lines 1346, 1589, 1666, 1709) keep the #4697 matcher
   alone and are not edited. Issue 4697's first requirement says the
   protection rule follows the frameworks' configured locations, "not by a
   top-level directory name"; widening it to the directory-name rule would
   undo that. Every protected file is also counted by the helper (the helper
   is a superset), so no file is frozen yet left out of `test_files`.
4. The spec-suite read uses pytest's branch of `scaffold_path_for` (no
   framework configuration), which is where N2 writes pytest's scaffold.
5. Where N2 puts pytest's scaffold on a `test/` layout is not changed: it
   stays `tests/test_issue_<N>.py`. The issue's body says the defect is the
   disagreement, not the rule.

## Departures from the order

1. Default 2 above: the helper is the union of the matcher and
   `is_test_path`, not the matcher alone, so that line 1276's behaviour on
   plan paths is unchanged and the issue-4245 halt keeps its input.
2. Default 3 above: the four protection sites were left as they are, on the
   #4697 matcher alone, on purpose.
3. Test (e) pins the source of `implement_code` (`inspect.getsource`): it
   must contain `scaffold_path_for(` and must not contain `/ "tests" /`. It
   is a source pin, with the precedent of `test_green_loop_contract.py` and
   `test_n4_keeps_passing_tests.py`, because the two paths agree today and
   no behaviour can tell the second home from the first.
4. The helper passes the path as given to the matcher (which accepts a
   repo-relative or an absolute path and resolves both against the root)
   and the repo-relative path to `is_test_path`. The order's wording allows
   either; the matcher's own answer does not change.
5. The local `scaffold_path_for` import is wrapped over three lines: on one
   line, at that indentation, ruff reported a new import-format finding.
6. Test (c) fails before the change with an `AttributeError` (the module has
   no `_is_test_file`), not the `ImportError` the order names: the test
   reaches the helper through the module, as the other tests reach
   `implement_code`.
7. The new test file imports `framework_detector` as a module, not the
   `TestFramework` class by name: a class named `Test*` at module level is
   collected by pytest and raised a collection warning. The change was made
   after the before-run; it changes no test's behaviour.

## Not built

- Deriving test-ness from `test_files` alone (the issue calls it the
  stronger version and does not ask for it).
- Moving pytest's scaffold to `test/` on such a layout (a
  `_tests_dir(repo_root)` rule).
- The same literal outside `implement_code`, in `nodes/verify_phases.py`
  (line 3010) and `nodes/augment_tests.py` (line 566): the follow-up issue.
- The docstrings of `is_test_file` and `is_test_path`, which still describe
  the absolute paths N4 writes; no caller passes one after this change.

## Not established

Whether any target repository uses a `test/` layout; the issue says so too.

No version bump: the package version has been 0.1.0 since the first commit.
