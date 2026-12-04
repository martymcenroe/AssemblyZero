"""Real Vitest end-to-end proof for the changed-line coverage gate (#4445).

Runs real `npx vitest run` with real `@vitest/coverage-v8` (installed once per
session into pytest's temp directory, matching `test_spec_typescript_bodies.py`)
against a real git repository containing TypeScript modules:

- T1 (R1): runs the exact Vitest coverage CLI command from #4445 (and the full
  gate threshold override flags) and confirms both `coverage/coverage-final.json`
  and `coverage/coverage-summary.json` are written with readable shapes.
- T2 (R2): changes executable lines in a real TypeScript module, runs N5
  (`verify_green_phase`) with the real `JestRunner` (no mock `npx`), and
  verifies that:
  1. a covered changed line (alongside erased TypeScript interface/type lines)
     passes N5 at 100% even when whole-file coverage is far below target,
  2. an uncovered changed line fails N5 with `uncovered_changed_lines` naming
     the exact TypeScript line numbers and routes to `N4c_augment_tests`, and
  3. a newly added TypeScript module not imported by any test is still reported
     via `--coverage.include` at 0% with its uncovered lines named.
- R3: confirms `require_dependencies(measure_coverage=True)` passes when
  `@vitest/coverage-v8` is installed and fails before launch when it is absent.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from assemblyzero.workflows.testing.coverage_report import read_istanbul_report
from assemblyzero.workflows.testing.framework_detector import TestFramework as Framework
from assemblyzero.workflows.testing.nodes.verify_phases import verify_green_phase
from assemblyzero.workflows.testing.runner_registry import get_runner

VITEST_WEB = {
    "framework": "vitest",
    "coverage_type": "line",
    "working_directory": "web",
}

has_node_and_npm = pytest.mark.skipif(
    shutil.which("npm") is None or shutil.which("node") is None or shutil.which("npx") is None,
    reason="node, npm, and npx are not available on this machine",
)

#: Untouched functions so whole-file coverage stays well below 95%.
BASE_MODULE = (
    "".join(
        f"export function untouched{n}(value: number): number {{\n"
        f"  const next = value + {n};\n"
        f"  return next;\n"
        f"}}\n"
        for n in range(40)
    )
    + "export function existing(value: number): number {\n"
    + "  return value + 1;\n"
    + "}\n"
)

BASE_TEST = """\
import { describe, expect, it } from "vitest";
import { existing } from "../src/engine";

describe("engine", () => {
  it("runs existing", () => {
    expect(existing(1)).toBe(2);
  });
});
"""


@pytest.fixture(scope="session")
def vitest_modules(tmp_path_factory) -> Path:
    """Real vitest + @vitest/coverage-v8 node_modules, installed once per session."""
    where = tmp_path_factory.mktemp("vitest-coverage")
    result = subprocess.run(
        [
            "npm",
            "install",
            "--no-save",
            "--no-audit",
            "--no-fund",
            "--silent",
            "vitest@4",
            "@vitest/coverage-v8@4",
        ],
        cwd=str(where),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if result.returncode != 0:
        pytest.skip(f"vitest + @vitest/coverage-v8 could not be installed: {result.stderr.strip()[-300:]}")
    return where / "node_modules"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=str(root),
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _make_vitest_repo(tmp_path: Path, modules: Path | None, *, with_strict_thresholds: bool = True) -> Path:
    root = tmp_path / "target"
    web = root / "web"
    (web / "src").mkdir(parents=True)
    (web / "tests").mkdir(parents=True)
    (root / ".gitignore").write_text("node_modules/\ncoverage/\n.assemblyzero/\n", encoding="utf-8")
    (web / "package.json").write_text(
        json.dumps(
            {
                "name": "real-vitest-target",
                "private": True,
                "type": "module",
                "scripts": {"test": "vitest run"},
            }
        ),
        encoding="utf-8",
    )
    thresholds = (
        "      thresholds: { lines: 99, functions: 99, branches: 99, statements: 99 },\n"
        if with_strict_thresholds
        else ""
    )
    (web / "vitest.config.ts").write_text(
        "import { defineConfig } from 'vitest/config';\n"
        "export default defineConfig({\n"
        "  test: {\n"
        "    coverage: {\n"
        "      provider: 'v8',\n"
        f"{thresholds}"
        "    },\n"
        "  },\n"
        "});\n",
        encoding="utf-8",
    )
    (web / "src" / "engine.ts").write_text(BASE_MODULE, encoding="utf-8")
    (web / "tests" / "engine.test.ts").write_text(BASE_TEST, encoding="utf-8")

    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "T")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "base")
    _git(root, "switch", "-c", "issue-4445")

    if modules is not None:
        (web / "node_modules").symlink_to(modules, target_is_directory=True)
    return root


def _append(path: Path, text: str) -> int:
    before = path.read_text(encoding="utf-8")
    path.write_text(before + text, encoding="utf-8")
    return before.count("\n") + 1


def _n5_state(root: Path, **overrides) -> dict:
    state = {
        "issue_number": 4445,
        "repo_root": str(root),
        "base_branch": "main",
        "test_files": [str(root / "web" / "tests" / "engine.test.ts")],
        "implementation_files": [str(root / "web" / "src" / "engine.ts")],
        "coverage_target": 95,
        "audit_dir": "",
        "file_counter": 0,
        "iteration_count": 0,
        "max_iterations": 5,
        "skip_e2e": True,
        "previous_coverage": -1.0,
        "previous_passed": -1,
        "framework_config": VITEST_WEB,
        "framework_configs": [VITEST_WEB],
    }
    state.update(overrides)
    return state


@has_node_and_npm
class TestRealVitestChangedLineCoverage:
    """Real Vitest + @vitest/coverage-v8 verification (#4445)."""

    def test_t1_real_vitest_writes_both_coverage_reports(self, tmp_path, vitest_modules):
        """T1 (R1): exact CLI command from #4445 writes both coverage-final.json and coverage-summary.json."""
        root = _make_vitest_repo(tmp_path, vitest_modules, with_strict_thresholds=False)
        web = root / "web"

        # R3: confirm provider is installed before launching the coverage run.
        runner = get_runner(Framework.VITEST, str(root), working_directory="web")
        runner.require_dependencies(measure_coverage=True)

        cmd = [
            "npx",
            "vitest",
            "run",
            "--reporter=json",
            "--coverage.enabled=true",
            "--coverage.reporter=json-summary",
            "--coverage.reporter=json",
            "--coverage.reportsDirectory=coverage",
            "--coverage.thresholds.lines=0",
        ]
        result = subprocess.run(
            cmd,
            cwd=str(web),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, f"vitest failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"

        summary_path = web / "coverage" / "coverage-summary.json"
        final_path = web / "coverage" / "coverage-final.json"
        assert summary_path.is_file(), f"missing {summary_path}; coverage dir: {list((web / 'coverage').glob('*'))}"
        assert final_path.is_file(), f"missing {final_path}; coverage dir: {list((web / 'coverage').glob('*'))}"

        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        assert isinstance(summary["total"]["lines"]["pct"], (int, float))

        parsed = read_istanbul_report(final_path, root, web)
        assert "web/src/engine.ts" in parsed
        assert parsed["web/src/engine.ts"].hits, "expected per-line hits for web/src/engine.ts"

    def test_t2_covered_changed_line_passes_n5_with_real_vitest(self, tmp_path, vitest_modules):
        """T2 (R2, covered): covered changed TypeScript lines pass N5 at 100% despite strict whole-file thresholds."""
        root = _make_vitest_repo(tmp_path, vitest_modules, with_strict_thresholds=True)
        engine = root / "web" / "src" / "engine.ts"
        test_file = root / "web" / "tests" / "engine.test.ts"

        first_new = _append(
            engine,
            "export interface ScaleInput {\n"
            "  value: number;\n"
            "}\n"
            "export function addedCovered(input: ScaleInput): number {\n"
            "  const doubled = input.value * 2;\n"
            "  return doubled + 1;\n"
            "}\n",
        )
        test_file.write_text(
            'import { describe, expect, it } from "vitest";\n'
            'import { addedCovered, existing } from "../src/engine";\n\n'
            'describe("engine", () => {\n'
            '  it("runs existing", () => { expect(existing(1)).toBe(2); });\n'
            '  it("covers added", () => { expect(addedCovered({ value: 3 })).toBe(7); });\n'
            "});\n",
            encoding="utf-8",
        )

        outcome = verify_green_phase(_n5_state(root))
        assert outcome.get("error_message", "") == "", f"unexpected N5 error: {outcome}"
        assert outcome["next_node"] != "N4c_augment_tests"
        assert outcome["coverage_achieved"] == pytest.approx(100.0)
        assert first_new > 100
        # Coverage reports were cleaned up after reading.
        assert not (root / "web" / "coverage" / "coverage-final.json").exists()
        assert not (root / "web" / "coverage" / "coverage-summary.json").exists()

    def test_t2_uncovered_changed_line_is_named_accurately_by_real_vitest(self, tmp_path, vitest_modules):
        """T2 (R2, uncovered): an uncovered changed TypeScript line is named by its exact line number in N5."""
        root = _make_vitest_repo(tmp_path, vitest_modules, with_strict_thresholds=True)
        engine = root / "web" / "src" / "engine.ts"
        test_file = root / "web" / "tests" / "engine.test.ts"

        first_new = _append(
            engine,
            "export function addedWithBranch(x: number): number {\n"
            "  if (x < 0) {\n"
            "    const fallback = -x;\n"
            "    return fallback;\n"
            "  }\n"
            "  return x + 10;\n"
            "}\n",
        )
        uncovered_const_line = first_new + 2
        uncovered_return_line = first_new + 3

        test_file.write_text(
            'import { describe, expect, it } from "vitest";\n'
            'import { addedWithBranch, existing } from "../src/engine";\n\n'
            'describe("engine", () => {\n'
            '  it("runs existing", () => { expect(existing(1)).toBe(2); });\n'
            '  it("hits positive branch only", () => { expect(addedWithBranch(5)).toBe(15); });\n'
            "});\n",
            encoding="utf-8",
        )

        outcome = verify_green_phase(_n5_state(root))
        assert outcome.get("error_message", "") == "", f"unexpected N5 error: {outcome}"
        assert outcome["next_node"] == "N4c_augment_tests"
        assert outcome["coverage_achieved"] == pytest.approx(50.0)
        assert outcome["uncovered_changed_lines"] == {
            "web/src/engine.ts": [uncovered_const_line, uncovered_return_line],
        }
        assert f"web/src/engine.ts: {uncovered_const_line}-{uncovered_return_line}" in outcome["test_failure_summary"]

    def test_t2_unimported_new_ts_module_is_measured_at_zero_by_real_vitest(self, tmp_path, vitest_modules):
        """T2 (R2, unimported): a new changed TS module no test loads reads 0% uncovered via --coverage.include."""
        root = _make_vitest_repo(tmp_path, vitest_modules, with_strict_thresholds=True)
        unimported = root / "web" / "src" / "unimported.ts"
        unimported.write_text(
            "export function neverCalled(x: number): number {\n"
            "  const doubled = x * 2;\n"
            "  return doubled;\n"
            "}\n",
            encoding="utf-8",
        )
        state = _n5_state(
            root,
            implementation_files=[str(root / "web" / "src" / "engine.ts"), str(unimported)],
        )
        outcome = verify_green_phase(state)
        assert outcome.get("error_message", "") == "", f"unexpected N5 error: {outcome}"
        assert outcome["next_node"] == "N4c_augment_tests"
        assert outcome["coverage_achieved"] == pytest.approx(0.0)
        assert "web/src/unimported.ts" in outcome["uncovered_changed_lines"]
        assert outcome["uncovered_changed_lines"]["web/src/unimported.ts"]

    def test_r3_missing_coverage_provider_halts_before_launch(self, tmp_path):
        """R3: a Vitest project without a coverage provider halts in preflight before launching."""
        root = _make_vitest_repo(tmp_path, modules=None)
        web = root / "web"
        (web / "node_modules" / ".bin").mkdir(parents=True)
        (web / "node_modules" / ".bin" / "vitest").write_text("", encoding="utf-8")

        runner = get_runner(Framework.VITEST, str(root), working_directory="web")
        with pytest.raises(OSError) as exc:
            runner.require_dependencies(measure_coverage=True)
        assert "@vitest/coverage-v8" in str(exc.value)
