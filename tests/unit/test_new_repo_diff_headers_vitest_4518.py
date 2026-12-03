"""Regression tests for #4518, #4559, and #4488.

- #4518: tools/new_repo.py::create_python_project regenerates poetry.lock after
  its final edit to pyproject.toml (both with and without the PyPI scaffold),
  so `poetry check --lock` exits 0 on the initial commit; a failed `poetry lock`
  reports an error, alerts, and returns False.
- #4559: assemblyzero/utils/diff_headers.py reads diff headers indented inside
  fenced markdown diff blocks (e.g., 3 spaces under a list item) by stripping
  up to the fence's own indentation first, while leaving look-alike prose
  outside a fence untouched.
- #4488: a Python-only run on a two-framework (pytest + Vitest) target whose
  web/ Vitest has no coverage provider passes the full-suite gate without
  halting, while a run with Vitest test files or changed TypeScript source
  halts naming the missing coverage provider.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import new_repo

from assemblyzero.utils.diff_headers import with_header_paths
from assemblyzero.workflows.testing import framework_detector as fd
from assemblyzero.workflows.testing.framework_detector import TestFramework
from assemblyzero.workflows.testing.nodes import verify_phases as vp
from assemblyzero.workflows.testing.nodes.load_lld import load_lld
from assemblyzero.workflows.testing.runners import base_runner, jest_runner

# ---------------------------------------------------------------------------
# #4518: create_python_project regenerates poetry.lock after final pyproject edit
# ---------------------------------------------------------------------------


_SAMPLE_INIT_PYPROJECT = (
    "[project]\n"
    'name = "demo-pkg"\n'
    'version = "0.1.0"\n'
    'description = ""\n'
    'license = {text = "MIT"}\n'
    'requires-python = "^3.12"\n'
    "dependencies = []\n"
    "\n"
    "[build-system]\n"
    'requires = ["poetry-core>=2.0.0,<3.0.0"]\n'
    'build-backend = "poetry.core.masonry.api"\n'
)


class TestNewRepoPoetryLock4518:
    @pytest.mark.parametrize("enable_pypi", [False, True], ids=["no-pypi", "with-pypi"])
    def test_t1_poetry_lock_runs_after_final_pyproject_mutation(
        self, tmp_path: Path, monkeypatch, enable_pypi: bool
    ) -> None:
        """T1 (R1): poetry lock runs after the last write to pyproject.toml."""
        project = tmp_path / f"demo-{enable_pypi}"
        project.mkdir()
        (project / "LICENSE").write_text("MIT\n", encoding="utf-8")

        events: list[tuple[str, str]] = []

        def fake_run(cmd, cwd=None, check=False, timeout=60):
            events.append(("cmd", " ".join(cmd[:2])))
            if cmd[:2] == ["poetry", "init"]:
                (Path(cwd) / "pyproject.toml").write_text(
                    _SAMPLE_INIT_PYPROJECT, encoding="utf-8"
                )
            elif cmd[:2] == ["poetry", "lock"]:
                text = (Path(cwd) / "pyproject.toml").read_text(encoding="utf-8")
                events.append(("pyproject_at_lock", text))
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(new_repo, "run_command", fake_run)

        ok = new_repo.create_python_project(
            project, "demo-pkg", "mit", enable_pypi=enable_pypi, github_user="owner"
        )

        assert ok is True
        cmds = [val for kind, val in events if kind == "cmd"]
        assert cmds == ["poetry init", "poetry add", "poetry lock"]
        pyproject_at_lock = next(
            val for kind, val in events if kind == "pyproject_at_lock"
        )
        final_pyproject = (project / "pyproject.toml").read_text(encoding="utf-8")
        assert pyproject_at_lock == final_pyproject
        assert "[tool.pytest.ini_options]" in pyproject_at_lock
        assert ('[tool.poetry.scripts]' in pyproject_at_lock) is enable_pypi

    @pytest.mark.skipif(shutil.which("poetry") is None, reason="poetry not installed")
    @pytest.mark.parametrize("enable_pypi", [False, True], ids=["no-pypi", "with-pypi"])
    def test_t1_real_poetry_check_lock_exits_zero_after_bootstrap(
        self, tmp_path: Path, monkeypatch, enable_pypi: bool
    ) -> None:
        """T1 (R1, real poetry): offline poetry init + poetry lock after all
        pyproject edits passes `poetry check --lock` with exit 0."""
        project = tmp_path / f"lockcheck-{enable_pypi}"
        project.mkdir()
        (project / "LICENSE").write_text("MIT\n", encoding="utf-8")

        clean_env = dict(os.environ)
        clean_env.pop("VIRTUAL_ENV", None)

        def offline_run(cmd, cwd=None, check=False, timeout=60):
            # Stub only `poetry add` so the test stays offline; run real
            # `poetry init` and `poetry lock` against the real pyproject.toml.
            if cmd[:2] == ["poetry", "add"]:
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
            return subprocess.run(
                cmd,
                cwd=cwd,
                check=check,
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=timeout,
            )

        monkeypatch.setattr(new_repo, "run_command", offline_run)

        ok = new_repo.create_python_project(
            project,
            f"lockcheck-{str(enable_pypi).lower()}",
            "mit",
            enable_pypi=enable_pypi,
            github_user="owner",
        )
        assert ok is True
        assert (project / "poetry.lock").is_file()

        chk = subprocess.run(
            ["poetry", "-C", str(project), "check", "--lock"],
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=60,
            check=False,
        )
        assert chk.returncode == 0, chk.stdout + "\n" + chk.stderr

    def test_t2_failed_poetry_lock_reports_error_alerts_and_returns_false(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts
    ) -> None:
        """T2 (R2): failed poetry lock reports diagnostic, alerts, and returns False."""
        project = tmp_path / "broken-lock"
        project.mkdir()

        def fake_run(cmd, cwd=None, check=False, timeout=60):
            if cmd[:2] == ["poetry", "init"]:
                (Path(cwd) / "pyproject.toml").write_text(
                    _SAMPLE_INIT_PYPROJECT, encoding="utf-8"
                )
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
            if cmd[:2] == ["poetry", "lock"]:
                return subprocess.CompletedProcess(
                    args=cmd, returncode=1, stdout="", stderr="SolverProblemError: lock failed"
                )
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(new_repo, "run_command", fake_run)

        ok = new_repo.create_python_project(
            project, "broken-lock", "mit", enable_pypi=False
        )

        assert ok is False
        err = capsys.readouterr().err
        assert "poetry lock" in err
        assert "lock failed" in err
        assert len(operator_alerts) == 1
        assert "poetry lock" in operator_alerts[0]["what"]


# ---------------------------------------------------------------------------
# #4559: indented diff headers inside markdown list fenced blocks
# ---------------------------------------------------------------------------


_INDENTED_SPEC = """# 12 - Ledger totals

**Status:** APPROVED

## 2. Files to Implement

| Order | File | Change Type | Description |
|-------|------|-------------|-------------|
| 1 | `web/src/ledger.ts` | Modify | The ledger |
| 2 | `web/tests/replay.test.ts` | Modify | Its tests |

## 3. Requirements

1. REQ-1: The ledger sums its entries.

## 6. Change Instructions

1. Update the test file:

   ```diff
   --- a/web/tests/replay.test.ts
   +++ b/web/tests/replay.test.ts
   @@ -1,3 +1,4 @@
    import { describe, it, expect } from "vitest";
   +import { total } from "../src/ledger";
   ```

## 10. Test Plan

### test_the_ledger_sums_its_entries
Verify that the ledger sums its entries.
Requirement: REQ-1
"""


class TestIndentedDiffHeaders4559:
    def test_t1_indented_diff_fence_under_list_item_resolves_unprefixed_path(
        self, tmp_path: Path
    ) -> None:
        """T1 (R1): ```diff indented 3 spaces under a list item resolves cleanly."""
        web = tmp_path / "web"
        (web / "tests").mkdir(parents=True)
        (web / "package.json").write_text(
            json.dumps({
                "scripts": {"test": "vitest run"},
                "devDependencies": {"vitest": "^2.1.0"},
            }),
            encoding="utf-8",
        )
        spec_path = tmp_path / "spec-12.md"
        spec_path.write_text(_INDENTED_SPEC, encoding="utf-8")

        assert fd.named_js_test_paths(_INDENTED_SPEC) == ["web/tests/replay.test.ts"]

        result = load_lld(
            {"issue_number": 12, "repo_root": str(tmp_path), "lld_path": str(spec_path)}
        )
        assert result.get("error_message", "") == ""
        assert [(c["framework"], c["working_directory"]) for c in result["framework_configs"]] == [
            ("vitest", "web"),
        ]

    def test_t1_indented_diff_git_header_and_tilde_fence_also_dedent(self) -> None:
        text = (
            "1. Rename file:\n\n"
            "   ~~~diff\n"
            "   diff --git a/web/tests/old.test.ts b/web/tests/new.test.ts\n"
            "   ~~~\n"
        )
        assert fd.named_js_test_paths(text) == [
            "web/tests/old.test.ts",
            "web/tests/new.test.ts",
        ]

    def test_t2_prose_line_beginning_with_dashes_outside_fence_yields_no_header_path(
        self,
    ) -> None:
        """T2 (R2): prose beginning `--- a/x.ts` outside any fence is untouched."""
        prose = "--- a/x.ts\n"
        assert with_header_paths(prose) == prose
        assert fd.named_js_test_paths(prose) == []

        indented_prose = "   --- a/web/tests/x.test.ts\n   +++ b/web/tests/x.test.ts\n"
        assert with_header_paths(indented_prose) == indented_prose

        non_diff_fence = (
            "   ```python\n"
            "   --- a/web/tests/x.test.ts\n"
            "   +++ b/web/tests/x.test.ts\n"
            "   ```\n"
        )
        assert with_header_paths(non_diff_fence) == non_diff_fence


# ---------------------------------------------------------------------------
# #4488: two-framework Python + Vitest (no coverage provider in web/)
# ---------------------------------------------------------------------------


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _two_framework_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "two-fw"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("def ok():\n    return True\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_app.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")

    web = repo / "web"
    (web / "src").mkdir(parents=True)
    (web / "tests").mkdir(parents=True)
    (web / "src" / "ui.ts").write_text("export const x = 1;\n", encoding="utf-8")
    (web / "tests" / "ui.test.ts").write_text("// test\n", encoding="utf-8")
    (web / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "^2.1.0"}}),
        encoding="utf-8",
    )
    (web / "node_modules" / ".bin").mkdir(parents=True)
    (web / "node_modules" / ".bin" / "vitest").write_text("", encoding="utf-8")
    # Deliberately NO @vitest/coverage-v8 or @vitest/coverage-istanbul

    _git(repo, "add", "pyproject.toml", "src", "tests", "web/src", "web/tests", "web/package.json")
    _git(repo, "commit", "-qm", "base")
    return repo


_PYTEST_CFG = {"framework": "pytest", "coverage_type": "line", "working_directory": "."}
_VITEST_CFG = {"framework": "vitest", "coverage_type": "line", "working_directory": "web"}


class TestTwoFrameworkVitestWithoutProvider4488:
    def test_t1_python_only_run_passes_vitest_full_suite_gate_without_provider(
        self, tmp_path: Path
    ) -> None:
        """T1 (R1): Python-only run on target whose web/ Vitest has no provider
        passes preflight and runs Vitest's whole suite at the gate."""
        repo = _two_framework_repo(tmp_path)
        legs = [
            vp._Leg(_PYTEST_CFG, TestFramework.PYTEST, ".", ("tests/test_app.py",)),
            vp._Leg(_VITEST_CFG, TestFramework.VITEST, "web", ()),
        ]
        report = {"numPassedTests": 3, "numFailedTests": 0, "numPendingTests": 0, "numTotalTests": 3}

        def fake_npx(command, **kwargs):
            return subprocess.CompletedProcess(
                args=command, returncode=0, stdout=json.dumps(report), stderr=""
            )

        with (
            patch.object(jest_runner.shutil, "which", return_value="/usr/bin/npx"),
            patch.object(base_runner, "run_command", side_effect=fake_npx),
        ):
            vp._preflight_legs({"repo_root": str(repo)}, legs)
            gate = vp._full_suite_gate(
                {"repo_root": str(repo)}, repo, TestFramework.VITEST, _VITEST_CFG, 0, 10
            )

        assert gate is None

    def test_t2_run_with_vitest_tests_or_changed_ts_source_halts_naming_provider(
        self, tmp_path: Path
    ) -> None:
        """T2 (R2): run with Vitest test files OR changed TypeScript source
        halts naming the missing Vitest coverage provider."""
        repo = _two_framework_repo(tmp_path)

        # Case A: Vitest test files in this run -> preflight halts naming provider
        legs_with_ts_tests = [
            vp._Leg(_PYTEST_CFG, TestFramework.PYTEST, ".", ("tests/test_app.py",)),
            vp._Leg(_VITEST_CFG, TestFramework.VITEST, "web", ("web/tests/ui.test.ts",)),
        ]
        with (
            patch.object(jest_runner.shutil, "which", return_value="/usr/bin/npx"),
            pytest.raises(vp.FrameworkLegError) as exc_info,
        ):
            vp._preflight_legs({"repo_root": str(repo)}, legs_with_ts_tests)
        assert "@vitest/coverage-v8" in str(exc_info.value)

        # Case B: No Vitest test files, but changed TypeScript source -> green
        # phase routes to _verify_green_non_pytest which halts naming provider
        (repo / "web" / "src" / "ui.ts").write_text(
            "export const x = 2;\nexport const y = 3;\n", encoding="utf-8"
        )
        with patch.object(jest_runner.shutil, "which", return_value="/usr/bin/npx"):
            res = vp._verify_green_non_pytest(
                {"repo_root": str(repo), "test_files": [], "base_branch": "main"},
                _VITEST_CFG,
                TestFramework.VITEST,
            )
        assert "@vitest/coverage-v8" in res.get("error_message", "")
