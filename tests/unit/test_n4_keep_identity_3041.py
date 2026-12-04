"""The #2905 keep names a passing test by file, class and function (#3041).

The passing set held bare names (`test_b` from
`tests/unit/test_x.py::TestA::test_b[case]`), so a failing test was frozen as
passing whenever any test of the same name passed anywhere in the run: in
another class of the same file, or in another file. It now holds pytest's
node id with the parametrization dropped, and the keep matches the file it
is revising plus the test's key against it.

Every case drives the real parser on a real `-v` output string and the real
keep on real source strings. Fixture names are neutral (`collector`, `gauge`).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from assemblyzero.workflows.testing.nodes.implementation import (
    keep_passing_tests as kpt,
)

COLLECTOR = "tests/unit/test_collector.py"
GAUGE = "tests/unit/test_gauge.py"
ROOT = Path(__file__).resolve().parents[2]


def _ids(output: str) -> set[str]:
    return kpt.passing_test_ids(output)


TWO_CLASSES = '''\
class TestWindows:
    def test_raises(self):
        assert 1


class TestLinux:
    def test_raises(self):
        assert 2
'''

TWO_CLASSES_OUTPUT = f"""\
{GAUGE}::TestWindows::test_raises PASSED                     [ 50%]
{GAUGE}::TestLinux::test_raises FAILED                       [100%]
"""


class TestACollisionInOneFile:
    def test_only_the_passing_class_s_test_is_kept(self):
        after = TWO_CLASSES.replace("assert 1", "assert 10").replace("assert 2", "assert 20")

        kept = kpt.keep_passing_tests_as_written(
            TWO_CLASSES, after, _ids(TWO_CLASSES_OUTPUT), path=GAUGE,
        )

        assert kept.source == after.replace("assert 10", "assert 1")
        assert "assert 20" in kept.source
        assert kept.restored == ["test_raises"]


GAUGE_SOURCE = '''\
def test_init():
    assert 1


def test_defaults():
    assert 2
'''

ACROSS_FILES_OUTPUT = f"""\
{COLLECTOR}::test_init PASSED                                [ 33%]
{GAUGE}::test_init FAILED                                    [ 66%]
{GAUGE}::test_defaults FAILED                                [100%]
"""


class TestACollisionAcrossFiles:
    def test_a_test_init_passing_elsewhere_keeps_nothing_here(self):
        after = GAUGE_SOURCE.replace("assert 1", "assert 10")

        kept = kpt.keep_passing_tests_as_written(
            GAUGE_SOURCE, after, _ids(ACROSS_FILES_OUTPUT), path=GAUGE,
        )

        assert kept == kpt.Kept(after, [], [])

    def test_the_same_name_passing_here_is_still_restored_and_returned(self):
        output = f"{GAUGE}::test_init PASSED [ 50%]\n{GAUGE}::test_defaults PASSED [100%]\n"
        after = "def test_init():\n    assert 10\n"

        kept = kpt.keep_passing_tests_as_written(GAUGE_SOURCE, after, _ids(output), path=GAUGE)

        assert kept.restored == ["test_init"]
        assert kept.returned == ["test_defaults"]
        assert kept.source == GAUGE_SOURCE


PARAMETRIZED = '''\
import pytest


@pytest.mark.parametrize("x", ["case", "other"])
def test_b(x):
    assert x
'''


class TestTheParametrizationIsDropped:
    def test_one_passing_case_freezes_the_whole_function(self):
        output = (
            f"{GAUGE}::test_b[case] PASSED                         [ 50%]\n"
            f"{GAUGE}::test_b[other] FAILED                        [100%]\n"
        )
        after = PARAMETRIZED.replace("assert x", "assert not x")

        kept = kpt.keep_passing_tests_as_written(PARAMETRIZED, after, _ids(output), path=GAUGE)

        assert _ids(output) == {f"{GAUGE}::test_b"}
        assert kept.source == PARAMETRIZED
        assert kept.restored == ["test_b"]

    def test_a_parameter_id_holding_a_double_colon_is_dropped_whole(self):
        output = (
            "============================= test session starts ==============================\n"
            f"{GAUGE}::TestG::test_p[a::b] PASSED                    [ 12%]\n"
            f"{GAUGE}::TestG::test_q[x-1] PASSED                     [ 25%]\n"
            f"{GAUGE}::test_r FAILED                                 [ 37%]\n"
            "=========================== short test summary info ============================\n"
            f"FAILED {GAUGE}::test_r - assert 0\n"
        )

        assert _ids(output) == {f"{GAUGE}::TestG::test_p", f"{GAUGE}::TestG::test_q"}


class TestThePathIsSpelledAsPytestSpellsIt:
    def test_a_windows_spelled_path_matches_a_slash_node_id(self):
        after = TWO_CLASSES.replace("assert 1", "assert 10")

        kept = kpt.keep_passing_tests_as_written(
            TWO_CLASSES, after, _ids(TWO_CLASSES_OUTPUT), path="tests\\unit\\test_gauge.py",
        )

        assert kept.source == TWO_CLASSES

    def test_a_leading_dot_slash_matches_too(self):
        after = TWO_CLASSES.replace("assert 1", "assert 10")

        kept = kpt.keep_passing_tests_as_written(
            TWO_CLASSES, after, _ids(TWO_CLASSES_OUTPUT), path=f"./{GAUGE}",
        )

        assert kept.source == TWO_CLASSES

    def test_no_path_with_something_to_decide_stops_loudly(self, capsys):
        after = TWO_CLASSES.replace("assert 1", "assert 10")

        with pytest.raises(ValueError, match="no path"):
            kpt.keep_passing_tests_as_written(TWO_CLASSES, after, _ids(TWO_CLASSES_OUTPUT))

        assert any(
            line.startswith("ERROR") and "#3041" in line
            for line in capsys.readouterr().err.splitlines()
        )


SPEC_SUITE = '''\
def test_req_13():
    assert 13
'''


class TestTheTwinReleaseComparesLikeWithLike:
    def test_the_plan_file_s_twin_is_released_and_the_rest_kept(self):
        contract = {
            f"{COLLECTOR}::test_req_13",
            f"{COLLECTOR}::test_req_9",
            f"{GAUGE}::test_req_13",
        }

        kept, released = kpt.release_spec_twins(
            contract, SPEC_SUITE, path="tests/test_issue_7.py", plan_path=COLLECTOR,
        )

        assert released == {f"{COLLECTOR}::test_req_13"}
        assert kept == {f"{COLLECTOR}::test_req_9", f"{GAUGE}::test_req_13"}

    def test_a_windows_spelled_plan_path_releases_the_same_twin(self):
        _, released = kpt.release_spec_twins(
            {f"{COLLECTOR}::test_req_13"}, SPEC_SUITE,
            path="tests/test_issue_7.py", plan_path="tests\\unit\\test_collector.py",
        )

        assert released == {f"{COLLECTOR}::test_req_13"}

    def test_no_plan_path_with_a_spec_suite_stops_loudly(self, capsys):
        with pytest.raises(ValueError, match="no path"):
            kpt.release_spec_twins(
                {f"{COLLECTOR}::test_req_13"}, SPEC_SUITE, path="tests/test_issue_7.py",
            )

        assert any(
            line.startswith("ERROR") and "#3041" in line
            for line in capsys.readouterr().err.splitlines()
        )


def _calls(path: Path, name: str) -> list[ast.Call]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", getattr(node.func, "attr", None)) == name
    ]


def _keyword(call: ast.Call, arg: str) -> str | None:
    for keyword in call.keywords:
        if keyword.arg == arg:
            return ast.unparse(keyword.value)
    return None


class TestTheCallersPassTheIdentity:
    """Structural (the style of #2905's `test_the_implementer_keeps_passing_
    tests_before_it_writes`): driving `implement_code` end to end needs a model
    stand-in, so the one call site is read with `ast` instead."""

    ORCHESTRATOR = (
        ROOT / "assemblyzero" / "workflows" / "testing" / "nodes" / "implementation"
        / "orchestrator.py"
    )
    VERIFY = ROOT / "assemblyzero" / "workflows" / "testing" / "nodes" / "verify_phases.py"

    def test_the_keep_is_told_the_file_it_revises(self):
        calls = _calls(self.ORCHESTRATOR, "keep_passing_tests_as_written")

        assert [_keyword(call, "path") for call in calls] == ["filepath"]

    def test_the_twin_release_is_told_the_plan_file(self):
        calls = _calls(self.ORCHESTRATOR, "release_spec_twins")

        assert [_keyword(call, "plan_path") for call in calls] == ["filepath"]

    def test_the_contract_comes_from_the_identity_parser_everywhere(self):
        assert not hasattr(kpt, "passing_test_names")
        assert len(_calls(self.VERIFY, "passing_test_ids")) == 3
        assert len(_calls(self.ORCHESTRATOR, "passing_test_ids")) == 1
