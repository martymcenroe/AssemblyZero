"""No test writes into the operator's home state (#3531).

Two things under the home directory are a real run's memory:

- ``~/.assemblyzero/workflow_state/``: the halt snapshots and resume
  contracts a real ``--resume`` reads. ``check_and_consume("testing", N)``
  would find a contract a test wrote if a real issue ever carried the
  fixture number (4242 is one such number, and the files were there).
- ``~/.claude/assemblyzero/workflow-audit.jsonl``: the append-only audit
  log. On 2026-09-24, 46,308 of its 59,609 lines named a target under the OS
  temp directory; the operator's workflow audit log was mostly test runs.

Nothing in ``conftest.py`` redirected either one, so isolation was left to
each test, and most did not do it.

#4708 added two more, found by tracing every write of a full run:

- ``~/.assemblyzero/telemetry-buffer/``: the offline buffer
  ``assemblyzero.telemetry.emitter`` appends to and ``flush`` uploads from.
  Sixteen test files emitted into it, and a test's event there reads as a
  real run's.
- ``~/.claude/assemblyzero/hourglass/``: DEATH's age meter and history
  (``assemblyzero.workflows.death``). ``test_report_flow_completes`` wrote
  ``history.json`` there, which made a test's history the real one.

Two pieces here:

- ``redirect``: the autouse fixture's body. Every binding that resolves into
  the guarded paths is pointed at a per-test directory. ``resume_contract``
  and ``halt_node`` import ``STATE_DIR`` by name and hold their own copy, and
  so does ``hourglass`` with ``HISTORY_PATH``. The age meter's path is a
  default argument of ``load_age_meter_state`` and ``save_age_meter_state``,
  bound when the functions were defined, so the defaults themselves are
  replaced. ``death.constants`` is left alone: it is the design record, and
  ``test_path_constants_absolute`` asserts on it.
- ``snapshot`` / ``changes``: the session guard. ``conftest.py`` snapshots
  the real paths at session start and compares at session end; a difference
  fails the session with the paths named, so a new writer nobody redirected
  is caught by the run it first appears in, not by the operator opening the
  directory.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

#: What a real run writes under the home directory and a test must not: the
#: two paths #3531 named.
GUARDED_PATHS: tuple[Path, ...] = (
    Path.home() / ".assemblyzero" / "workflow_state",
    Path.home() / ".claude" / "assemblyzero" / "workflow-audit.jsonl",
)

#: The two more that tracing every write of a full run found (#4708).
TRACED_PATHS: tuple[Path, ...] = (
    Path.home() / ".assemblyzero" / "telemetry-buffer",
    Path.home() / ".claude" / "assemblyzero" / "hourglass",
)

#: Everything the session guard snapshots: a writer into any of these fails
#: the run that adds it.
WATCHED_PATHS: tuple[Path, ...] = GUARDED_PATHS + TRACED_PATHS


def real_bindings() -> dict[str, Path]:
    """The bindings as the modules define them, before any redirect.

    For a test that asserts the DESIGN of a constant (absolute, under
    ``~/.claude``, #1151) rather than where this test's writes go: the
    autouse fixture has replaced the module attribute by the time a test body
    runs, so the attribute no longer says what the module says.
    """
    return dict(_REAL)


_REAL: dict[str, Path] = {}


#: Read events that inspect or read the operator's real workflow_state (#4288).
_READ_EVENTS: frozenset[str] = frozenset({"open", "os.scandir", "os.listdir"})

#: Refused reads recorded as ``(test, event, path)``; ``conftest.py`` reports them.
READ_RECORDS: list[tuple[str, str, str]] = []

#: Current test nodeid and read-guard state.
_READ_STATE: dict[str, object] = {
    "installed": False,
    "root": None,
    "custom_root": False,
    "active": False,
    "current": "(outside any test)",
    "suppress_depth": 0,
}

READ_HEADLINE = (
    "FAIL: a unit test read the operator's real ~/.assemblyzero/workflow_state "
    "(#4288). Redirect through state_persistence.STATE_DIR or pass a per-test "
    "workflow_state_dir (tests/home_state_guard.py):"
)


def _normalize_path(raw: object) -> str | None:
    if raw is None or isinstance(raw, int):
        return None
    try:
        text = os.fsdecode(os.fspath(raw))
    except TypeError:
        return None
    return os.path.normcase(os.path.abspath(text))


def _is_under_root(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _read_hook(event: str, args: tuple) -> None:
    if event not in _READ_EVENTS or not _READ_STATE["active"] or _READ_STATE["suppress_depth"]:
        return
    root = _READ_STATE["root"]
    if not root or not args:
        return
    refused = None
    try:
        path = _normalize_path(args[0])
        if path is not None and _is_under_root(path, root):
            READ_RECORDS.append((str(_READ_STATE["current"]), event, path))
            refused = path
    except Exception:  # noqa: BLE001 - the hook must never break unrelated I/O
        return
    if refused is not None:
        raise PermissionError(
            13,
            "a unit test read the operator's real ~/.assemblyzero/workflow_state; "
            "read through state_persistence.STATE_DIR or pass a per-test directory "
            "(tests/home_state_guard.py, #4288)",
            refused,
        )


def install_read_guard(root: Path | None = None) -> None:
    """Arm the read guard for ``workflow_state`` during unit tests (#4288)."""
    target = GUARDED_PATHS[0] if root is None else Path(root)
    _READ_STATE["root"] = os.path.normcase(os.path.abspath(str(target)))
    _READ_STATE["custom_root"] = root is not None
    if not _READ_STATE["installed"]:
        sys.addaudithook(_read_hook)
        _READ_STATE["installed"] = True


def enter_test(nodeid: str, *, active: bool | None = None) -> None:
    """Track the running test; arm the read guard for unit tests (#4288)."""
    _READ_STATE["current"] = nodeid
    if active is not None:
        _READ_STATE["active"] = active
    else:
        normalized = nodeid.replace("\\", "/")
        _READ_STATE["active"] = (
            normalized.startswith("tests/unit/") or bool(_READ_STATE["custom_root"])
        )


def leave_test() -> None:
    _READ_STATE["current"] = "(between tests)"
    _READ_STATE["active"] = False


def read_report() -> list[str]:
    """One line per test, event and path refused by the read guard."""
    return [f"{test}: {event} {path}" for test, event, path in dict.fromkeys(READ_RECORDS)]


def fail_session_on_reads(session) -> None:
    """Fail the pytest session if any unit test tried to read real workflow_state."""
    lines = read_report()
    if not lines:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line("")
        reporter.write_line(READ_HEADLINE)
        for line in lines:
            reporter.write_line("  " + line)
    session.exitstatus = 1


def snapshot(paths: tuple[Path, ...] = WATCHED_PATHS) -> dict[str, tuple[int, int]]:
    """``{path: (size, mtime_ns)}`` for every file under ``paths``.

    A path that does not exist contributes nothing, so its later appearance
    is a change like any other. Size and mtime together: an append changes
    both, an in-place rewrite of the same length changes the mtime.
    """
    seen: dict[str, tuple[int, int]] = {}
    _READ_STATE["suppress_depth"] = int(_READ_STATE["suppress_depth"]) + 1
    try:
        for root in paths:
            if root.is_file():
                files = [root]
            elif root.is_dir():
                files = sorted(p for p in root.rglob("*") if p.is_file())
            else:
                continue
            for path in files:
                try:
                    stat = path.stat()
                except OSError:
                    continue
                seen[str(path)] = (stat.st_size, stat.st_mtime_ns)
    finally:
        _READ_STATE["suppress_depth"] = max(0, int(_READ_STATE["suppress_depth"]) - 1)
    return seen


def changes(before: dict[str, tuple[int, int]],
            after: dict[str, tuple[int, int]]) -> list[str]:
    """One line per path whose presence, size or mtime differs."""
    lines: list[str] = []
    for path in sorted(set(before) | set(after)):
        if before.get(path) == after.get(path):
            continue
        if path not in before:
            lines.append(f"added:   {path}")
        elif path not in after:
            lines.append(f"removed: {path}")
        else:
            lines.append(
                f"changed: {path} (size {before[path][0]} -> {after[path][0]})"
            )
    return lines


def redirect(monkeypatch, root: Path) -> None:
    """Point every binding that writes into the guarded paths at ``root``.

    ``root / "workflow_state"`` takes the snapshots and contracts,
    ``root / "workflow-audit.jsonl"`` the audit lines,
    ``root / "telemetry-buffer"`` the buffered telemetry events and
    ``root / "hourglass"`` the age meter and history (#4708). A test that
    patches one of these itself still wins: its monkeypatch runs after this
    one.
    """
    from assemblyzero.core import halt_node, resume_contract, state_persistence
    from assemblyzero.telemetry import emitter
    from assemblyzero.workflows.death import age_meter, hourglass
    from assemblyzero.workflows.testing import audit as testing_audit

    if not _REAL:
        _REAL["STATE_DIR"] = Path(state_persistence.STATE_DIR)
        _REAL["WORKFLOW_AUDIT_FILE"] = Path(testing_audit.WORKFLOW_AUDIT_FILE)
        _REAL["TELEMETRY_BUFFER_DIR"] = Path(emitter._BUFFER_DIR)
        _REAL["HISTORY_PATH"] = Path(hourglass.HISTORY_PATH)
        _REAL["AGE_METER_STATE_PATH"] = Path(
            age_meter.save_age_meter_state.__defaults__[0]
        )

    state = root / "workflow_state"
    monkeypatch.setattr(state_persistence, "STATE_DIR", state)
    monkeypatch.setattr(resume_contract, "STATE_DIR", state)
    monkeypatch.setattr(halt_node, "STATE_DIR", state)
    monkeypatch.setattr(
        testing_audit, "WORKFLOW_AUDIT_FILE", root / "workflow-audit.jsonl"
    )
    monkeypatch.setattr(emitter, "_BUFFER_DIR", root / "telemetry-buffer")
    hourglass_dir = root / "hourglass"
    monkeypatch.setattr(hourglass, "HISTORY_PATH", str(hourglass_dir / "history.json"))
    age_meter_path = str(hourglass_dir / "age_meter.json")
    monkeypatch.setattr(age_meter, "AGE_METER_STATE_PATH", age_meter_path)
    for function in (age_meter.load_age_meter_state, age_meter.save_age_meter_state):
        monkeypatch.setattr(function, "__defaults__", (age_meter_path,))
