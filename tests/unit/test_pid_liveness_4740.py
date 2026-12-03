"""Regression tests for Windows-safe PID liveness probing (#4740).

On Windows, CPython maps ``os.kill(pid, 0)`` to ``GenerateConsoleCtrlEvent(CTRL_C_EVENT, pid)``,
sending Ctrl-C to every process attached to the console. These tests pin:
- T1 (AC1): ``_is_pid_alive`` never calls ``os.kill`` when ``os.name == "nt"``,
  returning True for the current process and False for a dead PID.
- T2 (AC2): on POSIX, ``_is_pid_alive`` returns True for ``os.getpid()`` and False
  for a reaped child's PID.
- T3 (R3 / AC1): AST scan confirming no ``.py`` file under ``assemblyzero/``,
  ``tools/``, or ``tests/`` calls ``os.kill(..., 0)`` outside a POSIX-only branch.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from assemblyzero.workflows.orchestrator import resume

REPO_ROOT = Path(__file__).resolve().parents[2]
SCAN_DIRS = ("assemblyzero", "tools", "tests")


def _reaped_dead_pid() -> int:
    """Spawn a trivial child, wait for it to exit and be reaped, and return its PID."""
    proc = subprocess.Popen(
        [sys.executable, "-c", "pass"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    proc.wait(timeout=15)
    return proc.pid


def _is_os_kill_zero(call: ast.Call) -> bool:
    func = call.func
    is_os_kill = (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "os"
        and func.attr == "kill"
    )
    if not is_os_kill:
        return False
    if len(call.args) >= 2:
        sig = call.args[1]
        return isinstance(sig, ast.Constant) and sig.value == 0 and not isinstance(sig.value, bool)
    for kw in call.keywords:
        if kw.arg == "signal":
            return (
                isinstance(kw.value, ast.Constant)
                and kw.value.value == 0
                and not isinstance(kw.value.value, bool)
            )
    return False


def _is_windows_test(test: ast.expr) -> bool:
    """True when ``test`` checks ``os.name == 'nt'`` or ``sys.platform == 'win32'``."""
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
        return False
    left, op, right = test.left, test.ops[0], test.comparators[0]
    if not isinstance(op, ast.Eq) or not isinstance(right, ast.Constant):
        return False
    if isinstance(left, ast.Attribute) and isinstance(left.value, ast.Name):
        if left.value.id == "os" and left.attr == "name" and right.value == "nt":
            return True
        if left.value.id == "sys" and left.attr == "platform" and right.value == "win32":
            return True
    return False


def _is_posix_test(test: ast.expr) -> bool:
    """True when ``test`` checks ``os.name != 'nt'``, ``os.name == 'posix'``, or ``sys.platform != 'win32'``."""
    if not isinstance(test, ast.Compare) or len(test.ops) != 1 or len(test.comparators) != 1:
        return False
    left, op, right = test.left, test.ops[0], test.comparators[0]
    if not isinstance(right, ast.Constant):
        return False
    if isinstance(left, ast.Attribute) and isinstance(left.value, ast.Name):
        if left.value.id == "os" and left.attr == "name":
            if isinstance(op, ast.NotEq) and right.value == "nt":
                return True
            if isinstance(op, ast.Eq) and right.value == "posix":
                return True
        if (
            left.value.id == "sys"
            and left.attr == "platform"
            and isinstance(op, ast.NotEq)
            and right.value == "win32"
        ):
            return True
    return False


def _always_exits(stmts: list[ast.stmt]) -> bool:
    return bool(stmts) and isinstance(stmts[-1], (ast.Return, ast.Raise))


def _unguarded_os_kill_zero_lines(source: str) -> list[int]:
    """Return line numbers of ``os.kill(..., 0)`` calls reachable on Windows."""
    tree = ast.parse(source)
    violations: list[int] = []

    def visit_block(stmts: list[ast.stmt], posix_only: bool) -> None:
        block_posix = posix_only
        for stmt in stmts:
            if isinstance(stmt, ast.If):
                visit_expr(stmt.test, block_posix)
                if _is_windows_test(stmt.test):
                    visit_block(stmt.body, False)
                    visit_block(stmt.orelse, True)
                    if _always_exits(stmt.body):
                        block_posix = True
                elif _is_posix_test(stmt.test):
                    visit_block(stmt.body, True)
                    visit_block(stmt.orelse, block_posix)
                else:
                    visit_block(stmt.body, block_posix)
                    visit_block(stmt.orelse, block_posix)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                visit_block(stmt.body, False)
            elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                visit_block(stmt.body, block_posix)
                visit_block(stmt.orelse, block_posix)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    visit_expr(item.context_expr, block_posix)
                visit_block(stmt.body, block_posix)
            elif isinstance(stmt, ast.Try):
                visit_block(stmt.body, block_posix)
                for handler in stmt.handlers:
                    visit_block(handler.body, block_posix)
                visit_block(stmt.orelse, block_posix)
                visit_block(stmt.finalbody, block_posix)
            else:
                visit_expr(stmt, block_posix)

    def visit_expr(node: ast.AST, posix_only: bool) -> None:
        if isinstance(node, ast.Call) and _is_os_kill_zero(node) and not posix_only:
            violations.append(node.lineno)
        for child in ast.iter_child_nodes(node):
            visit_expr(child, posix_only)

    visit_block(tree.body, False)
    return violations


class TestPidLivenessWindowsSafe:
    def test_t1_windows_path_never_calls_os_kill(self, monkeypatch) -> None:
        """T1 (AC1): patched os.name == 'nt' never invokes os.kill and reports live/dead accurately."""
        dead_pid = _reaped_dead_pid()

        def forbid_kill(pid: int, sig: int) -> None:
            raise AssertionError(f"os.kill({pid}, {sig}) must not be called on Windows")

        monkeypatch.setattr(resume.os, "name", "nt")
        monkeypatch.setattr(resume.os, "kill", forbid_kill)

        assert resume._is_pid_alive(os.getpid()) is True
        assert resume._is_pid_alive(dead_pid) is False
        assert resume._is_pid_alive(-1) is False
        assert resume._is_pid_alive(0) is False

    @pytest.mark.skipif(os.name == "nt", reason="POSIX liveness test")
    def test_t2_posix_path_unchanged(self) -> None:
        """T2 (AC2): POSIX behavior returns True for current PID and False for reaped child."""
        dead_pid = _reaped_dead_pid()

        assert resume._is_pid_alive(os.getpid()) is True
        assert resume._is_pid_alive(dead_pid) is False

    def test_t3_no_unguarded_os_kill_zero_in_repository(self) -> None:
        """T3 (R3 / AC1): no module or test calls os.kill(..., 0) outside a POSIX-only branch."""
        # First confirm the scanner itself catches an unguarded call and accepts a guarded one.
        assert _unguarded_os_kill_zero_lines("import os\nos.kill(123, 0)\n") == [2]
        assert _unguarded_os_kill_zero_lines(
            "import os\ndef f(p):\n    if os.name == 'nt':\n        return False\n    os.kill(p, 0)\n"
        ) == []

        offenders: list[str] = []
        for top in SCAN_DIRS:
            root = REPO_ROOT / top
            if not root.exists():
                continue
            for path in sorted(root.rglob("*.py")):
                rel = path.relative_to(REPO_ROOT).as_posix()
                lines = _unguarded_os_kill_zero_lines(path.read_text(encoding="utf-8-sig"))
                for lineno in lines:
                    offenders.append(f"{rel}:{lineno}")

        assert offenders == [], (
            "os.kill(pid, 0) sends CTRL_C_EVENT on Windows (#4740); guard or replace: "
            + ", ".join(offenders)
        )
