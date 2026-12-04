"""Shared fixtures for unit tests."""

import sys
from dataclasses import dataclass, field
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def coverage_as_reported(monkeypatch):
    """Stands in for the changed-line measurement (#4436), for a test of N5's
    routing that fakes its test run: the run's whole-file figure is read as
    the changed-line figure, so the test's own number drives the route. A test
    of the measurement itself does not use this; see
    `test_changed_line_coverage.py`, which runs it for real."""
    from assemblyzero.workflows.testing.changed_lines import ChangedLineCoverage
    from assemblyzero.workflows.testing.nodes import verify_phases

    def judged(_state, _root, _label, _changed, _read_report, whole_file, _target):
        return ChangedLineCoverage(1, 1, float(whole_file))

    monkeypatch.setattr(verify_phases, "_changed_source_lines", lambda *_a: {})
    monkeypatch.setattr(verify_phases, "_measured_directories", lambda _changed: [])
    monkeypatch.setattr(verify_phases, "_fresh_coverage_report", lambda root: root / "report.json")
    monkeypatch.setattr(verify_phases, "_judge_coverage", judged)


@pytest.fixture
def target_can_run_pytest(monkeypatch):
    """Stands in for the question put to the target's environment (#4490), for
    a test that fakes its pytest run, so has no environment to ask. A test of
    the question itself does not use this; see
    `test_pytest_runs_in_the_target.py`, which asks a real interpreter."""
    import importlib

    from assemblyzero.workflows.testing.nodes import verify_phases

    # The package re-exports the node FUNCTION under the module's name.
    e2e = importlib.import_module("assemblyzero.workflows.testing.nodes.e2e_validation")
    load = importlib.import_module("assemblyzero.workflows.testing.nodes.load_lld")
    monkeypatch.setattr(verify_phases, "require_pytest", lambda *_a, **_k: None)
    monkeypatch.setattr(e2e, "require_pytest", lambda *_a, **_k: None)
    monkeypatch.setattr(load, "require_pytest", lambda *_a, **_k: None)


@pytest.fixture
def temporary_projects_roots(tmp_path_factory, monkeypatch):
    """The fleet's Projects roots, read from temporary paths only (#4765).

    `new_repo.main()` reads the roots through `assemblyzero.core.projects_root`,
    whose CONFIG_PATH is this machine's own config and whose one derived root
    is this checkout's parent. Here the config is a path that does not exist
    (no pointer) and the derived root is an empty temporary folder, so no test
    of main() turns on whether this machine has set a roots setting, and none
    looks under a real root (#3609). Returns the derived root.

    A module whose tests run main() opts in with a module-level autouse
    fixture that requests this one. It is not autouse for the whole tree,
    because the tests of projects_root itself read the real REPO_ROOT. A class
    fixture that sets its own roots runs after the module's, so it wins. The
    folder is outside the test's tmp_path, which some tests require empty.
    """
    from assemblyzero.core import projects_root

    base = tmp_path_factory.mktemp("projects-roots")
    derived = base / "derived"
    (derived / "AssemblyZero").mkdir(parents=True)
    monkeypatch.setattr(projects_root, "CONFIG_PATH", base / "home" / ".assemblyzero" / "config.json")
    monkeypatch.setattr(projects_root, "REPO_ROOT", derived / "AssemblyZero")
    monkeypatch.setattr(projects_root, "_windows", lambda: False)
    return derived


@dataclass
class _FakePreflightResult:
    passed: bool = True
    available_credentials: int = 1
    total_credentials: int = 1
    exhausted_names: list[str] = field(default_factory=list)
    model_reachable: bool = True
    warnings: list[str] = field(default_factory=list)


@pytest.fixture(autouse=True)
def _bypass_gemini_preflight(monkeypatch):
    """Unit tests never depend on real Gemini credentials, and never make the
    real agy probe call (#3506's transport check). The per-process memo is
    reset so no test inherits another's answer.

    The stand-in goes through `monkeypatch`, not `patch()`: a test that sets
    `check_gemini_transport` again with `monkeypatch` is then undone in the
    same stack, in reverse order. With `patch()` the context exited first and
    `monkeypatch` then put the stand-in back for every later test in the
    process (#4239)."""
    from assemblyzero.core import preflight

    monkeypatch.setattr(preflight, "_TRANSPORT_RESULT", None)
    monkeypatch.setattr(
        preflight, "check_gemini_transport",
        MagicMock(return_value=_FakePreflightResult()),
    )
    yield
    preflight._TRANSPORT_RESULT = None


@pytest.fixture(autouse=True)
def _must_resolve_gate_answers_offline():
    """The launcher's open-question gate never calls GitHub in a unit test (#3585).

    Since #3585 the gate refuses the launch when GitHub cannot be asked: under
    ADR 0236 a check that could not run is a failure, never a pass. A unit
    test's target repo has no GitHub remote, so the real
    ``open_must_resolve_issues`` always fails there, and every test that drives
    ``speedrun_roll.main()`` for another reason was refused at the gate. This
    rebinds only the name ``speedrun_roll`` calls, to "GitHub answered, nothing
    open". The gate itself is tested with explicit runners in
    ``test_must_resolve_preflight.py`` and ``test_must_resolve_loud_failure.py``,
    and a test that patches the name still installs its own answer.
    """
    module = sys.modules.get("speedrun_roll")
    if module is None:
        yield
        return

    with patch.object(module, "open_must_resolve_issues", lambda *_a, **_k: ([], None)):
        yield


@pytest.fixture(autouse=True)
def _roll_blockers_gate_answers_offline(request):
    """The launcher's roll-blocker gate never calls GitHub in unrelated unit tests (#4624).

    Since #4624 the gate refuses the launch when any board cannot be consulted:
    under ADR 0236 an uncheckable board is a failure, never a pass. A unit
    test's target repo has no GitHub remote, so the real ``scan_roll_blockers``
    always fails there, and tests driving ``speedrun_roll.main()`` for another
    reason would refuse at the gate. The gate itself is tested directly in
    ``test_roll_blocker_preflight.py`` and ``test_speedrun_loud_failure_4616.py``.
    """
    module = sys.modules.get("speedrun_roll")
    if module is None or request.path.name in (
        "test_roll_blocker_preflight.py",
        "test_speedrun_loud_failure_4616.py",
    ):
        yield
        return

    from assemblyzero.speedrun.roll_blockers import BlockerScan

    with patch.object(
        module,
        "scan_roll_blockers",
        lambda *_a, **_k: BlockerScan((), ("unit/target", "unit/az"), ()),
    ):
        yield


@pytest.fixture(autouse=True)
def _bypass_box_health_preflight():
    """Unit tests never depend on the health of the machine running them (#2248).

    `speedrun_roll.main()` runs the real #1920 preflight, which reads live memory
    with psutil and refuses above 90%, and then spends a full pytest subprocess on
    the canary. So a test's verdict became a statement about how loaded the box
    was: two concurrent `pytest tests/unit -k speedrun` runs failed 16 and 17
    tests, each alone passed, and the failing set differed every time because the
    second pytest process was itself the load.

    That is the no-false-alarms rule turned on the suite. The gate is right and
    must stay right for real rolls -- what was missing is the test's isolation --
    so this stubs the gate rather than loosening it. Ruling the noise out cost
    about fifteen minutes of control runs while shipping #2234.

    Autouse rather than a per-file `patch.object` because three of the seven
    speedrun test files already stubbed it by hand and four did not: the eighth
    file, written next month, would forget too.

    `test_box_health.py` is deliberately unaffected -- it imports
    `check_box_health` from `assemblyzero.speedrun.box_health` directly, and this
    rebinds only the name `speedrun_roll` calls through.
    """
    module = sys.modules.get("speedrun_roll")
    if module is None:
        # Nothing in this session imports the launcher. Test modules are imported
        # at collection, before any fixture runs, so absence here is real.
        yield
        return

    from assemblyzero.speedrun.box_health import BoxHealth

    with patch.object(
        module, "check_box_health", lambda *a, **k: BoxHealth(True, [], "")
    ):
        yield


def _offline_issue(_repo_root, issue):
    """An issue as the launcher's preflights read it in a unit test: prose,
    no decision table, so the form check has nothing to refuse."""
    return (f"issue {issue}", "A prose issue with no decision table.\n")


@pytest.fixture(autouse=True)
def _preflight_issue_reads_are_offline():
    """The launcher's form and contract preflights never call GitHub (#3585).

    Since #3585 a preflight that cannot read its issue refuses the launch:
    under ADR 0236 a check that could not run is a failure. A unit test's
    target repo has no GitHub remote, so the real ``fetch_issue`` always fails
    there, and every test that drives ``speedrun_roll.main()`` for some other
    reason was refused at the form check. This rebinds only those two
    preflights, and only when they are handed the real reader: a test that
    patches ``speedrun_roll.fetch_issue`` (the form-gate launcher tests, the
    retry tests) still passes its own. The checks themselves are tested with
    explicit fetches in ``test_form_gate*.py`` and ``test_contract_fidelity*.py``.
    """
    module = sys.modules.get("speedrun_roll")
    if module is None:
        yield
        return

    real_fetch = module.fetch_issue
    real_form = module.check_form_at_preflight
    real_fidelity = module.check_contract_fidelity_at_preflight

    def _reader(fetch):
        return _offline_issue if fetch is real_fetch else fetch

    def form(repo_root, issues, fetch, *args, **kwargs):
        return real_form(repo_root, issues, _reader(fetch), *args, **kwargs)

    def fidelity(repo_root, issues, fetch, *args, **kwargs):
        return real_fidelity(repo_root, issues, _reader(fetch), *args, **kwargs)

    with patch.object(module, "check_form_at_preflight", form), patch.object(
        module, "check_contract_fidelity_at_preflight", fidelity
    ):
        yield


@pytest.fixture(autouse=True)
def _completed_redraw_gate_answers_offline(request):
    """The launcher's completed-redraw gate never calls git ls-remote in a unit test (#4109).

    Since #4109 ``resolve_attempt_branch`` raises when ``git ls-remote origin``
    fails and ``check_already_completed`` refuses launch with 91 rather than
    silently skipping the gate. A unit test's synthetic target repo has no
    ``origin`` remote, so tests driving ``speedrun_roll.main()`` for unrelated
    behaviour would halt before reaching the code under test. The gate itself
    is tested directly in ``test_redraw_completed_gate.py`` and
    ``test_speedrun_roll_loud_failure_4109.py``.
    """
    module = sys.modules.get("speedrun_roll")
    if module is None or request.path.name in (
        "test_redraw_completed_gate.py",
        "test_speedrun_roll_loud_failure_4109.py",
    ):
        yield
        return

    with patch.object(module, "check_already_completed", lambda *_a, **_k: None):
        yield


@pytest.fixture(autouse=True)
def _archive_successful_run_answers_offline(request):
    """The launcher's post-roll archive step never requires a remote in unrelated unit tests (#4109).

    Since #4109 an archive skip/failure forces a non-zero exit from
    ``speedrun_roll.main()`` rather than silently exiting 0. Unit tests driving
    ``speedrun_roll.main()`` on remote-less synthetic repos cannot resolve an
    attempt branch on ``origin``; the archive path itself is tested directly in
    ``test_roll_archives_itself.py`` and ``test_speedrun_roll_loud_failure_4109.py``.
    """
    module = sys.modules.get("speedrun_roll")
    if module is None or request.path.name in (
        "test_archive_readonly.py",
        "test_roll_archives_itself.py",
        "test_speedrun_roll_loud_failure_4109.py",
    ):
        yield
        return

    with patch.object(
        module,
        "_archive_successful_run",
        lambda *_a, **_k: ["  Archive: ok (unit-tier offline stub)"],
    ):
        yield

@pytest.fixture(autouse=True)
def _n5_measurement_note_is_not_written(monkeypatch):
    """N5 tests measure fake runs in directories that are not git repositories
    (#3810).

    N5 notes its result on HEAD of ``repo_root`` (#2867), and since #3810 a
    note git cannot write halts N5 rather than printing "(non-fatal)". The
    unit tier's N5 tests stub the test run and point ``repo_root`` at a plain
    directory, so every one of them would halt on a note it is not testing.
    This rebinds only the name N5 calls through, the same way
    ``_bypass_box_health_preflight`` does: ``checkpoints.record_measurement``
    itself is untouched, and its tests and N5's halt on a failed note
    (``tests/unit/test_checkpoints_loud_failure.py``) set the name back.
    """
    module = sys.modules.get("assemblyzero.workflows.testing.nodes.verify_phases")
    if module is not None:
        monkeypatch.setattr(module, "record_measurement", lambda *a, **k: True)
    yield
