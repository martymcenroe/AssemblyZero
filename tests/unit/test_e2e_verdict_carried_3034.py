"""N6 carries the E2E verdict; N7 and the lessons file render it (#3034).

N7 used to guess the E2E outcome by searching pytest's output for ``passed``
and ``failed``: a green ``-v`` run with a test named ``test_handles_failed_login``
read as Failed, and the no-tests-collected case N6 calls not-a-failure read as
Failed too. The lessons file searched for ``passed`` alone, so ``1 passed, 3
failed`` read as Passed. N6 now sets ``e2e_verdict`` at each branch that goes
on, and the three documents render it through one map.

Every test points the central audit log at a file under ``tmp_path`` first, so
no test writes the real home.
"""

from __future__ import annotations

import importlib
import subprocess
import typing
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.workflows.testing.nodes.finalize import finalize
from assemblyzero.workflows.testing.state import TestingWorkflowState
from assemblyzero.workflows.testing.templates.lessons import generate_lessons_learned

# The package re-exports the node FUNCTION under the module's name.
mod = importlib.import_module("assemblyzero.workflows.testing.nodes.e2e_validation")


@pytest.fixture(autouse=True)
def audit_log(tmp_path: Path, monkeypatch) -> Path:
    log = tmp_path / "home-audit" / "workflow-audit.jsonl"
    monkeypatch.setattr(
        "assemblyzero.workflows.testing.audit.WORKFLOW_AUDIT_FILE", log
    )
    return log


# ---------------------------------------------------------------- N6 --------


def _proc(returncode: int, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(["poetry"], returncode, stdout, stderr)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "audit").mkdir()
    return tmp_path


def _n6_state(repo: Path, **overrides) -> dict:
    state = {
        "issue_number": 7,
        "repo_root": str(repo),
        "audit_dir": str(repo / "audit"),
        "test_files": [str(repo / "tests" / "test_unit.py")],
        "iteration_count": 0,
        "max_iterations": 3,
    }
    state.update(overrides)
    return state


def _run(repo, reply, trip=(False, ""), **overrides) -> dict:
    """Run N6 with pytest's reply and the circuit breaker's answer."""
    replies = [reply]

    def fake(*args, **kwargs):
        return replies.pop(0)

    with patch.object(mod, "run_command", side_effect=fake), \
         patch.object(mod, "check_circuit_breaker", return_value=trip):
        return mod.e2e_validation(_n6_state(repo, **overrides))


@pytest.mark.usefixtures("target_can_run_pytest")
def test_3034_a_exit_0_is_passed(repo):
    result = _run(repo, _proc(0, "2 passed in 0.01s"))
    assert result["next_node"] == "N7_finalize"
    assert result["e2e_verdict"] == "passed"


@pytest.mark.usefixtures("target_can_run_pytest")
def test_3034_b_exit_1_below_the_cap_is_failed(repo):
    result = _run(repo, _proc(1, "1 failed in 0.01s"))
    assert result["next_node"] == "N4_implement_code"
    assert result["e2e_verdict"] == "failed"


@pytest.mark.usefixtures("target_can_run_pytest")
def test_3034_b_exit_1_at_the_cap_is_failed(repo):
    result = _run(repo, _proc(1, "1 failed in 0.01s"), iteration_count=3)
    assert result["error_message"] == "E2E failed after 3 iterations"
    assert result["e2e_verdict"] == "failed"


@pytest.mark.usefixtures("target_can_run_pytest")
def test_3034_b_exit_1_with_the_breaker_tripped_is_failed(repo):
    result = _run(
        repo, _proc(1, "1 failed in 0.01s"), trip=(True, "budget spent")
    )
    assert result["error_message"] == "budget spent"
    assert result["e2e_verdict"] == "failed"


def test_3034_c_skip_e2e_is_skipped(repo):
    result = mod.e2e_validation(_n6_state(repo, skip_e2e=True))
    assert result["next_node"] == "N7_finalize"
    assert result["e2e_verdict"] == "skipped"


def test_3034_d_mock_mode_is_passed(repo):
    result = mod.e2e_validation(_n6_state(repo, mock_mode=True))
    assert result["next_node"] == "N7_finalize"
    assert result["e2e_verdict"] == "passed"


@pytest.mark.usefixtures("target_can_run_pytest")
def test_3034_e_exit_5_is_still_not_run(repo):
    result = _run(repo, _proc(5, "3 deselected in 0.01s"))
    assert result["e2e_verdict"] == "not_run"


@pytest.mark.usefixtures("target_can_run_pytest")
def test_3034_e_named_e2e_files_that_collect_nothing_halt_without_a_verdict(repo):
    e2e = str(repo / "tests" / "e2e" / "test_flow.py")
    result = _run(repo, _proc(5, "5 deselected in 0.01s"), test_files=[e2e])
    assert e2e in result["error_message"]
    assert "e2e_verdict" not in result


# ---------------------------------------------------------------- N7 --------

VERBOSE_GREEN = (
    "tests/e2e/test_login.py::test_handles_failed_login PASSED\n"
    "tests/e2e/test_login.py::test_logs_in PASSED\n"
    "============================== 2 passed in 0.5s ==============================\n"
)


@pytest.fixture
def temp_repo(tmp_path: Path) -> Path:
    for sub in ("lld", "reports"):
        (tmp_path / "docs" / sub / "active").mkdir(parents=True)
        (tmp_path / "docs" / sub / "done").mkdir(parents=True)
    return tmp_path


def _n7_state(repo: Path, **overrides) -> dict:
    audit_dir = repo / "docs" / "lineage" / "active" / "3034-testing"
    audit_dir.mkdir(parents=True)
    state = {
        "issue_number": 3034,
        "repo_root": str(repo),
        "audit_dir": str(audit_dir),
        "lld_path": "",
        "test_report_path": "",
        "implementation_report_path": "",
        "test_files": ["tests/test_foo.py"],
        "implementation_files": ["assemblyzero/foo.py"],
        "coverage_achieved": 92.0,
        "coverage_target": 90,
        "iteration_count": 1,
        "green_phase_output": "4 passed in 0.5s",
    }
    state.update(overrides)
    return state


def _row(text: str, heading: str) -> str:
    """The value cell of the table row whose first cell is ``heading``."""
    prefix = f"| {heading} |"
    rows = [line for line in text.splitlines() if line.startswith(prefix)]
    assert len(rows) == 1, (heading, text)
    return rows[0][len(prefix):].strip(" |")


def _n7_documents(repo: Path, **overrides) -> tuple[str, str]:
    """Run N7; return the audit summary and the test report it wrote."""
    result = finalize(_n7_state(repo, **overrides))
    assert result["error_message"] == ""
    audit_dir = Path(result["audit_dir"])  # moved to done/ by the lineage move
    summaries = sorted(audit_dir.glob("*-summary.md"))
    assert len(summaries) == 1, list(audit_dir.iterdir())
    summary = summaries[0].read_text(encoding="utf-8")
    assert result["test_report_path"] == str(
        repo / "docs" / "reports" / "active" / "3034-test-report.md"
    )
    report = Path(result["test_report_path"]).read_text(encoding="utf-8")
    return summary, report


def _assert_n7_renders(repo: Path, word: str, **overrides) -> None:
    summary, report = _n7_documents(repo, **overrides)
    assert _row(summary, "E2E Status") == word
    assert _row(report, "E2E Status") == word


def test_3034_f_a_failed_named_test_in_a_green_run_renders_passed(temp_repo):
    _assert_n7_renders(
        temp_repo, "Passed", e2e_verdict="passed", e2e_output=VERBOSE_GREEN
    )


def test_3034_g_not_run_renders_not_run(temp_repo):
    _assert_n7_renders(
        temp_repo, "Not Run",
        e2e_verdict="not_run", e2e_output="no tests ran in 0.01s",
    )


def test_3034_h_skip_e2e_renders_skipped(temp_repo):
    _assert_n7_renders(
        temp_repo, "Skipped", skip_e2e=True, e2e_output="E2E validation skipped"
    )


def test_3034_i_no_verdict_renders_unknown_never_a_guess(temp_repo):
    _assert_n7_renders(temp_repo, "Unknown", e2e_output="2 passed in 0.5s")


# ---------------------------------------------------------- lessons ---------


def _lessons_word(tmp_path: Path, **state) -> str:
    audit_dir = tmp_path / "lessons-audit"
    audit_dir.mkdir(exist_ok=True)
    path = generate_lessons_learned(3034, audit_dir, state, tmp_path)
    return _row(path.read_text(encoding="utf-8"), "E2E Validation")


def test_3034_j_lessons_records_failed_for_a_failed_run(tmp_path):
    word = _lessons_word(
        tmp_path, e2e_output="1 passed, 3 failed", e2e_verdict="failed"
    )
    assert word == "Failed"


def test_3034_j_lessons_records_not_run(tmp_path):
    word = _lessons_word(
        tmp_path, e2e_output="no tests ran in 0.01s", e2e_verdict="not_run"
    )
    assert word == "Not Run"


def test_3034_j_lessons_records_skipped(tmp_path):
    word = _lessons_word(tmp_path, skip_e2e=True, e2e_output="E2E validation skipped")
    assert word == "Skipped"


@pytest.mark.parametrize(
    "overrides",
    [
        {"e2e_verdict": "passed", "e2e_output": VERBOSE_GREEN},
        {"e2e_verdict": "failed", "e2e_output": "1 passed, 3 failed"},
        {"e2e_verdict": "not_run", "e2e_output": "no tests ran in 0.01s"},
        {"skip_e2e": True, "e2e_output": "E2E validation skipped"},
        {"e2e_output": "2 passed in 0.5s"},
    ],
    ids=["passed", "failed", "not_run", "skipped", "unset"],
)
def test_3034_k_n7_and_the_lessons_file_agree(temp_repo, overrides):
    summary, report = _n7_documents(temp_repo, **overrides)
    summary_word = _row(summary, "E2E Status")
    lessons_word = _lessons_word(temp_repo, **overrides)
    assert summary_word == lessons_word
    assert _row(report, "E2E Status") == summary_word


def test_3034_l_e2e_verdict_is_the_five_value_literal():
    hints = typing.get_type_hints(TestingWorkflowState)
    annotation = hints["e2e_verdict"]
    assert typing.get_origin(annotation) is typing.Literal
    assert set(typing.get_args(annotation)) == {
        "passed", "failed", "not_run", "skipped", "",
    }
