"""A test under a module-level guard is inside the #2905 keep (#3042).

`_test_functions` walked `tree.body` and one level into its classes, so a
passing test written under `if sys.platform == "win32":` (or in a `try`,
`with`, `for` or `while` block) was invisible: a patch could rewrite or
delete it and nothing restored it or said so. The walk now descends through
those blocks at module level and in a class body, keeping the keys `name`
and `Class.name`.

Two consumers decide what a guarded test means for them:
- a deleted passing test that sat under a guard is not appended, de-guarded,
  at the end of the module (it would run where its guard said it must not);
  it stops the stage through the ERROR and ValueError route a class the
  revision removed already takes;
- `align_spec_twins` aligns only functions that are direct children of the
  module, so its splice never meets an indented def.

Fixture names are neutral (`collector`); every case is a real source string.
"""

from __future__ import annotations

import ast

import pytest

from assemblyzero.workflows.testing.nodes.implementation.keep_passing_tests import (
    _test_functions,
    align_spec_twins,
    keep_passing_tests_as_written,
    release_spec_twins,
)

PATH = "tests/unit/test_collector.py"
SPEC_PATH = "tests/test_issue_7.py"


def _passing(*keys: str) -> set[str]:
    """The passing set (node ids, #3041) for these `name` / `Class.name` keys of PATH."""
    return {f"{PATH}::{key.replace('.', '::')}" for key in keys}


def _keep(before: str, after: str, *keys: str):
    return keep_passing_tests_as_written(before, after, _passing(*keys), path=PATH)


def _release(spec: str, *keys: str):
    return release_spec_twins(_passing(*keys), spec, path=SPEC_PATH, plan_path=PATH)


GUARDED = '''\
import sys


def test_plain():
    assert 1


if sys.platform == "win32":
    def test_conpty_handle_count():
        assert 2

    def test_other_win():
        assert 3
'''


class TestAGuardedPassingTestIsKept:
    def test_a_rewritten_guarded_test_is_restored_byte_for_byte(self):
        after = GUARDED.replace("assert 2", "assert 99")

        kept = _keep(GUARDED, after, "test_plain", "test_conpty_handle_count")

        assert kept.source == GUARDED
        assert kept.restored == ["test_conpty_handle_count"]
        assert kept.returned == []

    def test_a_deleted_guarded_test_stops_the_stage_by_name(self, capsys):
        """Appended at module end it would lose its guard; it is not re-homed."""
        after = GUARDED.replace(
            "    def test_conpty_handle_count():\n        assert 2\n\n", "",
        )
        assert "test_conpty_handle_count" not in after
        ast.parse(after)

        with pytest.raises(ValueError, match="test_conpty_handle_count"):
            _keep(GUARDED, after, "test_conpty_handle_count")

        err = capsys.readouterr().err
        assert any(
            line.startswith("ERROR") and PATH in line and "test_conpty_handle_count" in line
            for line in err.splitlines()
        )

    def test_a_deleted_guarded_test_that_was_failing_is_the_patchs_to_delete(self):
        after = GUARDED.replace(
            "    def test_conpty_handle_count():\n        assert 2\n\n", "",
        )

        kept = _keep(GUARDED, after, "test_plain")

        assert kept.source == after


EVERY_BLOCK = '''\
import contextlib

try:
    def test_in_try():
        assert 1
except ImportError:
    def test_in_handler():
        assert 1
else:
    def test_in_else():
        assert 1
finally:
    def test_in_finally():
        assert 1

with contextlib.suppress(Exception):
    def test_in_with():
        assert 1

for _ in range(1):
    def test_in_for():
        assert 1
else:
    def test_in_for_else():
        assert 1

while False:
    def test_in_while():
        assert 1

try:
    pass
except* ValueError:
    def test_in_star_handler():
        assert 1

if True:
    if True:
        def test_two_guards_deep():
            assert 1
'''

EVERY_NAME = [
    "test_in_try", "test_in_handler", "test_in_else", "test_in_finally",
    "test_in_with", "test_in_for", "test_in_for_else", "test_in_while",
    "test_in_star_handler", "test_two_guards_deep",
]


class TestEveryModuleLevelBlockIsWalked:
    def test_each_block_kind_is_seen(self):
        assert sorted(_test_functions(ast.parse(EVERY_BLOCK))) == sorted(EVERY_NAME)

    def test_each_rewritten_test_is_restored(self):
        after = EVERY_BLOCK.replace("assert 1", "assert 99")

        kept = _keep(EVERY_BLOCK, after, *EVERY_NAME)

        assert kept.source == EVERY_BLOCK
        assert sorted(kept.restored) == sorted(EVERY_NAME)


GUARDED_METHOD = '''\
import sys


class TestGroup:
    def test_plain(self):
        assert 1

    if sys.platform == "win32":
        def test_win(self):
            assert 2
'''


class TestAGuardedMethodKeepsItsClass:
    def test_the_key_is_class_dot_name(self):
        found = _test_functions(ast.parse(GUARDED_METHOD))

        assert sorted(found) == ["TestGroup.test_plain", "TestGroup.test_win"]
        _node, owner = found["TestGroup.test_win"]
        assert owner is not None and owner.name == "TestGroup"

    def test_a_rewritten_guarded_method_is_restored(self):
        after = GUARDED_METHOD.replace("assert 2", "assert 99")

        kept = _keep(GUARDED_METHOD, after, "TestGroup.test_win")

        assert kept.source == GUARDED_METHOD
        assert kept.restored == ["test_win"]

    def test_a_class_under_a_guard_is_still_a_home_for_its_deleted_method(self):
        before = (
            "import sys\n\n"
            "if sys.platform == 'win32':\n"
            "    class TestWin:\n"
            "        def test_kept(self):\n"
            "            assert 1\n"
            "\n"
            "        def test_gone(self):\n"
            "            assert 2\n"
        )
        after = (
            "import sys\n\n"
            "if sys.platform == 'win32':\n"
            "    class TestWin:\n"
            "        def test_kept(self):\n"
            "            assert 1\n"
        )

        kept = _keep(before, after, "TestWin.test_kept", "TestWin.test_gone")

        assert kept.returned == ["test_gone"]
        assert kept.source == before


SPEC_GUARDED = '''\
import sys


if sys.platform == "win32":
    def test_req_13():
        assert 1
'''


class TestTheSpecSuiteSeesAGuardedTest:
    def test_a_guarded_spec_test_is_a_twin(self):
        contract, released = _release(SPEC_GUARDED, "test_req_13", "test_req_9")

        assert released == _passing("test_req_13")
        assert contract == _passing("test_req_9")


PLAN_WITH_GUARDED_TWIN = '''\
import sys


def test_req_9():
    assert 0


if sys.platform == "win32":
    def test_req_13():
        assert 0
'''

SPEC_WITH_BOTH = '''\
import sys


def test_req_9():
    assert 9


def test_req_13():
    assert 13
'''


class TestAlignLeavesAGuardedTwinAlone:
    def test_only_the_module_level_twin_is_aligned_and_the_file_parses(self):
        aligned = align_spec_twins(
            PLAN_WITH_GUARDED_TWIN, SPEC_WITH_BOTH, plan_path=PATH, spec_path=SPEC_PATH,
        )

        assert aligned.aligned == ["test_req_9"]
        assert aligned.source == PLAN_WITH_GUARDED_TWIN.replace(
            "def test_req_9():\n    assert 0", "def test_req_9():\n    assert 9",
        )
        ast.parse(aligned.source)

    def test_a_guarded_spec_test_is_not_spliced_into_a_module_level_twin(self):
        plan = "def test_req_13():\n    assert 0\n"

        aligned = align_spec_twins(plan, SPEC_GUARDED, plan_path=PATH, spec_path=SPEC_PATH)

        assert aligned == (plan, [], [])
