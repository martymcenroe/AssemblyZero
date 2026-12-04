"""N7 archives the LLD and reports to done/ only when the run succeeded (#3033).

The guard in ``_archive_workflow_artifacts`` read ``workflow_success``, a state
key nothing writes and the schema does not declare, defaulted to True, so every
run that reached N7 filed its LLD and reports as completed work. Success is now
derived from what N7 holds: no ``error_message`` and no failed or errored test
in the green-phase counts. The old key is ignored either way.

Real files under ``tmp_path``; the central audit log is pointed at a file under
``tmp_path`` first, so no test writes the real home.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from assemblyzero.workflows.testing.nodes.finalize import (
    _archive_workflow_artifacts,
    finalize,
)


@pytest.fixture(autouse=True)
def audit_log(tmp_path: Path, monkeypatch) -> Path:
    log = tmp_path / "home-audit" / "workflow-audit.jsonl"
    monkeypatch.setattr(
        "assemblyzero.workflows.testing.audit.WORKFLOW_AUDIT_FILE", log
    )
    return log


@pytest.fixture
def temp_repo(tmp_path: Path) -> Path:
    """A repository with active/ and done/ directories (as test_issue_141)."""
    for sub in ("lld", "reports"):
        (tmp_path / "docs" / sub / "active").mkdir(parents=True)
        (tmp_path / "docs" / sub / "done").mkdir(parents=True)
    return tmp_path


def _active_files(repo: Path) -> dict[str, Path]:
    lld = repo / "docs" / "lld" / "active" / "3033-guard.md"
    lld.write_text("# LLD\n", encoding="utf-8")
    test_report = repo / "docs" / "reports" / "active" / "3033-test-report.md"
    test_report.write_text("# Test report\n", encoding="utf-8")
    impl_report = repo / "docs" / "reports" / "active" / "3033-implementation-report.md"
    impl_report.write_text("# Implementation report\n", encoding="utf-8")
    return {"lld": lld, "test": test_report, "impl": impl_report}


def _helper_state(files: dict[str, Path], **overrides) -> dict:
    state = {
        "issue_number": 3033,
        "lld_path": str(files["lld"]),
        "test_report_path": str(files["test"]),
        "implementation_report_path": str(files["impl"]),
    }
    state.update(overrides)
    return state


def _assert_nothing_archived(result: dict, files: dict[str, Path]) -> None:
    assert result["archived"] == []
    for path in files.values():
        assert str(path) in result["skipped"]
        assert path.exists(), f"{path} left active/"
    assert list((files["lld"].parent.parent / "done").iterdir()) == []


def test_3033_a_failed_tests_archive_nothing(temp_repo):
    files = _active_files(temp_repo)
    result = _archive_workflow_artifacts(_helper_state(files), failed_count=2)
    _assert_nothing_archived(result, files)


def test_3033_b_an_error_message_archives_nothing(temp_repo):
    files = _active_files(temp_repo)
    state = _helper_state(files, error_message="E2E failed after 5 iterations")
    result = _archive_workflow_artifacts(state, failed_count=0)
    _assert_nothing_archived(result, files)


def test_3033_b_a_blank_error_message_is_no_error(temp_repo):
    files = _active_files(temp_repo)
    state = _helper_state(files, error_message="   ")
    result = _archive_workflow_artifacts(state, failed_count=0)
    assert result["skipped"] == []
    assert not files["lld"].exists()
    assert (temp_repo / "docs" / "lld" / "done" / "3033-guard.md").exists()


def test_3033_c_a_clean_run_archives(temp_repo):
    files = _active_files(temp_repo)
    result = _archive_workflow_artifacts(_helper_state(files))
    assert result["skipped"] == []
    assert len(result["archived"]) == 3
    assert (temp_repo / "docs" / "lld" / "done" / "3033-guard.md").exists()
    assert (temp_repo / "docs" / "reports" / "done" / "3033-test-report.md").exists()
    for path in files.values():
        assert not path.exists()


def test_3033_d_workflow_success_true_does_not_override_failures(temp_repo):
    files = _active_files(temp_repo)
    state = _helper_state(files, workflow_success=True)
    result = _archive_workflow_artifacts(state, failed_count=1)
    _assert_nothing_archived(result, files)


def test_3033_d_workflow_success_false_does_not_stop_a_clean_run(temp_repo):
    files = _active_files(temp_repo)
    state = _helper_state(files, workflow_success=False)
    result = _archive_workflow_artifacts(state)
    assert result["skipped"] == []
    assert (temp_repo / "docs" / "lld" / "done" / "3033-guard.md").exists()
    assert not files["lld"].exists()


def _n7_state(repo: Path, lld: Path, green: str) -> dict:
    audit_dir = repo / "docs" / "lineage" / "active" / "3033-testing"
    audit_dir.mkdir(parents=True)
    return {
        "issue_number": 3033,
        "repo_root": str(repo),
        "audit_dir": str(audit_dir),
        "lld_path": str(lld),
        "test_report_path": "",
        "implementation_report_path": "",
        "test_files": ["tests/test_foo.py"],
        "implementation_files": ["assemblyzero/foo.py"],
        "coverage_achieved": 92.0,
        "coverage_target": 90,
        "iteration_count": 2,
        "green_phase_output": green,
        "skip_e2e": True,
    }


def _complete_events(log: Path) -> list[dict]:
    events = [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return [e for e in events if e["event"] == "complete"]


def test_3033_e_finalize_with_failed_tests_archives_nothing(temp_repo, audit_log):
    lld = temp_repo / "docs" / "lld" / "active" / "3033-guard.md"
    lld.write_text("# LLD\n", encoding="utf-8")
    state = _n7_state(temp_repo, lld, "3 passed, 2 failed in 0.5s")

    result = finalize(state)

    assert result["archived_files"] == []
    assert lld.exists()
    assert not (temp_repo / "docs" / "lld" / "done" / "3033-guard.md").exists()
    complete = _complete_events(audit_log)
    assert len(complete) == 1
    assert complete[0]["details"]["archived_files"] == []


def test_3033_f_finalize_with_all_tests_passing_archives(temp_repo, audit_log):
    lld = temp_repo / "docs" / "lld" / "active" / "3033-guard.md"
    lld.write_text("# LLD\n", encoding="utf-8")
    state = _n7_state(temp_repo, lld, "3 passed in 0.5s")

    result = finalize(state)

    done_lld = temp_repo / "docs" / "lld" / "done" / "3033-guard.md"
    assert result["archived_files"] == [str(done_lld)]
    assert done_lld.exists()
    assert not lld.exists()
    complete = _complete_events(audit_log)
    assert complete[0]["details"]["archived_files"] == [str(done_lld)]
