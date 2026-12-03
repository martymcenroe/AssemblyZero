"""Regression tests for #4696 (empty Vitest project at N5) and #4697 (framework-aware test protection at N4).

#4696:
- T1 (R1, R2, AC1): target with two Vitest projects, second's include matching no file:
  N5 passes the full-suite gate, prints `no test files:` naming the globs, records it,
  and runs Vitest for the first project only.
- T2 (R3, AC2): second project with one matching test file that fails to collect:
  #3087's halt fires.
- T3 (R4, AC3): config whose `include` is computed or unparseable:
  the gate runs Vitest as today so #3087 decides.
- T4 (R5, AC4): the implementation report lists the skipped project (both directly
  and through the N4b -> N5 -> N7 finalize lifecycle).

#4697:
- T1 (R1, R2, AC1): fixture project with a Vitest suite at `web/tests/x.test.ts`
  and a pytest suite at `tests/test_y.py`: attempted whole-file regeneration of
  either is refused (both on failed patch and under `freeze_tests=True`).
- T2 (R3, AC2): a Vitest config whose `include` cannot be read stops N4 loudly
  with the framework named, without generating any file.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.workflows.testing.completeness.ast_analyzer import CompletenessResult
from assemblyzero.workflows.testing.completeness.report_generator import (
    generate_implementation_report,
)
from assemblyzero.workflows.testing.framework_detector import TestFramework
from assemblyzero.workflows.testing.nodes import verify_phases
from assemblyzero.workflows.testing.nodes.implementation import (
    edit_script_fix,
    orchestrator,
)
from assemblyzero.workflows.testing.test_locations import (
    TestLocationError,
    build_test_matcher,
    resolve_vitest_locations,
    try_resolve_vitest_locations,
)

finalize_mod = importlib.import_module("assemblyzero.workflows.testing.nodes.finalize")

BIG = "// " + ("x" * 900) + "\n"
BIG_PY = "# " + ("x" * 900) + "\n"


class _FakeVitestRunner:
    """Minimal Vitest runner recording every working_directory invoked."""

    def __init__(
        self,
        working_directory: str | None,
        invocations: list[tuple[str | None, list[str] | None]],
        *,
        full_suite_result: dict | None = None,
    ) -> None:
        self.working_directory = working_directory
        self._invocations = invocations
        self._full_suite_result = full_suite_result or {
            "passed": 12,
            "failed": 0,
            "errors": 0,
            "total": 12,
            "exit_code": 0,
            "coverage_percent": 100.0,
            "raw_output": "12 passed\n",
        }

    def require_dependencies(self, *, measure_coverage: bool = True) -> None:
        return None

    def run_lint(self) -> None:
        return None

    def read_line_coverage(self) -> dict:
        return {}

    def run_tests(self, test_paths: list[str] | None = None, **kwargs: object) -> dict:
        self._invocations.append((self.working_directory, test_paths))
        if test_paths is None:
            return dict(self._full_suite_result)
        return {
            "passed": 2,
            "failed": 0,
            "errors": 0,
            "total": 2,
            "exit_code": 0,
            "coverage_percent": 100.0,
            "raw_output": "2 passed\n",
        }


def _write_vitest_config(project_dir: Path, include_expr: str) -> Path:
    project_dir.mkdir(parents=True, exist_ok=True)
    cfg = project_dir / "vitest.config.ts"
    cfg.write_text(
        "import { defineConfig } from 'vitest/config';\n"
        "export default defineConfig({\n"
        f"  test: {{ include: {include_expr} }},\n"
        "});\n",
        encoding="utf-8",
    )
    return cfg


def _two_vitest_state(repo: Path) -> dict:
    return {
        "repo_root": str(repo),
        "audit_dir": str(repo / "audit"),
        "file_counter": 0,
        "issue_number": 4696,
        "iteration_count": 0,
        "max_iterations": 3,
        "coverage_target": 90,
        "skip_e2e": True,
        "full_suite_validated": False,
        "test_files": [str(repo / "web" / "tests" / "app.test.ts")],
        "implementation_files": [str(repo / "web" / "src" / "app.ts")],
        "framework_configs": [
            {"framework": TestFramework.VITEST.value, "working_directory": "web"},
        ],
        "gate_only_framework_configs": [
            {
                "framework": TestFramework.VITEST.value,
                "working_directory": "companion/web",
            },
        ],
    }


class TestVitestEmptyFullSuiteGate4696:
    """#4696 T1–T4: empty Vitest project handling at N5 and report recording."""

    def test_t1_empty_second_vitest_project_passes_without_running_vitest(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """T1 (R1, R2, AC1): second Vitest project matches no files -> skipped, logged, Vitest runs for first only."""
        repo = tmp_path / "repo"
        _write_vitest_config(repo / "web", "['tests/**/*.test.ts']")
        (repo / "web" / "tests").mkdir(parents=True)
        (repo / "web" / "tests" / "app.test.ts").write_text("test('ok', () => {});\n", encoding="utf-8")
        (repo / "web" / "src").mkdir(parents=True)
        (repo / "web" / "src" / "app.ts").write_text("export const x = 1;\n", encoding="utf-8")

        # Companion project whose configured include matches no file in this tree.
        _write_vitest_config(repo / "companion" / "web", "['tests/**/*.test.ts']")
        (repo / "audit").mkdir(parents=True)

        invocations: list[tuple[str | None, list[str] | None]] = []

        def fake_get_runner(
            framework: TestFramework,
            repo_root: str,
            working_directory: str | None = None,
        ) -> _FakeVitestRunner:
            return _FakeVitestRunner(working_directory, invocations)

        monkeypatch.setattr(verify_phases, "get_runner", fake_get_runner)
        monkeypatch.setattr(
            verify_phases,
            "_changed_source_lines",
            lambda state, fw, cfg: {},
        )
        monkeypatch.setattr(verify_phases, "_snapshot_untracked", lambda root: set())
        monkeypatch.setattr(verify_phases, "_remove_test_run_droppings", lambda root, before: None)
        monkeypatch.setattr(verify_phases, "_preserve_visual_samples", lambda root, audit: (None, []))
        monkeypatch.setattr(verify_phases, "log_workflow_execution", lambda **kw: None)

        state = _two_vitest_state(repo)
        res = verify_phases.verify_green_phase(state)
        out = capsys.readouterr().out

        assert res.get("error_message", "") == "", res
        assert res["full_suite_validated"] is True
        assert res["next_node"] == "N7_finalize"
        # Vitest ran for `web` (targeted + full suite), never for `companion/web`.
        invoked_dirs = [wd for wd, _ in invocations]
        assert "web" in invoked_dirs
        assert "companion/web" not in invoked_dirs
        # Printed and recorded exact R2 message naming project and globs.
        expected_note = (
            "no test files: vitest (companion/web) includes tests/**/*.test.ts, "
            "which match no file in this tree"
        )
        assert expected_note in out
        assert expected_note in res.get("full_suite_skipped_projects", [])

    def test_t2_non_empty_project_collecting_zero_tests_still_halts_3087(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """T2 (R3, AC2): matching test file exists but Vitest collects 0 tests -> #3087 halt fires."""
        repo = tmp_path / "repo"
        _write_vitest_config(repo / "companion" / "web", "['tests/**/*.test.ts']")
        (repo / "companion" / "web" / "tests").mkdir(parents=True)
        (repo / "companion" / "web" / "tests" / "broken.test.ts").write_text(
            "throw new Error('syntax/import failure');\n", encoding="utf-8"
        )

        invocations: list[tuple[str | None, list[str] | None]] = []
        zero_result = {
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "total": 0,
            "exit_code": 1,
            "raw_output": "Failed to load broken.test.ts\n",
        }
        monkeypatch.setattr(
            verify_phases,
            "get_runner",
            lambda fw, root, working_directory=None: _FakeVitestRunner(
                working_directory, invocations, full_suite_result=zero_result
            ),
        )
        monkeypatch.setattr(verify_phases, "_snapshot_untracked", lambda root: set())
        monkeypatch.setattr(verify_phases, "_remove_test_run_droppings", lambda root, before: None)
        monkeypatch.setattr(verify_phases, "_preserve_visual_samples", lambda root, audit: (None, []))

        skipped: list[str] = []
        gate = verify_phases._full_suite_gate(
            {"audit_dir": ""},
            repo,
            TestFramework.VITEST,
            {"framework": TestFramework.VITEST.value, "working_directory": "companion/web"},
            iteration_count=0,
            max_iterations=3,
            skipped_projects=skipped,
        )

        assert gate is not None
        assert gate["full_suite_validated"] is False
        assert gate["next_node"] == "end"
        assert "collected 0 tests" in gate["error_message"]
        assert "#3087" in gate["error_message"]
        assert ("companion/web", None) in invocations
        assert skipped == []

    @pytest.mark.parametrize(
        "config_body",
        [
            (
                "import { defineConfig } from 'vitest/config';\n"
                "import { sharedGlobs } from './shared';\n"
                "export default defineConfig({ test: { include: sharedGlobs } });\n"
            ),
            (
                "import { defineConfig } from 'vitest/config';\n"
                "const getGlobs = () => ['tests/**/*.test.ts'];\n"
                "export default defineConfig({ test: { include: getGlobs() } });\n"
            ),
            "export default defineConfig({ test: { include: [ broken syntax\n",
        ],
    )
    def test_t3_unresolvable_include_runs_vitest_as_today(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        config_body: str,
    ) -> None:
        """T3 (R4, AC3): computed/imported/unparseable include is not treated as empty; Vitest runs."""
        repo = tmp_path / "repo"
        proj = repo / "companion" / "web"
        proj.mkdir(parents=True)
        (proj / "vitest.config.ts").write_text(config_body, encoding="utf-8")

        res = try_resolve_vitest_locations(proj, label="vitest (companion/web)")
        assert res.locations is None
        assert res.error is not None

        invocations: list[tuple[str | None, list[str] | None]] = []
        zero_result = {
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "total": 0,
            "exit_code": 1,
            "raw_output": "No test files found\n",
        }
        monkeypatch.setattr(
            verify_phases,
            "get_runner",
            lambda fw, root, working_directory=None: _FakeVitestRunner(
                working_directory, invocations, full_suite_result=zero_result
            ),
        )
        monkeypatch.setattr(verify_phases, "_snapshot_untracked", lambda root: set())
        monkeypatch.setattr(verify_phases, "_remove_test_run_droppings", lambda root, before: None)
        monkeypatch.setattr(verify_phases, "_preserve_visual_samples", lambda root, audit: (None, []))

        skipped: list[str] = []
        gate = verify_phases._full_suite_gate(
            {"audit_dir": ""},
            repo,
            TestFramework.VITEST,
            {"framework": TestFramework.VITEST.value, "working_directory": "companion/web"},
            iteration_count=0,
            max_iterations=3,
            skipped_projects=skipped,
        )

        # Vitest was actually invoked and #3087 decided the outcome.
        assert ("companion/web", None) in invocations
        assert gate is not None
        assert gate["full_suite_validated"] is False
        assert "#3087" in gate["error_message"]
        assert skipped == []

    def test_t4_implementation_report_lists_skipped_project_through_finalize(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """T4 (R5, AC4): skipped project appears in implementation report (direct & N4b->N5->N7 lifecycle)."""
        repo = tmp_path / "repo"
        repo.mkdir()
        lld = repo / "docs" / "llds" / "active" / "4696-lld.md"
        lld.parent.mkdir(parents=True)
        lld.write_text("# LLD\n\n## 3. Requirements\n\n1. Skip empty Vitest projects.\n", encoding="utf-8")
        completeness: CompletenessResult = {
            "verdict": "PASS",
            "issues": [],
            "ast_analysis_ms": 5,
            "gemini_review_ms": None,
        }
        skipped_note = (
            "no test files: vitest (companion/web) includes tests/**/*.test.ts, "
            "which match no file in this tree"
        )

        # Direct generation (e.g. N4b after N5 already ran).
        direct_path = generate_implementation_report(
            issue_number=4696,
            lld_path=lld,
            implementation_files=[repo / "web" / "src" / "app.ts"],
            completeness_result=completeness,
            repo_root=repo,
            full_suite_skipped_projects=[skipped_note],
        )
        direct_text = direct_path.read_text(encoding="utf-8")
        assert "## Full-Suite Skipped Projects" in direct_text
        assert skipped_note in direct_text

        # Realistic N4b (before N5) -> N5 (discovers skip) -> N7 finalize lifecycle.
        n4b_report = generate_implementation_report(
            issue_number=4697,
            lld_path=lld,
            implementation_files=[repo / "web" / "src" / "app.ts"],
            completeness_result=completeness,
            repo_root=repo,
        )
        assert skipped_note not in n4b_report.read_text(encoding="utf-8")

        audit_dir = repo / "docs" / "lineage" / "active" / "4697"
        audit_dir.mkdir(parents=True)
        monkeypatch.setattr(finalize_mod, "log_workflow_execution", lambda **kw: None)
        monkeypatch.setattr(finalize_mod, "move_lineage_to_done", lambda ad, rr: ad)

        fin_state = {
            "issue_number": 4697,
            "repo_root": str(repo),
            "audit_dir": str(audit_dir),
            "lld_path": str(lld),
            "test_files": ["web/tests/app.test.ts"],
            "implementation_files": ["web/src/app.ts"],
            "implementation_report_path": str(n4b_report),
            "green_phase_output": "2 passed in 0.10s\n",
            "coverage_achieved": 100.0,
            "coverage_target": 90,
            "iteration_count": 1,
            "skip_e2e": True,
            "workflow_success": True,
            "full_suite_skipped_projects": [skipped_note],
        }
        fin_res = finalize_mod.finalize(fin_state)
        assert fin_res.get("error_message", "") == ""

        # Implementation report was archived to done/ WITH the skipped project section.
        done_impl = repo / "docs" / "reports" / "done" / "4697-implementation-report.md"
        assert done_impl.is_file()
        done_impl_text = done_impl.read_text(encoding="utf-8")
        assert "## Full-Suite Skipped Projects" in done_impl_text
        assert skipped_note in done_impl_text

        # Test report also names the skipped project.
        test_report = Path(fin_res["test_report_path"])
        assert test_report.is_file()
        assert skipped_note in test_report.read_text(encoding="utf-8")

    def test_vitest_default_include_used_when_no_config_present(self, tmp_path: Path) -> None:
        """R1: Vitest project without config uses Vitest's default include globs."""
        proj = tmp_path / "app"
        proj.mkdir()
        locs = resolve_vitest_locations(proj, label="vitest (app)")
        assert locs.matching_files() == []

        (proj / "src").mkdir()
        spec = proj / "src" / "math.spec.ts"
        spec.write_text("test('a', () => {});\n", encoding="utf-8")
        assert locs.matching_files() == [spec]


class TestFrameworkAwareTestProtection4697:
    """#4697 T1–T2: nested Vitest and pytest suites are protected equally; unreadable config halts."""

    @staticmethod
    def _make_dual_repo(tmp_path: Path) -> Path:
        repo = tmp_path / "repo"
        _write_vitest_config(repo / "web", "['tests/**/*.test.ts']")
        (repo / "web" / "tests").mkdir(parents=True)
        (repo / "web" / "src").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        (repo / "audit").mkdir(parents=True)

        (repo / "web" / "tests" / "x.test.ts").write_text(
            BIG + "test('x', () => { expect(1).toBe(1); });\n", encoding="utf-8"
        )
        (repo / "web" / "src" / "app.ts").write_text(
            BIG + "export function answer() { return 0; }\n", encoding="utf-8"
        )
        (repo / "tests" / "test_y.py").write_text(
            BIG_PY + "def test_y():\n    assert True\n", encoding="utf-8"
        )
        return repo

    def test_t1_failed_patch_refuses_regeneration_for_both_nested_vitest_and_pytest(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """T1 (R1, R2, AC1): attempted whole-file regeneration of web/tests/x.test.ts or tests/test_y.py is refused."""
        repo = self._make_dual_repo(tmp_path)
        before_ts = (repo / "web" / "tests" / "x.test.ts").read_bytes()
        before_py = (repo / "tests" / "test_y.py").read_bytes()

        regenerated: list[str] = []

        def failing_edit(filepath: str, **kwargs: object) -> edit_script_fix.EditScriptOutcome:
            return edit_script_fix.EditScriptOutcome(
                None, failures=["block 1: SEARCH text not found"]
            )

        def fake_regen(filepath: str, **kwargs: object) -> tuple[str, bool]:
            regenerated.append(filepath)
            return "// regenerated\n", True

        corpus = (
            "FAIL web/tests/x.test.ts > x\n"
            "  at web/tests/x.test.ts:10:5\n"
            "  at web/src/app.ts:5:3\n"
            "FAILED tests/test_y.py::test_y\n"
            "  tests/test_y.py:10: in test_y\n"
        )
        state = {
            "repo_root": str(repo),
            "lld_content": "## 2.1 Files\n",
            "files_to_modify": [
                {"path": "web/src/app.ts", "change_type": "Modify"},
                {"path": "web/tests/x.test.ts", "change_type": "Modify"},
                {"path": "tests/test_y.py", "change_type": "Modify"},
            ],
            "test_files": ["web/tests/x.test.ts", "tests/test_y.py"],
            "framework_configs": [
                {"framework": TestFramework.VITEST.value, "working_directory": "web"},
                {"framework": TestFramework.PYTEST.value, "working_directory": "."},
            ],
            "iteration_count": 1,
            "test_failure_summary": corpus,
            "audit_dir": str(repo / "audit"),
        }
        with (
            patch.object(orchestrator, "try_edit_script_fix", failing_edit),
            patch.object(orchestrator, "generate_file_with_retry", fake_regen),
            patch.object(orchestrator, "validate_files_to_modify", return_value=[]),
            patch.object(orchestrator, "record_iteration_cost", return_value=0),
            patch.object(orchestrator, "get_cumulative_cost", return_value=0.0),
        ):
            orchestrator.implement_code(state)

        out = capsys.readouterr().out
        assert "web/tests/x.test.ts" not in regenerated
        assert "tests/test_y.py" not in regenerated
        assert "web/src/app.ts" in regenerated
        assert (repo / "web" / "tests" / "x.test.ts").read_bytes() == before_ts
        assert (repo / "tests" / "test_y.py").read_bytes() == before_py
        assert out.count("patch failed on a test file; left unchanged") == 2

    def test_t1_freeze_tests_protects_nested_vitest_and_pytest_equally(
        self, tmp_path: Path
    ) -> None:
        """T1 (R1, R2, AC1): freeze_tests=True skips rewriting web/tests/x.test.ts and tests/test_y.py."""
        repo = self._make_dual_repo(tmp_path)
        before_ts = (repo / "web" / "tests" / "x.test.ts").read_bytes()
        before_py = (repo / "tests" / "test_y.py").read_bytes()

        regenerated: list[str] = []

        def fake_regen(filepath: str, **kwargs: object) -> tuple[str, bool]:
            regenerated.append(filepath)
            return "// rewritten impl\n", True

        state = {
            "repo_root": str(repo),
            "lld_content": "## 2.1 Files\n",
            "files_to_modify": [
                {"path": "web/src/app.ts", "change_type": "Modify"},
                {"path": "web/tests/x.test.ts", "change_type": "Modify"},
                {"path": "tests/test_y.py", "change_type": "Modify"},
            ],
            "test_files": [],
            "framework_configs": [
                {"framework": TestFramework.VITEST.value, "working_directory": "web"},
                {"framework": TestFramework.PYTEST.value, "working_directory": "."},
            ],
            "freeze_tests": True,
            "iteration_count": 1,
            "test_failure_summary": "",
            "audit_dir": str(repo / "audit"),
        }
        with (
            patch.object(orchestrator, "generate_file_with_retry", fake_regen),
            patch.object(orchestrator, "validate_files_to_modify", return_value=[]),
            patch.object(orchestrator, "record_iteration_cost", return_value=0),
            patch.object(orchestrator, "get_cumulative_cost", return_value=0.0),
        ):
            orchestrator.implement_code(state)

        assert "web/tests/x.test.ts" not in regenerated
        assert "tests/test_y.py" not in regenerated
        assert "web/src/app.ts" in regenerated
        assert (repo / "web" / "tests" / "x.test.ts").read_bytes() == before_ts
        assert (repo / "tests" / "test_y.py").read_bytes() == before_py

    def test_matcher_respects_custom_vitest_include_and_pytest_testpaths(
        self, tmp_path: Path
    ) -> None:
        """R1: protection follows configured globs/testpaths, not top-level directory names."""
        repo = tmp_path / "repo"
        _write_vitest_config(repo / "frontend", "['specs/**/*.spec.ts']")
        (repo / "pyproject.toml").write_text(
            '[tool.pytest.ini_options]\ntestpaths = ["checks"]\npython_files = ["check_*.py"]\n',
            encoding="utf-8",
        )
        matcher = build_test_matcher(
            {
                "framework_configs": [
                    {"framework": TestFramework.VITEST.value, "working_directory": "frontend"},
                    {"framework": TestFramework.PYTEST.value, "working_directory": "."},
                ],
                "test_files": [],
            },
            repo,
        )
        assert matcher.is_protected_test_file("frontend/specs/auth.spec.ts") is True
        assert matcher.is_protected_test_file("frontend/src/auth.ts") is False
        assert matcher.is_protected_test_file("checks/check_api.py") is True
        assert matcher.is_protected_test_file("src/api.py") is False

    def test_t2_unreadable_vitest_config_stops_n4_loudly_naming_framework(
        self, tmp_path: Path
    ) -> None:
        """T2 (R3, AC2): unreadable/computed Vitest include stops N4 loudly and names the framework."""
        repo = tmp_path / "repo"
        (repo / "web").mkdir(parents=True)
        (repo / "web" / "vitest.config.ts").write_text(
            "import { defineConfig } from 'vitest/config';\n"
            "import { globs } from './shared';\n"
            "export default defineConfig({ test: { include: globs } });\n",
            encoding="utf-8",
        )
        (repo / "web" / "src").mkdir(parents=True)
        (repo / "web" / "src" / "app.ts").write_text("export const a = 1;\n", encoding="utf-8")
        (repo / "audit").mkdir(parents=True)

        # Direct helper raises TestLocationError naming the framework.
        with pytest.raises(TestLocationError, match=r"vitest \(web\)"):
            build_test_matcher(
                {
                    "framework_configs": [
                        {"framework": TestFramework.VITEST.value, "working_directory": "web"},
                    ],
                },
                repo,
            )

        # N4 stops loudly with error_message naming the framework and calls no generator.
        called: list[str] = []
        state = {
            "repo_root": str(repo),
            "lld_content": "## 2.1 Files\n",
            "files_to_modify": [{"path": "web/src/app.ts", "change_type": "Modify"}],
            "test_files": [],
            "framework_configs": [
                {"framework": TestFramework.VITEST.value, "working_directory": "web"},
            ],
            "iteration_count": 1,
            "audit_dir": str(repo / "audit"),
        }
        with (
            patch.object(
                orchestrator,
                "generate_file_with_retry",
                lambda fp, **kw: (called.append(fp) or "", True),
            ),
            patch.object(orchestrator, "validate_files_to_modify", return_value=[]),
        ):
            res = orchestrator.implement_code(state)

        assert res["error_message"]
        assert "vitest (web)" in res["error_message"]
        assert called == []
