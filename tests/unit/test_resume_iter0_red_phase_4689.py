"""Tests for #4689: a resumed run halted on iteration 0 after N4 wrote its files
must be recognized as a later attempt at N3, not halted as pre-existing code.

Covers:
- T1 (R1, R2): resumed state with iteration_count=0, planned file on disk, and
  passing tests at red survives N2.5's clearing of `resume_pass` and routes
  through `N5_verify_green`, not HALT (both unit and full LangGraph N2->N2.5->N3).
- T2 (R3): identical tree on a fresh run (not a resume, not a retry) still
  halts at N3 (#2337).
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from langgraph.checkpoint.memory import MemorySaver

from assemblyzero.workflows.testing import graph as testing_graph
from assemblyzero.workflows.testing.nodes import verify_phases
from assemblyzero.workflows.testing.nodes.scaffold_tests import scaffold_tests
from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
    DETERMINISTIC_FAILURE,
    validate_tests_mechanical_node,
)
from assemblyzero.workflows.testing.nodes.verify_phases import (
    _implementation_already_exists,
    verify_red_phase,
)

SUITE_BODY = (
    "def test_req_1():\n"
    "    from app import answer\n"
    "    assert answer() == 42\n"
)


def _setup_tree(tmp_path: Path, *, write_impl: bool = True) -> tuple[Path, str]:
    """Create a minimal repo tree with a valid scaffold test and optional impl."""
    test_file = tmp_path / "tests" / "test_issue_4689.py"
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text(SUITE_BODY, encoding="utf-8")
    if write_impl:
        impl_file = tmp_path / "src" / "app.py"
        impl_file.parent.mkdir(parents=True, exist_ok=True)
        impl_file.write_text("def answer():\n    return 42\n", encoding="utf-8")
    return test_file, hashlib.sha256(SUITE_BODY.encode("utf-8")).hexdigest()


def _base_state(tmp_path: Path, test_file: Path, suite_hash: str, **overrides) -> dict:
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir(exist_ok=True)
    state = {
        "issue_number": 4689,
        "repo_root": str(tmp_path),
        "audit_dir": str(audit_dir),
        "file_counter": 5,
        "iteration_count": 0,
        "max_iterations": 5,
        "retry_mode": "",
        "test_files": [str(test_file)],
        "files_to_modify": [{"path": "src/app.py", "change_type": "Create"}],
        "implementation_files": [],
        "generated_tests": SUITE_BODY,
        "parsed_scenarios": {"scenarios": []},
        "test_scenarios": [],
        "spec_test_suite": {},
        "scaffold_attempts": 1,
        "previous_scaffold_hash": suite_hash,
        "scaffold_validation_errors": [],
        "requirements": ["REQ-1"],
        "skip_e2e": True,
        "skip_docs": True,
    }
    state.update(overrides)
    return state


def _fake_pytest_passing_some(*_args, **_kwargs):
    return subprocess.CompletedProcess(
        args=["pytest"],
        returncode=1,
        stdout=(
            "tests/test_issue_4689.py::test_req_1 PASSED\n"
            "tests/test_issue_4689.py::test_req_2 FAILED\n"
            "7 passed, 2 failed in 0.12s\n"
        ),
        stderr="",
    )


class TestResumeIter0RedPhase4689:
    def test_t1_r1_resumed_state_with_iter_zero_is_a_later_attempt(self, tmp_path):
        """R1: _implementation_already_exists consults planned files on a resume even at iteration 0."""
        test_file, suite_hash = _setup_tree(tmp_path, write_impl=True)
        resumed = _base_state(tmp_path, test_file, suite_hash, is_resumed_run=True)
        assert _implementation_already_exists(resumed) is True

        # Non-pytest (.ts) planned file also recognized when suffixes match.
        ts_impl = tmp_path / "web" / "src" / "app.ts"
        ts_impl.parent.mkdir(parents=True, exist_ok=True)
        ts_impl.write_text("export const answer = () => 42;\n", encoding="utf-8")
        resumed_ts = _base_state(
            tmp_path,
            test_file,
            suite_hash,
            is_resumed_run=True,
            files_to_modify=[{"path": "web/src/app.ts", "change_type": "Create"}],
        )
        assert _implementation_already_exists(resumed_ts, (".ts", ".tsx")) is True

        # A resumed run with NO planned file and NO red marker still answers False.
        empty_root = tmp_path / "no-impl"
        t2, h2 = _setup_tree(empty_root, write_impl=False)
        resumed_empty = _base_state(empty_root, t2, h2, is_resumed_run=True)
        assert _implementation_already_exists(resumed_empty) is False

    def test_t1_r2_n2_5_clears_resume_pass_but_preserves_resume_for_n3(self, tmp_path):
        """T1 (R1, R2): N2 -> N2.5 clears resume_pass (#4508) while keeping is_resumed_run
        so N3 routes passing tests on iteration 0 to N5_verify_green, not HALT."""
        test_file, suite_hash = _setup_tree(tmp_path, write_impl=True)
        initial = _base_state(tmp_path, test_file, suite_hash, resume_pass=True)

        after_n2 = {**initial, **scaffold_tests(initial)}
        after_n2_5 = {**after_n2, **validate_tests_mechanical_node(after_n2)}

        # #4508 bookkeeping unchanged: resume_pass and scaffold_reused cleared after N2.5.
        assert after_n2_5["scaffold_route"] == "continue"
        assert after_n2_5["resume_pass"] is False
        assert after_n2_5["scaffold_reused"] is False
        # #4689 R2: the resume fact survives to N3.
        assert after_n2_5["is_resumed_run"] is True

        with (
            patch.object(verify_phases, "require_pytest", return_value=["pytest"]),
            patch.object(verify_phases, "run_command", side_effect=_fake_pytest_passing_some),
            patch.object(verify_phases, "log_workflow_execution"),
        ):
            n3_out = verify_red_phase(after_n2_5)

        assert n3_out.get("error_message", "") == ""
        assert n3_out["next_node"] == "N5_verify_green"
        assert str(tmp_path / "src" / "app.py") in (n3_out.get("implementation_files") or [])

    def test_t1_real_graph_resume_at_iter0_reaches_green_gate_not_halt(
        self, tmp_path, operator_alerts,
    ):
        """End-to-end LangGraph T1: checkpoint from a halted iteration-0 run resumed with
        resume_pass=True passes N2 -> N2.5 -> real verify_red_phase -> N5_verify_green."""
        test_file, suite_hash = _setup_tree(tmp_path, write_impl=True)
        checkpoint = _base_state(tmp_path, test_file, suite_hash)
        checkpoint["previous_scaffold_hash"] = ""
        checkpoint["scaffold_attempts"] = 0

        reached: list[str] = []

        class _ReachedGreen(Exception):
            pass

        def green_stub(state):
            reached.append("N5_verify_green")
            raise _ReachedGreen

        with (
            patch.object(testing_graph, "load_lld", lambda state: {}),
            patch.object(testing_graph, "review_test_plan", lambda state: {}),
            patch.object(testing_graph, "verify_green_phase", green_stub),
            patch.object(testing_graph, "commit_checkpoint", lambda *a, **k: None),
            patch.object(verify_phases, "require_pytest", return_value=["pytest"]),
            patch.object(verify_phases, "run_command", side_effect=_fake_pytest_passing_some),
            patch.object(verify_phases, "log_workflow_execution"),
        ):
            app = testing_graph.build_testing_workflow().compile(checkpointer=MemorySaver())
            config = {"configurable": {"thread_id": "4689-testing"}}

            # First invoke with resume_pass=True (simulating --resume over an iter-0 checkpoint
            # where N4 already wrote src/app.py before halting at N5).
            with pytest.raises(_ReachedGreen):
                app.invoke({**checkpoint, "resume_pass": True}, config)

        assert reached == ["N5_verify_green"]

    def test_t2_r3_fresh_run_with_same_tree_still_halts_at_n3(self, tmp_path):
        """T2 (R3): identical tree and passing tests on a fresh run (not a resume,
        not a retry) still halts at N3 (#2337)."""
        test_file, suite_hash = _setup_tree(tmp_path, write_impl=True)
        fresh = _base_state(tmp_path, test_file, suite_hash)

        assert _implementation_already_exists(fresh) is False

        with (
            patch.object(verify_phases, "require_pytest", return_value=["pytest"]),
            patch.object(verify_phases, "run_command", side_effect=_fake_pytest_passing_some),
            patch.object(verify_phases, "log_workflow_execution"),
        ):
            n3_out = verify_red_phase(fresh)

        err = n3_out.get("error_message", "")
        assert DETERMINISTIC_FAILURE in err
        assert "passed unexpectedly" in err
        assert n3_out.get("next_node") != "N5_verify_green"
