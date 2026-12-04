"""N0 checks the target's Python environment before the first model call (#4496).

Since #4490, `run_pytest` halts by name when the target's environment has no
project of its own, no pytest, or no pytest-cov when coverage is asked for.
N5 was the first call that asked for coverage, after N1, N2, N3 and N4 had
already paid for the run. N0 now checks every pytest leg before the graph
leaves N0, asking for pytest-cov only when the run's planned files include
Python source that N5 will measure coverage on.

The interpreters here are real: `venv` builds one with nothing in it, and only
the path `poetry env info --path` returns is supplied.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import venv
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.workflows import target_env
from assemblyzero.workflows.testing import graph as testing_graph
from assemblyzero.workflows.testing.nodes.load_lld import _load_from_issue, load_lld

load_lld_mod = importlib.import_module("assemblyzero.workflows.testing.nodes.load_lld")

PROJECT_PYPROJECT = (
    '[tool.poetry]\nname = "target"\nversion = "0.1.0"\npackage-mode = false\n'
    '\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
)
TOOL_ONLY_PYPROJECT = (
    '[tool.ruff]\nline-length = 100\n'
    '\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
)

PY_SPEC = """# 42 - Python Widget

**Status:** APPROVED

## 2. Files to Implement

| Order | File | Change Type | Description |
|-------|------|-------------|-------------|
| 1 | `src/widget.py` | Add | Widget logic |

## 3. Requirements

1. REQ-1: The widget spins when asked to.

## 10. Test Plan

### test_widget_spins
Verify `tests/test_widget.py` tests the widget.
Requirement: REQ-1
"""

WEB_ONLY_SPEC = """# 43 - Web Button

**Status:** APPROVED

## 2. Files to Implement

| Order | File | Change Type | Description |
|-------|------|-------------|-------------|
| 1 | `web/src/button.ts` | Add | Button component |
| 2 | `web/src/button.test.ts` | Add | Button unit tests |

## 3. Requirements

1. REQ-1: The button renders its label.

## 10. Test Plan

### test_button_renders
Verify `web/src/button.test.ts` renders the label.
Requirement: REQ-1
"""

TEST_ONLY_PY_SPEC = """# 44 - Test-only Python change

**Status:** APPROVED

## 2. Files to Implement

| Order | File | Change Type | Description |
|-------|------|-------------|-------------|
| 1 | `tests/test_widget.py` | Modify | Extra test coverage |

## 3. Requirements

1. REQ-1: Extra test runs cleanly.

## 10. Test Plan

### test_widget_extra
Verify `tests/test_widget.py` covers edge cases.
Requirement: REQ-1
"""


def _completed(command: list[str], returncode: int = 0, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(command, returncode, stdout, stderr)


def _site_packages(environment: Path) -> Path:
    found = list(environment.glob("lib/python*/site-packages")) or list(
        environment.glob("Lib/site-packages")
    )
    assert len(found) == 1, found
    return found[0]


def _install(environment: Path, *modules: str) -> None:
    """Create minimal packages inside the real virtualenv so find_spec sees them."""
    for module in modules:
        package = _site_packages(environment) / module
        package.mkdir()
        (package / "__init__.py").write_text("", encoding="utf-8")


@pytest.fixture(scope="module")
def empty_environment(tmp_path_factory) -> Path:
    """A real virtualenv with no third-party packages installed."""
    environment = tmp_path_factory.mktemp("target-env-4496") / "venv"
    venv.create(environment, with_pip=False)
    return environment


@pytest.fixture
def environment(empty_environment) -> Path:
    """Reset site-packages inside the real virtualenv before each test."""
    site = _site_packages(empty_environment)
    for entry in site.iterdir():
        for inner in entry.iterdir():
            inner.unlink()
        entry.rmdir()
    return empty_environment


@pytest.fixture
def poetry_names(monkeypatch):
    """Answer `poetry env info --path` with `path`, then run the real interpreter."""

    def answering(path: Path, returncode: int = 0, stderr: str = "") -> list:
        calls: list = []

        def run(command, **kwargs):
            calls.append((list(command), kwargs))
            if list(command[:2]) == ["poetry", "env"]:
                return _completed(list(command), returncode, f"{path}\n", stderr)
            return subprocess.run(
                command,
                cwd=kwargs["cwd"],
                capture_output=True,
                text=True,
                check=False,
                env=kwargs["env"],
            )

        monkeypatch.setattr(target_env, "run_command", run)
        return calls

    return answering


def _two_framework_target(tmp_path: Path, pyproject: str = PROJECT_PYPROJECT) -> Path:
    """A target with a Python root and a Vitest `web/` suite."""
    root = tmp_path / "target"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_existing.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    (root / "web" / "src").mkdir(parents=True)
    (root / "web" / "package.json").write_text(
        json.dumps({"name": "web", "devDependencies": {"vitest": "^2.0.0"}}),
        encoding="utf-8",
    )
    return root


class TestT1MissingPytestCovHaltsAtN0:
    """R1, AC1: a run planning a `.py` file on a target without pytest-cov halts
    before the first model call and before N4."""

    def test_t1_python_source_without_pytest_cov_halts_before_model_calls(
        self, tmp_path, environment, poetry_names, monkeypatch
    ):
        _install(environment, "pytest")
        poetry_names(environment)
        root = _two_framework_target(tmp_path)
        spec = root / "spec-42.md"
        spec.write_text(PY_SPEC, encoding="utf-8")

        called: list[str] = []
        monkeypatch.setattr(
            testing_graph,
            "review_test_plan",
            lambda state: (called.append("N1"), {})[1],
        )
        monkeypatch.setattr(
            testing_graph,
            "implement_code_under_profile",
            lambda *a, **k: (called.append("N4"), {})[1],
        )
        monkeypatch.setattr(
            "assemblyzero.core.llm_provider.get_provider",
            lambda *a, **k: pytest.fail("no model may be called before target env passes"),
        )

        app = testing_graph.build_testing_workflow().compile()
        final_state = app.invoke(
            {
                "issue_number": 42,
                "repo_root": str(root),
                "lld_path": str(spec),
                "worktree_path": str(root),
            }
        )

        assert called == []
        err = final_state["error_message"]
        assert "pytest-cov" in err
        assert str(environment) in err
        assert "poetry add --group dev pytest-cov" in err

    def test_t1_issue_only_path_also_halts_when_pytest_cov_missing(
        self, tmp_path, environment, poetry_names
    ):
        _install(environment, "pytest")
        poetry_names(environment)
        root = _two_framework_target(tmp_path)
        body = PY_SPEC.split("## 2. Files to Implement", 1)[1]
        payload = json.dumps({"title": "Python Widget", "body": "## 2. Files to Implement" + body})

        with patch.object(
            load_lld_mod,
            "run_command",
            return_value=_completed(["gh"], 0, payload),
        ):
            result = _load_from_issue({}, 42, root)

        err = result["error_message"]
        assert "pytest-cov" in err
        assert str(environment) in err
        assert "poetry add --group dev pytest-cov" in err

    def test_python_source_with_pytest_and_pytest_cov_passes_n0(
        self, tmp_path, environment, poetry_names
    ):
        _install(environment, "pytest", "pytest_cov")
        poetry_names(environment)
        root = _two_framework_target(tmp_path)
        spec = root / "spec-42.md"
        spec.write_text(PY_SPEC, encoding="utf-8")

        result = load_lld({"issue_number": 42, "repo_root": str(root), "lld_path": str(spec)})

        assert result["error_message"] == ""


class TestT2NoPythonCoverageNotRefused:
    """R2, AC2: a run planning only web/ files (or no Python source under
    coverage) on the same target without pytest-cov is not refused."""

    def test_t2_web_only_plan_on_same_target_without_pytest_cov_passes_n0(
        self, tmp_path, environment, poetry_names
    ):
        _install(environment, "pytest")
        poetry_names(environment)
        root = _two_framework_target(tmp_path)
        spec = root / "spec-43.md"
        spec.write_text(WEB_ONLY_SPEC, encoding="utf-8")

        result = load_lld({"issue_number": 43, "repo_root": str(root), "lld_path": str(spec)})

        assert result["error_message"] == ""

    def test_pure_web_target_without_python_project_passes_n0(self, tmp_path):
        root = tmp_path / "web-only"
        (root / "web" / "src").mkdir(parents=True)
        (root / "web" / "package.json").write_text(
            json.dumps({"name": "web", "devDependencies": {"vitest": "^2.0.0"}}),
            encoding="utf-8",
        )
        spec = root / "spec-43.md"
        spec.write_text(WEB_ONLY_SPEC, encoding="utf-8")

        result = load_lld({"issue_number": 43, "repo_root": str(root), "lld_path": str(spec)})

        assert result["error_message"] == ""

    def test_test_only_python_plan_without_pytest_cov_passes_n0(
        self, tmp_path, environment, poetry_names
    ):
        _install(environment, "pytest")
        poetry_names(environment)
        root = _two_framework_target(tmp_path)
        spec = root / "spec-44.md"
        spec.write_text(TEST_ONLY_PY_SPEC, encoding="utf-8")

        result = load_lld({"issue_number": 44, "repo_root": str(root), "lld_path": str(spec)})

        assert result["error_message"] == ""


class TestT3NoProjectOrNoPytestHaltsAtN0:
    """R3, AC3: a tool-only pyproject.toml, missing pyproject.toml, or missing
    pytest halts at N0 instead of the red phase."""

    def test_t3_tool_only_pyproject_halts_at_n0(self, tmp_path):
        root = _two_framework_target(tmp_path, pyproject=TOOL_ONLY_PYPROJECT)
        spec = root / "spec-42.md"
        spec.write_text(PY_SPEC, encoding="utf-8")

        result = load_lld({"issue_number": 42, "repo_root": str(root), "lld_path": str(spec)})

        err = result["error_message"]
        assert err != ""
        assert "only configures tools" in err
        assert "[project]" in err or "[tool.poetry]" in err

    def test_t3_missing_pytest_halts_at_n0_before_red_phase(
        self, tmp_path, environment, poetry_names
    ):
        # Neither pytest nor pytest_cov installed.
        poetry_names(environment)
        root = _two_framework_target(tmp_path)
        spec = root / "spec-42.md"
        spec.write_text(PY_SPEC, encoding="utf-8")

        result = load_lld({"issue_number": 42, "repo_root": str(root), "lld_path": str(spec)})

        err = result["error_message"]
        assert "pytest is not installed" in err
        assert str(environment) in err
        assert "poetry add --group dev pytest" in err
