"""Regression tests for testing-execution Batch 3 (#4299, #4300, #4309, #4310, #4312).

Covers every requirement and test case across all five issues:
- #4299: N4 validates edit-script output via validate_code_response before
  writing to disk; invalid patches fall back to regeneration (impl files) or
  stay unchanged (protected test files); no_edit declines bypass the shrink gate.
- #4300: N4 stops loudly with ERROR on stderr and error_message -> HALT when
  any listed test file in state["test_files"] is missing or unreadable, never
  emitting an orphan `# From <file>` header.
- #4309: N3, N5, and the full-suite gate catch RunnerError (and N5 catches
  ValueError from compute_scenario_coverage) and route through HALT; unexpected
  exceptions such as KeyError still escape.
- #4310: N4c catches PhaseStepError and SymbolCheckError and routes through
  HALT; unexpected exceptions such as KeyError still escape.
- #4312: parse_pytest_output returns coverage=None when pytest prints no TOTAL
  row; verify_green_phase treats absent coverage as a loud measurement halt
  rather than 0.0%.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import assemblyzero.core.halt_node as hn
import assemblyzero.core.state_persistence as sp
from assemblyzero.workflows.testing import audit, graph
from assemblyzero.workflows.testing.framework_detector import (
    CoverageType,
)
from assemblyzero.workflows.testing.framework_detector import (
    TestFramework as _TestFramework,
)
from assemblyzero.workflows.testing.nodes import augment_tests, verify_phases
from assemblyzero.workflows.testing.nodes.implementation import orchestrator as n4
from assemblyzero.workflows.testing.nodes.implementation.edit_script_fix import (
    EditScriptOutcome,
)
from assemblyzero.workflows.testing.runners.base_runner import RunnerError
from assemblyzero.workflows.testing.symbol_validator import SymbolCheckError


def _make_n4_state(
    repo: Path,
    *,
    files_to_modify: list[dict],
    test_files: list[str],
    green_phase_output: str = "",
    iteration_count: int = 1,
) -> dict:
    audit_dir = repo / "docs" / "lineage" / "active" / "4299-testing"
    audit_dir.mkdir(parents=True, exist_ok=True)
    lld_rows = "\n".join(
        f"| `{f['path']}` | {f.get('change_type', 'Modify')} | desc |"
        for f in files_to_modify
    )
    lld_content = (
        "# LLD-4299\n\n"
        "## 2.1 Files to Modify\n\n"
        "| File | Change | Purpose |\n"
        "|------|--------|---------|\n"
        f"{lld_rows}\n"
    )
    return {
        "issue_number": 4299,
        "repo_root": str(repo),
        "audit_dir": str(audit_dir),
        "lld_content": lld_content,
        "files_to_modify": files_to_modify,
        "test_files": test_files,
        "requirements": ["REQ-1: implement feature"],
        "test_scenarios": [],
        "iteration_count": iteration_count,
        "green_phase_output": green_phase_output,
        "test_failure_summary": green_phase_output,
        "framework_config": {"framework": "pytest"},
        "framework_configs": [{"framework": "pytest"}],
        "mock_mode": False,
    }


# =============================================================================
# #4299: N4 validates edit-script output via validate_code_response
# =============================================================================


class TestEditScriptValidation4299:
    #: Large enough to cross MIN_BYTES_FOR_EDIT_SCRIPT (400 bytes).
    _MOD_SOURCE = (
        '"""Sample module under test for #4299 edit-script validation."""\n\n'
        + "\n".join(
            f"def func_{i}(value: int) -> int:\n    return value + {i}\n"
            for i in range(12)
        )
    )
    _TEST_SOURCE = (
        '"""Sample test suite under test for #4299 edit-script validation."""\n\n'
        + "\n".join(
            f"def test_case_{i}() -> None:\n    assert {i} + 1 == {i + 1}\n"
            for i in range(12)
        )
    )

    def _setup_mod_repo(self, tmp_path: Path, initial_mod: str) -> tuple[Path, Path, Path]:
        repo = tmp_path / "repo"
        (repo / "src").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        mod = repo / "src" / "mod.py"
        mod.write_text(initial_mod, encoding="utf-8")
        test_file = repo / "tests" / "test_mod.py"
        test_file.write_text(self._TEST_SOURCE, encoding="utf-8")
        return repo, mod, test_file

    def test_t1_and_t2_invalid_syntax_edit_script_regenerates_impl_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo, mod, test_file = self._setup_mod_repo(tmp_path, self._MOD_SOURCE)
        broken_syntax = self._MOD_SOURCE.replace(
            "def func_0(value: int) -> int:",
            "def func_0(value: int -> int:",
        )
        regen_code = self._MOD_SOURCE.replace("return value + 0", "return value + 42")

        monkeypatch.setattr(
            n4,
            "try_edit_script_fix",
            lambda **_kw: EditScriptOutcome(code=broken_syntax, blocks=1),
        )
        regen_calls: list[str] = []

        def fake_regen(**kw):
            regen_calls.append(kw["filepath"])
            return regen_code, True

        monkeypatch.setattr(n4, "generate_file_with_retry", fake_regen)

        state = _make_n4_state(
            repo,
            files_to_modify=[{"path": "src/mod.py", "change_type": "Modify", "description": "fix"}],
            test_files=[str(test_file)],
            green_phase_output="FAILED tests/test_mod.py::test_case_0 - AssertionError\n",
        )
        result = n4.implement_code(state)

        assert result.get("error_message", "") == ""
        assert "def func_0(value: int -> int:" not in mod.read_text(encoding="utf-8")
        assert mod.read_text(encoding="utf-8") == regen_code
        assert regen_calls == ["src/mod.py"]
        out = capsys.readouterr().out
        assert "[EDIT-SCRIPT] validation failed for src/mod.py" in out
        assert "syntax" in out.lower()

    def test_t3_invalid_syntax_edit_script_leaves_protected_test_file_unchanged(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo, _mod, test_file = self._setup_mod_repo(tmp_path, self._MOD_SOURCE)
        original_bytes = test_file.read_bytes()
        broken_test_syntax = self._TEST_SOURCE.replace(
            "def test_case_0() -> None:",
            "def test_case_0( -> None:",
        )

        monkeypatch.setattr(
            n4,
            "try_edit_script_fix",
            lambda **_kw: EditScriptOutcome(code=broken_test_syntax, blocks=1),
        )
        regen_calls: list[str] = []
        monkeypatch.setattr(
            n4,
            "generate_file_with_retry",
            lambda **kw: regen_calls.append(kw["filepath"]) or ("x = 1\n", True),
        )

        state = _make_n4_state(
            repo,
            files_to_modify=[
                {"path": "tests/test_mod.py", "change_type": "Modify", "description": "fix test"},
            ],
            test_files=[str(test_file)],
            green_phase_output="FAILED tests/test_mod.py::test_case_0 - AssertionError\n",
        )
        result = n4.implement_code(state)

        assert result.get("error_message", "") == ""
        assert test_file.read_bytes() == original_bytes
        assert regen_calls == []
        out = capsys.readouterr().out
        assert "[EDIT-SCRIPT] validation failed for tests/test_mod.py" in out
        assert "syntax" in out.lower()
        assert "left unchanged" in out

    def test_t4_unresolvable_import_in_edit_script_rejected_and_regenerated(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo, mod, test_file = self._setup_mod_repo(tmp_path, self._MOD_SOURCE)
        bad_patch = "import does_not_exist_anywhere\n\n" + self._MOD_SOURCE
        regen_code = self._MOD_SOURCE.replace("return value + 0", "return value + 99")

        monkeypatch.setattr(
            n4,
            "try_edit_script_fix",
            lambda **_kw: EditScriptOutcome(code=bad_patch, blocks=1),
        )
        regen_calls: list[str] = []
        monkeypatch.setattr(
            n4,
            "generate_file_with_retry",
            lambda **kw: regen_calls.append(kw["filepath"]) or (regen_code, True),
        )

        state = _make_n4_state(
            repo,
            files_to_modify=[{"path": "src/mod.py", "change_type": "Modify", "description": "fix"}],
            test_files=[str(test_file)],
            green_phase_output="FAILED tests/test_mod.py::test_case_0 - AssertionError\n",
        )
        n4.implement_code(state)

        assert "does_not_exist_anywhere" not in mod.read_text(encoding="utf-8")
        assert regen_calls == ["src/mod.py"]
        out = capsys.readouterr().out
        assert "[EDIT-SCRIPT] validation failed for src/mod.py" in out
        assert "does_not_exist_anywhere" in out

    def test_t5_no_edit_on_40_line_file_writes_unchanged_without_size_gate(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        forty_lines = "\n".join(f"line_{i} = {i}" for i in range(40)) + "\n"
        repo, mod, test_file = self._setup_mod_repo(tmp_path, forty_lines)

        monkeypatch.setattr(
            n4,
            "try_edit_script_fix",
            lambda **_kw: EditScriptOutcome(
                code=forty_lines, blocks=0, no_edit="implementation already matches",
            ),
        )
        regen_calls: list[str] = []
        monkeypatch.setattr(
            n4,
            "generate_file_with_retry",
            lambda **kw: regen_calls.append(kw["filepath"]) or ("", True),
        )

        state = _make_n4_state(
            repo,
            files_to_modify=[{"path": "src/mod.py", "change_type": "Modify", "description": "fix"}],
            test_files=[str(test_file)],
            green_phase_output="FAILED tests/test_mod.py::test_case_0 - AssertionError\n",
        )
        result = n4.implement_code(state)

        assert result.get("error_message", "") == ""
        assert mod.read_text(encoding="utf-8") == forty_lines
        assert regen_calls == []


# =============================================================================
# #4300: N4 stops loudly when listed test files are missing or unreadable
# =============================================================================


class TestN4MissingOrUnreadableTestFiles4300:
    def test_t1_missing_listed_test_file_halts_with_error_on_stderr(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo = tmp_path / "repo"
        (repo / "src").mkdir(parents=True)
        missing_test = repo / "tests" / "test_gone.py"
        regen_calls: list[str] = []
        monkeypatch.setattr(
            n4,
            "generate_file_with_retry",
            lambda **kw: regen_calls.append(kw["filepath"]) or ("x = 1\n", True),
        )

        state = _make_n4_state(
            repo,
            files_to_modify=[{"path": "src/mod.py", "change_type": "Add", "description": "new"}],
            test_files=[str(missing_test)],
            iteration_count=0,
        )
        result = n4.implement_code(state)

        assert "test_gone.py" in result["error_message"]
        assert not (repo / "src" / "mod.py").exists()
        assert regen_calls == []
        err = capsys.readouterr().err
        assert "ERROR" in err
        assert "test_gone.py" in err

    def test_t2_and_t3_unreadable_test_file_halts_and_emits_no_orphan_header(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo = tmp_path / "repo"
        (repo / "src").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        unreadable = repo / "tests" / "test_unreadable.py"
        unreadable.write_text("def test_x():\n    assert True\n", encoding="utf-8")

        real_read_text = Path.read_text

        def broken_read(self: Path, *args, **kwargs):
            if self == unreadable:
                raise OSError("simulated permission denied")
            return real_read_text(self, *args, **kwargs)

        prompts_built: list[str] = []
        orig_build_stable = n4.build_stable_system_prompt

        def spy_stable(*args, **kwargs):
            prompt = orig_build_stable(*args, **kwargs)
            prompts_built.append(prompt)
            return prompt

        monkeypatch.setattr(Path, "read_text", broken_read)
        monkeypatch.setattr(n4, "build_stable_system_prompt", spy_stable)

        state = _make_n4_state(
            repo,
            files_to_modify=[{"path": "src/mod.py", "change_type": "Add", "description": "new"}],
            test_files=[str(unreadable)],
            iteration_count=0,
        )
        result = n4.implement_code(state)

        assert str(unreadable) in result["error_message"]
        assert "OSError" in result["error_message"]
        assert "simulated permission denied" in result["error_message"]
        assert prompts_built == []
        err = capsys.readouterr().err
        assert "ERROR" in err
        assert str(unreadable) in err

    def test_t4_readable_test_files_included_in_stable_prompt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = tmp_path / "repo"
        (repo / "src").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
        t1 = repo / "tests" / "test_one.py"
        t2 = repo / "tests" / "test_two.py"
        t1.write_text("def test_alpha():\n    assert 1 == 1\n", encoding="utf-8")
        t2.write_text("def test_beta():\n    assert 2 == 2\n", encoding="utf-8")

        seen_system_prompts: list[str] = []

        def fake_gen(**kw):
            seen_system_prompts.append(kw.get("system_prompt", ""))
            return "def x():\n    return 1\n\ndef y():\n    return 2\n", True

        monkeypatch.setattr(n4, "generate_file_with_retry", fake_gen)

        state = _make_n4_state(
            repo,
            files_to_modify=[{"path": "src/mod.py", "change_type": "Add", "description": "new"}],
            test_files=[str(t1), str(t2)],
            iteration_count=0,
        )
        result = n4.implement_code(state)

        assert result.get("error_message", "") == ""
        assert seen_system_prompts
        assert "def test_alpha():" in seen_system_prompts[0]
        assert "def test_beta():" in seen_system_prompts[0]


# =============================================================================
# #4309: N3, N5, and full-suite gate catch RunnerError & scenario ValueError
# =============================================================================


class TestVerifyPhasesRunnerErrorHalt4309:
    @pytest.fixture(autouse=True)
    def _isolate_halt(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        state_dir = tmp_path / "halt-state"
        state_dir.mkdir()
        monkeypatch.setattr(hn, "STATE_DIR", state_dir, raising=False)
        monkeypatch.setattr(sp, "STATE_DIR", state_dir, raising=False)

    def _compile_from(self, entry_node: str):
        wf = graph.build_testing_workflow()
        wf.edges.discard(("__start__", "N0_load_lld"))
        wf.set_entry_point(entry_node)
        return wf.compile()

    def test_t1_n3_runner_error_halts_through_halt_node(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operator_alerts,
    ) -> None:
        runner = MagicMock()
        runner.require_dependencies.return_value = None
        runner.run_tests.side_effect = RunnerError("jest report missing on stdout")
        monkeypatch.setattr(verify_phases, "get_runner", lambda *_a, **_k: runner)

        compiled = self._compile_from("N3_verify_red")
        visited: list[str] = []
        final_state: dict = {}
        for event in compiled.stream({
            "issue_number": 4309,
            "repo_root": str(tmp_path),
            "test_files": [str(tmp_path / "app.test.ts")],
            "framework_config": {"framework": "jest"},
            "framework_configs": [{"framework": "jest"}],
        }):
            for name, update in event.items():
                visited.append(name)
                if isinstance(update, dict):
                    final_state.update(update)

        assert visited == ["N3_verify_red", "HALT"]
        assert "jest report missing on stdout" in final_state.get("error_message", "")
        assert operator_alerts and "jest report missing on stdout" in operator_alerts[0]["cause"]

    def test_t1_n5_runner_error_halts_through_halt_node(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operator_alerts,
        coverage_as_reported,
    ) -> None:
        runner = MagicMock()
        runner.require_dependencies.return_value = None
        runner.run_tests.side_effect = RunnerError("vitest crashed mid-suite")
        monkeypatch.setattr(verify_phases, "get_runner", lambda *_a, **_k: runner)
        monkeypatch.setattr(graph, "commit_checkpoint", lambda *_a: False)

        compiled = self._compile_from("N5_verify_green")
        visited: list[str] = []
        final_state: dict = {}
        for event in compiled.stream({
            "issue_number": 4309,
            "repo_root": str(tmp_path),
            "test_files": [str(tmp_path / "app.test.ts")],
            "framework_config": {"framework": "vitest"},
            "framework_configs": [{"framework": "vitest"}],
        }):
            for name, update in event.items():
                visited.append(name)
                if isinstance(update, dict):
                    final_state.update(update)

        assert visited == ["N5_verify_green", "HALT"]
        assert "vitest crashed mid-suite" in final_state.get("error_message", "")
        assert operator_alerts and "vitest crashed mid-suite" in operator_alerts[0]["cause"]

    def test_t1_full_suite_gate_runner_error_returns_error_message(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner = MagicMock()
        runner.require_dependencies.return_value = None
        runner.run_tests.side_effect = RunnerError("full-suite jest crash")
        monkeypatch.setattr(verify_phases, "get_runner", lambda *_a, **_k: runner)
        monkeypatch.setattr(verify_phases, "_snapshot_untracked", lambda _r: set())

        result = verify_phases._full_suite_gate(
            state={"repo_root": str(tmp_path)},
            repo_root=tmp_path,
            iteration_count=1,
            max_iterations=5,
            framework=_TestFramework.JEST,
            framework_config={"framework": "jest"},
        )
        assert result["full_suite_validated"] is False
        assert "full-suite jest crash" in result["error_message"]

    def test_t2_n5_scenario_coverage_value_error_returns_error_message(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner = MagicMock()
        runner.require_dependencies.return_value = None
        runner.run_tests.return_value = {
            "raw_output": "1 passed",
            "passed": 1,
            "failed": 0,
            "errors": 0,
            "exit_code": 0,
        }
        runner.compute_scenario_coverage.side_effect = ValueError("total_scenarios must be > 0")
        monkeypatch.setattr(verify_phases, "get_runner", lambda *_a, **_k: runner)

        result = verify_phases._verify_green_non_pytest(
            {
                "issue_number": 4309,
                "repo_root": str(tmp_path),
                "test_files": [str(tmp_path / "e2e.spec.ts")],
                "total_scenarios": 0,
            },
            {"framework": _TestFramework.PLAYWRIGHT, "coverage_type": CoverageType.SCENARIO},
            _TestFramework.PLAYWRIGHT,
        )
        assert "total_scenarios must be > 0" in result["error_message"]

    def test_t3_unrelated_key_error_escapes_n3(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        runner = MagicMock()
        runner.require_dependencies.return_value = None
        runner.run_tests.side_effect = KeyError("unexpected_bug")
        monkeypatch.setattr(verify_phases, "get_runner", lambda *_a, **_k: runner)

        with pytest.raises(KeyError, match="unexpected_bug"):
            verify_phases._verify_red_non_pytest(
                {
                    "issue_number": 4309,
                    "repo_root": str(tmp_path),
                    "test_files": [str(tmp_path / "app.test.ts")],
                },
                {"framework": _TestFramework.JEST},
                _TestFramework.JEST,
            )


# =============================================================================
# #4310: N4c catches PhaseStepError and SymbolCheckError and routes to HALT
# =============================================================================


class TestN4cAugmentErrorRouting4310:
    @pytest.fixture(autouse=True)
    def _isolate_halt(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        state_dir = tmp_path / "halt-state"
        state_dir.mkdir()
        monkeypatch.setattr(hn, "STATE_DIR", state_dir, raising=False)
        monkeypatch.setattr(sp, "STATE_DIR", state_dir, raising=False)

    def _n4c_fixture(self, tmp_path: Path) -> tuple[dict, Path, str]:
        repo = tmp_path / "repo"
        (repo / "src").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        audit_dir = repo / "audit"
        audit_dir.mkdir()
        (repo / "src" / "mod.py").write_text("def f(x):\n    if x:\n        return 1\n    return 0\n", encoding="utf-8")
        test_file = repo / "tests" / "test_mod.py"
        original = "from src.mod import f\n\n\ndef test_f_false():\n    assert f(False) == 0\n"
        test_file.write_text(original, encoding="utf-8")
        state = {
            "issue_number": 4310,
            "repo_root": str(repo),
            "audit_dir": str(audit_dir),
            "test_files": [str(test_file)],
            "coverage_achieved": 75.0,
            "coverage_target": 95,
            "uncovered_changed_lines": {"src/mod.py": [3]},
            "coverage_gap_framework": "pytest",
        }
        return state, test_file, original

    def _compile_n4c(self):
        wf = graph.build_testing_workflow()
        wf.edges.discard(("__start__", "N0_load_lld"))
        wf.set_entry_point("N4c_augment_tests")
        return wf.compile()

    def test_t1_phase_step_error_from_run_pytest_routes_to_halt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operator_alerts,
    ) -> None:
        state, test_file, original = self._n4c_fixture(tmp_path)
        monkeypatch.setattr(
            augment_tests,
            "call_claude_for_file",
            lambda *_a, **_k: ("```python\ndef test_f_true():\n    assert f(True) == 1\n```", ""),
        )
        monkeypatch.setattr(augment_tests, "validate_test_imports", lambda *_a, **_k: [])

        def boom(*_a, **_k):
            raise verify_phases.PhaseStepError("pytest timed out after 300s")

        monkeypatch.setattr(verify_phases, "run_pytest", boom)

        compiled = self._compile_n4c()
        visited: list[str] = []
        final_state: dict = {}
        for event in compiled.stream(state):
            for name, update in event.items():
                visited.append(name)
                if isinstance(update, dict):
                    final_state.update(update)

        assert visited == ["N4c_augment_tests", "HALT"]
        assert "pytest timed out after 300s" in final_state.get("error_message", "")
        assert test_file.read_text(encoding="utf-8") == original
        assert operator_alerts and "pytest timed out after 300s" in operator_alerts[0]["cause"]

    def test_t1_symbol_check_error_routes_to_halt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operator_alerts,
    ) -> None:
        state, test_file, original = self._n4c_fixture(tmp_path)
        monkeypatch.setattr(
            augment_tests,
            "call_claude_for_file",
            lambda *_a, **_k: ("```python\ndef test_f_true():\n    assert f(True) == 1\n```", ""),
        )

        def bad_symbols(*_a, **_k):
            raise SymbolCheckError("cannot read module tree for symbol check")

        monkeypatch.setattr(augment_tests, "validate_test_imports", bad_symbols)

        compiled = self._compile_n4c()
        visited: list[str] = []
        final_state: dict = {}
        for event in compiled.stream(state):
            for name, update in event.items():
                visited.append(name)
                if isinstance(update, dict):
                    final_state.update(update)

        assert visited == ["N4c_augment_tests", "HALT"]
        assert "cannot read module tree for symbol check" in final_state.get("error_message", "")
        assert test_file.read_text(encoding="utf-8") == original
        assert operator_alerts and "cannot read module tree" in operator_alerts[0]["cause"]

    def test_t2_key_error_escapes_n4c(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state, _test_file, _original = self._n4c_fixture(tmp_path)
        monkeypatch.setattr(
            augment_tests,
            "call_claude_for_file",
            lambda *_a, **_k: ("```python\ndef test_f_true():\n    assert f(True) == 1\n```", ""),
        )

        def boom_symbols(*_a, **_k):
            raise KeyError("unexpected_symbol_bug")

        monkeypatch.setattr(augment_tests, "validate_test_imports", boom_symbols)
        with pytest.raises(KeyError, match="unexpected_symbol_bug"):
            augment_tests.augment_tests_for_coverage(state)

        monkeypatch.setattr(augment_tests, "validate_test_imports", lambda *_a, **_k: [])

        def boom_pytest(*_a, **_k):
            raise KeyError("unexpected_pytest_bug")

        monkeypatch.setattr(verify_phases, "run_pytest", boom_pytest)
        with pytest.raises(KeyError, match="unexpected_pytest_bug"):
            augment_tests.augment_tests_for_coverage(state)


# =============================================================================
# #4312: parse_pytest_output returns None when TOTAL row is absent
# =============================================================================


class TestParsePytestCoverageAbsent4312:
    def test_t1_no_total_row_returns_none(self) -> None:
        parsed = audit.parse_pytest_output("===== 4 passed in 0.20s =====\n")
        assert parsed["passed"] == 4
        assert parsed["coverage"] is None

    def test_t2_verify_green_halts_on_absent_coverage(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
        coverage_as_reported,
    ) -> None:
        output = "===== 3 passed in 0.15s =====\n"
        monkeypatch.setattr(
            verify_phases,
            "run_pytest",
            lambda *_a, **_k: {
                "returncode": 0,
                "stdout": output,
                "stderr": "",
                "parsed": audit.parse_pytest_output(output),
            },
        )
        state = {
            "issue_number": 4312,
            "repo_root": str(tmp_path),
            "test_files": [str(tmp_path / "tests" / "test_a.py")],
            "implementation_files": [str(tmp_path / "src" / "a.py")],
            "coverage_target": 95,
            "framework_config": {"framework": "pytest"},
            "framework_configs": [{"framework": "pytest"}],
        }
        result = verify_phases.verify_green_phase(state)

        assert "TOTAL" in result["error_message"] or "not measured" in result["error_message"]
        assert "ERROR" in capsys.readouterr().err
        assert graph.route_after_green(result) == "HALT"

    def test_t2_run_pytest_has_no_zero_coverage_fallback(self) -> None:
        import inspect

        source = inspect.getsource(verify_phases.run_pytest)
        assert '"coverage": 0' not in source
        assert "'coverage': 0" not in source
