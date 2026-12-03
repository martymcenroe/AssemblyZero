"""Regression tests for circular import detection.

Issue #462: A circular import between hooks and telemetry packages
was discovered at runtime when any tool tried to import telemetry.
These tests ensure no package-level import triggers a circular
dependency, using real imports in isolated subprocesses.

NO MOCKING — these tests run real imports in fresh Python processes
to detect actual circular import failures.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

# Every assemblyzero subpackage with an __init__.py that does eager imports.
# If a new package is added, add it here.
ALL_SUBPACKAGES = [
    "assemblyzero",
    "assemblyzero.core",
    "assemblyzero.core.validation",
    "assemblyzero.graphs",
    "assemblyzero.hooks",
    "assemblyzero.nodes",
    "assemblyzero.telemetry",
    "assemblyzero.utils",
    "assemblyzero.workflows",
    "assemblyzero.workflows.implementation_spec",
    "assemblyzero.workflows.implementation_spec.nodes",
    "assemblyzero.workflows.orchestrator",
    "assemblyzero.workflows.parallel",
    "assemblyzero.workflows.requirements",
    "assemblyzero.workflows.requirements.nodes",
    "assemblyzero.workflows.requirements.parsers",
    "assemblyzero.workflows.scout",
    "assemblyzero.workflows.testing",
    "assemblyzero.workflows.testing.completeness",
    "assemblyzero.workflows.testing.knowledge",
    "assemblyzero.workflows.testing.nodes",
    "assemblyzero.workflows.testing.templates",
]


class TestNoCircularImports:
    """Each subpackage must import without ImportError in a clean process.

    Uses subprocess to ensure a fresh Python interpreter with no cached
    modules — this is the only reliable way to detect circular imports,
    since pytest's process may have already imported modules in a
    non-circular order.
    """

    @pytest.mark.parametrize("package", ALL_SUBPACKAGES)
    def test_subpackage_imports_cleanly(self, package: str) -> None:
        """Import each subpackage in an isolated subprocess."""
        result = subprocess.run(
            [sys.executable, "-c", f"import {package}"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, (
            f"Importing '{package}' failed with:\n"
            f"STDERR: {result.stderr}\n"
            f"STDOUT: {result.stdout}"
        )


class TestHooksTelemetryCrossImport:
    """Regression test for the specific hooks <-> telemetry circular import.

    The original bug (Issue #462):
      telemetry/__init__ -> cascade_events -> hooks.types
      -> hooks/__init__ -> cascade_action -> telemetry.cascade_events (boom)

    This test verifies the fix (lazy import in cascade_action.py) holds.
    """

    def test_import_telemetry_then_hooks(self) -> None:
        """Import telemetry first, then hooks — the order that triggered the bug."""
        code = (
            "import assemblyzero.telemetry\n"
            "import assemblyzero.hooks\n"
            "print('OK')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, (
            f"telemetry-then-hooks import failed:\n{result.stderr}"
        )
        assert "OK" in result.stdout

    def test_import_hooks_then_telemetry(self) -> None:
        """Import hooks first, then telemetry — reverse order."""
        code = (
            "import assemblyzero.hooks\n"
            "import assemblyzero.telemetry\n"
            "print('OK')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, (
            f"hooks-then-telemetry import failed:\n{result.stderr}"
        )
        assert "OK" in result.stdout

    @staticmethod
    def _file_stat(path: Path) -> tuple[int, int] | None:
        if not path.exists():
            return None
        st = path.stat()
        return (st.st_size, st.st_mtime_ns)

    @staticmethod
    def _child_cascade_code(alerts_file: Path) -> str:
        return (
            "import json\n"
            "from pathlib import Path\n"
            "from assemblyzero.hooks.cascade_action import handle_cascade_detection\n"
            "from assemblyzero.hooks.types import CascadeDetectionResult, CascadeRiskLevel\n"
            "from assemblyzero.core import alert\n"
            "def _refuse_real_transport(*_args, **_kwargs):\n"
            "    raise AssertionError('real alert transport reached in child test')\n"
            "def _record_alert(**kwargs):\n"
            f"    with Path({str(alerts_file)!r}).open('a', encoding='utf-8') as fh:\n"
            "        fh.write(json.dumps(kwargs, default=str) + '\\n')\n"
            "    return kwargs\n"
            "alert._ses_client = _refuse_real_transport\n"
            "alert._toast_runner = _refuse_real_transport\n"
            "alert.alert_operator = _record_alert\n"
            "result = CascadeDetectionResult(\n"
            "    detected=True,\n"
            "    risk_level=CascadeRiskLevel.MEDIUM,\n"
            "    matched_patterns=['CP-031'],\n"
            "    matched_text='test',\n"
            "    recommended_action='block_and_prompt',\n"
            "    confidence=0.6,\n"
            ")\n"
            "blocked = handle_cascade_detection(result, 'test-session', 'test output')\n"
            "assert blocked is False, f'Expected False, got {blocked}'\n"
            "print('OK')\n"
        )

    def test_cascade_action_calls_telemetry_at_runtime(self, tmp_path: Path) -> None:
        """Verify cascade_action can actually call telemetry functions at runtime.

        The lazy import must resolve correctly when the function runs,
        not just when the module loads.

        #4289: runs the child with HOME/USERPROFILE pointed at tmp_path and with
        the alert stand-in installed so nothing writes to the operator's real
        ~/.claude/assemblyzero/cascade-events.jsonl and nothing can reach SES.
        """
        real_log = Path.home() / ".claude" / "assemblyzero" / "cascade-events.jsonl"
        before_real = self._file_stat(real_log)

        fake_home = tmp_path / "home"
        fake_home.mkdir()
        alerts_file = tmp_path / "alerts.jsonl"
        env = {
            **os.environ,
            "HOME": str(fake_home),
            "USERPROFILE": str(fake_home),
        }

        result = subprocess.run(
            [sys.executable, "-c", self._child_cascade_code(alerts_file)],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, (
            f"Runtime call to handle_cascade_detection failed:\n{result.stderr}"
        )
        assert "OK" in result.stdout

        isolated_log = fake_home / ".claude" / "assemblyzero" / "cascade-events.jsonl"
        assert isolated_log.is_file(), "event must land in the isolated temp home"
        lines = [
            json.loads(line)
            for line in isolated_log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(lines) == 1
        assert lines[0]["session_id"] == "test-session"
        assert lines[0]["matched_patterns"] == ["CP-031"]
        assert not alerts_file.exists()
        assert self._file_stat(real_log) == before_real

    def test_cascade_action_child_alerts_hit_stand_in_not_real_sender(
        self, tmp_path: Path
    ) -> None:
        """#4289 T2: an alert raised inside the child lands in the stand-in record
        and cannot reach the real alert transport."""
        real_log = Path.home() / ".claude" / "assemblyzero" / "cascade-events.jsonl"
        before_real = self._file_stat(real_log)

        fake_home = tmp_path / "home"
        # Turn the isolated log path into a directory so log_cascade_event fails
        # and handle_cascade_detection triggers alert.alert_operator.
        blocking_dir = fake_home / ".claude" / "assemblyzero" / "cascade-events.jsonl"
        blocking_dir.mkdir(parents=True)
        alerts_file = tmp_path / "alerts.jsonl"
        env = {
            **os.environ,
            "HOME": str(fake_home),
            "USERPROFILE": str(fake_home),
        }

        result = subprocess.run(
            [sys.executable, "-c", self._child_cascade_code(alerts_file)],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )
        assert result.returncode == 0, (
            f"Child run should record alert in stand-in without failing:\n{result.stderr}"
        )
        assert "OK" in result.stdout
        assert alerts_file.is_file(), "alert from failed write must land in stand-in"
        recorded = [
            json.loads(line)
            for line in alerts_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(recorded) == 1
        assert "test-session" in recorded[0]["what"]
        assert self._file_stat(real_log) == before_real


class TestImportOrderIndependence:
    """Verify that common cross-package import orders don't create cycles.

    Circular imports often only fail in specific import orders.
    Test several common entry points.
    """

    @pytest.mark.parametrize(
        "first,second",
        [
            ("assemblyzero.telemetry", "assemblyzero.hooks"),
            ("assemblyzero.hooks", "assemblyzero.telemetry"),
            ("assemblyzero.core", "assemblyzero.telemetry"),
            ("assemblyzero.telemetry", "assemblyzero.core"),
            ("assemblyzero.hooks", "assemblyzero.core"),
            ("assemblyzero.core", "assemblyzero.hooks"),
            ("assemblyzero.utils", "assemblyzero.core"),
            ("assemblyzero.core", "assemblyzero.utils"),
        ],
    )
    def test_cross_package_import_order(self, first: str, second: str) -> None:
        """Import two packages in sequence — must not trigger circular import."""
        code = f"import {first}\nimport {second}\nprint('OK')"
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, (
            f"Import order {first} -> {second} failed:\n{result.stderr}"
        )
