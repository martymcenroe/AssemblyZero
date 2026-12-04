"""The non-pytest green phase runs the shared stagnation guards (#3086).

`_verify_green_non_pytest` kept its own copies of both guards, and they were
the copies from before #2029, #2030, #2062 and #2711: coverage read a gain of
exactly 1.0 as stagnant (`<=` where the shared rule is `>=`), ignored a run
whose pass count rose, kept no plateau count, and the test count fired on the
first repeat. Both branches now call `coverage_plateau_verdict` and
`count_plateau_verdict`, the strikes ride the returned state, and both stay
advisory (#2723): what is pinned is the message, never a route.

The only seam patched is the runner (`get_runner` returning a runner whose
result this file writes), as `test_non_pytest_zero_collected.py` does; the
pytest branch, for the one same-text case, is driven through `run_pytest` as
`test_verify_green_stagnation_both_branches.py` does.
"""

from __future__ import annotations

import inspect
from unittest.mock import MagicMock, patch

import pytest

from assemblyzero.workflows.testing.framework_detector import (
    CoverageType,
    TestFramework,
)
from assemblyzero.workflows.testing.nodes import verify_phases
from assemblyzero.workflows.testing.nodes.verify_phases import (
    _coverage_stagnant_message,
    _verify_green_non_pytest,
    verify_green_phase,
)

pytestmark = pytest.mark.usefixtures("coverage_as_reported")  # #4436: routing, not measuring

VERIFY = "assemblyzero.workflows.testing.nodes.verify_phases"
VITEST = {"framework": "vitest", "coverage_type": "line", "working_directory": "web"}


def _run(passed: int, failed: int = 0, coverage: float | None = None) -> dict:
    """A Vitest result: line coverage is measured only once every test passes."""
    return {
        "passed": passed, "failed": failed, "skipped": 0, "errors": 0,
        "total": passed + failed,
        "coverage_percent": coverage if failed == 0 else None,
        "coverage_type": CoverageType.LINE,
        "raw_output": f"{passed} passed, {failed} failed",
        "exit_code": 1 if failed else 0,
        "framework": TestFramework.VITEST,
    }


def _state(tmp_path, **overrides) -> dict:
    state = {
        "test_files": [str(tmp_path / "web" / "tests" / "a.test.ts")],
        "repo_root": str(tmp_path), "issue_number": 3086,
        "coverage_target": 90, "iteration_count": 1, "max_iterations": 5,
        "total_scenarios": 3, "audit_dir": "", "file_counter": 0,
        "framework_config": VITEST,
    }
    state.update(overrides)
    return state


def _green(state: dict, run: dict) -> dict:
    runner = MagicMock()
    runner.run_tests.return_value = run
    runner.run_lint.return_value = None  # #4523: the project's lint passes
    with patch(f"{VERIFY}.get_runner", return_value=runner):
        return _verify_green_non_pytest(state, VITEST, TestFramework.VITEST)


def _lines(printed: str, needle: str) -> list[str]:
    return [line for line in printed.splitlines() if needle in line]


class TestCoverageRunsThroughTheSharedVerdict:
    """The all-passing coverage-gap branch, the only place coverage is judged."""

    def test_a_gain_of_exactly_one_point_is_not_stagnant(self, tmp_path, capsys):
        result = _green(
            _state(tmp_path, previous_coverage=80.0, previous_passed=5),
            _run(5, coverage=81.0),
        )
        assert result["next_node"] == "N4c_augment_tests"
        assert "stagnant" not in capsys.readouterr().out.lower()
        assert result["coverage_plateau_strikes"] == 0

    def test_a_rising_pass_count_is_progress(self, tmp_path, capsys):
        """#2029: 20 -> 22 passing at +0.5 coverage moved something."""
        result = _green(
            _state(tmp_path, previous_coverage=80.0, previous_passed=20),
            _run(22, coverage=80.5),
        )
        assert "stagnant" not in capsys.readouterr().out.lower()
        assert result["coverage_plateau_strikes"] == 0

    def test_a_flat_plateau_is_a_strike_first_and_advised_second(self, tmp_path, capsys):
        first = _green(
            _state(tmp_path, previous_coverage=80.0, previous_passed=5),
            _run(5, coverage=80.0),
        )
        printed = capsys.readouterr().out
        assert "Coverage stagnant" not in printed
        assert "strike 1 of 2" in printed
        assert first["coverage_plateau_strikes"] == 1
        assert first["count_plateau_strikes"] == 0, "all pass: no count plateau"

        second = _green(
            _state(tmp_path, previous_coverage=80.0, previous_passed=5,
                   coverage_plateau_strikes=1),
            _run(5, coverage=80.0),
        )
        printed = capsys.readouterr().out
        assert _coverage_stagnant_message(80.0, 80.0, 2) in printed
        assert "across 3 iterations" in printed
        assert "[gate:impl.stagnation.coverage]" in printed
        assert second["coverage_plateau_strikes"] == 2
        assert second["next_node"] == "N4c_augment_tests", "advisory: it never routes"
        assert second["error_message"] == ""

    def test_a_run_with_none_passing_never_judges_coverage(self, tmp_path, capsys):
        """With none passing a run is in the failing branch (zero collected
        returns earlier, #3085), so coverage is not judged, plateau or not."""
        result = _green(
            _state(tmp_path, previous_coverage=80.0, previous_passed=0,
                   coverage_plateau_strikes=1),
            _run(0, failed=2),
        )
        assert "Coverage stagnant" not in capsys.readouterr().out
        assert result["next_node"] == "N4_implement_code"


class TestTheCountGuardKeepsStrikes:
    """The tests-failing branch: the pytest branch's #2062 rule."""

    def test_the_first_repeat_of_a_nonzero_count_is_a_strike(self, tmp_path, capsys):
        result = _green(_state(tmp_path, previous_passed=5), _run(5, failed=2))
        assert "Test count stagnant" not in capsys.readouterr().out
        assert result["count_plateau_strikes"] == 1
        assert result["next_node"] == "N4_implement_code"

    def test_the_second_repeat_is_advised(self, tmp_path, capsys):
        result = _green(
            _state(tmp_path, previous_passed=5, count_plateau_strikes=1),
            _run(5, failed=2),
        )
        printed = capsys.readouterr().out
        assert "Test count stagnant: 5/7 passed (unchanged across 3 iterations)." in printed
        assert "[gate:impl.stagnation.test_count]" in printed
        assert result["count_plateau_strikes"] == 2
        assert result["error_message"] == ""

    def test_a_changed_count_clears_the_strikes(self, tmp_path, capsys):
        result = _green(
            _state(tmp_path, previous_passed=4, count_plateau_strikes=1),
            _run(5, failed=2),
        )
        assert "Test count stagnant" not in capsys.readouterr().out
        assert result["count_plateau_strikes"] == 0

    def test_zero_passing_is_advised_on_the_first_repeat(self, tmp_path, capsys):
        first = _green(_state(tmp_path, previous_passed=0), _run(0, failed=2))
        printed = capsys.readouterr().out
        assert "Test count stagnant: 0/2 passed (unchanged across 2 iterations)." in printed
        assert first["count_plateau_strikes"] == 1

        second = _green(
            _state(tmp_path, previous_passed=0, count_plateau_strikes=1),
            _run(0, failed=2),
        )
        printed = capsys.readouterr().out
        assert "(unchanged across 3 iterations)." in printed
        assert second["count_plateau_strikes"] == 2


class TestTheStrikesRideEveryLaterReturn:
    def test_the_failing_circuit_breaker_carries_the_count(self, tmp_path):
        result = _green(
            _state(tmp_path, previous_passed=5, token_budget=1, estimated_tokens_used=10),
            _run(5, failed=2),
        )
        assert result["next_node"] == "end"
        assert result["count_plateau_strikes"] == 1

    def test_the_coverage_circuit_breaker_carries_both(self, tmp_path):
        result = _green(
            _state(tmp_path, previous_coverage=80.0, previous_passed=5,
                   token_budget=1, estimated_tokens_used=10),
            _run(5, coverage=80.0),
        )
        assert result["next_node"] == "end"
        assert (result["coverage_plateau_strikes"], result["count_plateau_strikes"]) == (1, 0)

    def test_success_clears_both(self, tmp_path):
        result = _green(
            _state(tmp_path, previous_coverage=80.0, previous_passed=5,
                   count_plateau_strikes=1, coverage_plateau_strikes=1,
                   full_suite_validated=True, skip_e2e=True),
            _run(5, coverage=95.0),
        )
        assert result["next_node"] == "N7_finalize"
        assert (result["coverage_plateau_strikes"], result["count_plateau_strikes"]) == (0, 0)


def _pytest_state(tmp_path, **overrides) -> dict:
    """The pytest-branch state `test_verify_green_stagnation_both_branches.py` uses."""
    repo = tmp_path / "repo"
    state = {
        "test_files": [str(repo / "tests" / "test_example.py")],
        "repo_root": str(repo), "audit_dir": "", "file_counter": 0,
        "issue_number": 1, "iteration_count": 1, "max_iterations": 5,
        "coverage_target": 95,
        "implementation_files": [str(repo / "pkg" / "mod.py")],
        "skip_e2e": True, "previous_coverage": -1.0, "previous_passed": -1,
    }
    state.update(overrides)
    return state


def _pytest(returncode, passed=0, failed=0, coverage=0) -> dict:
    return {
        "returncode": returncode,
        "stdout": f"{passed} passed, {failed} failed",
        "stderr": "",
        "parsed": {"passed": passed, "failed": failed, "errors": 0, "coverage": coverage},
    }


class TestBothBranchesSayTheSameThing:
    @patch(f"{VERIFY}.run_pytest")
    def test_the_coverage_line_is_one_text(self, mock_pytest, tmp_path, capsys):
        mock_pytest.return_value = _pytest(1, passed=2, failed=1, coverage=70)
        verify_green_phase(_pytest_state(
            tmp_path, previous_passed=2, previous_coverage=70.0,
            previous_green_failures=[], coverage_plateau_strikes=1,
        ))
        from_pytest = _lines(capsys.readouterr().out, "Coverage stagnant")

        _green(
            _state(tmp_path, previous_coverage=70.0, previous_passed=2,
                   coverage_plateau_strikes=1),
            _run(2, coverage=70.0),
        )
        from_vitest = _lines(capsys.readouterr().out, "Coverage stagnant")

        assert len(from_pytest) == 1
        assert from_vitest == from_pytest

    @patch(f"{VERIFY}.run_pytest")
    def test_the_count_line_is_one_text(self, mock_pytest, tmp_path, capsys):
        mock_pytest.return_value = _pytest(1, passed=20, failed=3, coverage=94)
        verify_green_phase(_pytest_state(
            tmp_path, previous_passed=20, previous_coverage=94.0,
            previous_green_failures=["t_a", "t_b", "t_c"], count_plateau_strikes=1,
        ))
        from_pytest = _lines(capsys.readouterr().out, "Test count stagnant")

        _green(_state(tmp_path, previous_passed=20, count_plateau_strikes=1), _run(20, failed=3))
        from_vitest = _lines(capsys.readouterr().out, "Test count stagnant")

        assert len(from_pytest) == 1
        assert from_vitest == from_pytest


def test_neither_branch_keeps_a_copy_of_either_guard():
    for branch in (verify_phases._verify_green_pytest_single, _verify_green_non_pytest):
        source = inspect.getsource(branch)
        assert "count_plateau_verdict(" in source, branch.__name__
        assert "passed == previous_passed" not in source, branch.__name__
        assert "passed_count == previous_passed" not in source, branch.__name__
    source = inspect.getsource(_verify_green_non_pytest)
    assert "coverage_plateau_verdict(" in source
    assert "previous_coverage + 1.0" not in source
