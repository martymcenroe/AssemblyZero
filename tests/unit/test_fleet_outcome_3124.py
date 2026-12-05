"""#3124: the fleet tools take their closing line and exit code from one helper.

`tools/_fleet_outcome.py` gives every fleet tool that classifies repositories
the scheme `tools/check_requirements.py` documents: 0 clean, 1 found, 2 not
determined (a repository could not be checked, so the run verified less than
it lists). These tests pin the helper's arithmetic and text; that each of the
four tools imports it and calls it in `main`, and that no other tool imports
it without being listed here; and four runs of the audits' real `main` with
only the GitHub boundary replaced, as
`tests/unit/test_remaining_audits_loud_failure_4650.py` replaces it.
"""
from __future__ import annotations

import ast
import contextlib
import importlib
from pathlib import Path

import pytest

import tools.audit_fleet_auto_merge_readiness as readiness_mod
import tools.audit_fleet_branch_protection as bp_mod
import tools.audit_fleet_rulesets as rulesets_mod

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"

# The tools that take their end-of-run exit code from the helper (#3124).
# A tool that imports the helper must be listed here, and every tool listed
# here must import it and call it in `main`.
FLEET_OUTCOME_TOOLS = (
    "audit_fleet_auto_merge_readiness.py",
    "audit_fleet_branch_protection.py",
    "audit_fleet_rulesets.py",
    "dependabot_review.py",
)


def _helper():
    """Import the helper inside each test, so each case fails on its own."""
    return importlib.import_module("tools._fleet_outcome")


def _repos(*names: str) -> list[dict]:
    return [
        {"name": n, "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}
        for n in names
    ]


def _last_line(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    assert lines, "no output"
    return lines[-1]


# ---------------------------------------------------------------------------
# (a) exit codes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("checked", "failed", "not_determined", "deferred", "expected"),
    [
        pytest.param(3, 0, 0, 0, 0, id="case01"),
        pytest.param(3, 1, 0, 0, 1, id="case02"),
        pytest.param(3, 0, 1, 0, 2, id="case03"),
        pytest.param(3, 1, 1, 0, 2, id="case04"),
        pytest.param(3, 0, 0, 2, 0, id="case05"),
        pytest.param(0, 0, 0, 0, 0, id="case06"),
    ],
)
def test_a_exit_code_follows_the_check_requirements_scheme(
    checked, failed, not_determined, deferred, expected,
):
    fo = _helper()
    assert (fo.EXIT_CLEAN, fo.EXIT_FOUND, fo.EXIT_NOT_DETERMINED) == (0, 1, 2)
    outcome = fo.FleetOutcome(
        checked=checked, failed=failed, not_determined=not_determined, deferred=deferred,
    )
    assert outcome.exit_code() == expected


# ---------------------------------------------------------------------------
# (b) closing line
# ---------------------------------------------------------------------------


def test_b_closing_line_accounts_for_every_repo():
    fo = _helper()
    outcome = fo.FleetOutcome(checked=5, failed=1, not_determined=1, deferred=1)
    assert outcome.passed == 2
    assert outcome.closing_line() == (
        "5 repos checked: 2 passed, 1 failed, 1 not determined, 1 deferred."
    )


def test_b_closing_line_omits_deferred_when_none_and_takes_the_noun():
    fo = _helper()
    line = fo.FleetOutcome(checked=4, failed=0, not_determined=1, deferred=0, noun="items").closing_line()
    assert line == "4 items checked: 3 passed, 0 failed, 1 not determined."
    assert "deferred" not in line


# ---------------------------------------------------------------------------
# (c) impossible counts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"checked": -1, "failed": 0, "not_determined": 0}, id="negative-checked"),
        pytest.param({"checked": 3, "failed": -1, "not_determined": 0}, id="negative-failed"),
        pytest.param({"checked": 3, "failed": 0, "not_determined": -1}, id="negative-not-determined"),
        pytest.param({"checked": 3, "failed": 0, "not_determined": 0, "deferred": -1}, id="negative-deferred"),
        pytest.param({"checked": 2, "failed": 1, "not_determined": 1, "deferred": 1}, id="more-than-checked"),
    ],
)
def test_c_impossible_counts_raise_value_error_naming_them(kwargs):
    fo = _helper()
    with pytest.raises(ValueError) as exc:
        fo.FleetOutcome(**kwargs)
    message = str(exc.value)
    for key, value in kwargs.items():
        assert f"{key}={value}" in message


# ---------------------------------------------------------------------------
# (d) the four tools must use it; no unlisted tool may
# ---------------------------------------------------------------------------


def _imports_fleet_outcome(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == "tools._fleet_outcome"
        and any(alias.name == "FleetOutcome" for alias in node.names)
        for node in ast.walk(tree)
    )


def _main_builds_and_exits_from_outcome(tree: ast.Module) -> tuple[bool, bool]:
    mains = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"]
    assert len(mains) == 1, "expected exactly one top-level main"
    builds = calls_exit_code = False
    for node in ast.walk(mains[0]):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id == "FleetOutcome":
            builds = True
        if isinstance(node.func, ast.Attribute) and node.func.attr == "exit_code":
            calls_exit_code = True
    return builds, calls_exit_code


@pytest.mark.parametrize("name", FLEET_OUTCOME_TOOLS)
def test_d_each_fleet_tool_takes_its_exit_code_from_the_helper(name):
    tree = ast.parse((TOOLS_DIR / name).read_bytes(), filename=name)
    assert _imports_fleet_outcome(tree), (
        f"tools/{name} does not import FleetOutcome from tools._fleet_outcome"
    )
    builds, calls_exit_code = _main_builds_and_exits_from_outcome(tree)
    assert builds, f"tools/{name} main() never builds a FleetOutcome"
    assert calls_exit_code, f"tools/{name} main() never calls exit_code()"


def test_d_every_tool_importing_the_helper_is_listed():
    importers = sorted(
        path.name
        for path in TOOLS_DIR.glob("*.py")
        if _imports_fleet_outcome(ast.parse(path.read_bytes(), filename=path.name))
    )
    assert importers == sorted(FLEET_OUTCOME_TOOLS)


# ---------------------------------------------------------------------------
# (e) the audits' real main, GitHub boundary replaced
# ---------------------------------------------------------------------------


def test_e_branch_protection_all_strict_returns_0_with_the_closing_line(
    monkeypatch, tmp_path, capsys, operator_alerts,
):
    monkeypatch.setattr(bp_mod, "list_repos", lambda: _repos("repo-a", "repo-b"))
    monkeypatch.setattr(bp_mod, "classic_pat_session", lambda: contextlib.nullcontext("fake-pat"))
    monkeypatch.setattr(
        bp_mod,
        "audit_one_repo",
        lambda repo_obj, _pat: bp_mod.RepoVerdict(name=repo_obj["name"], classification="STRICT"),
    )
    rc = bp_mod.main(["--output", str(tmp_path / "bp.tsv")])
    out = capsys.readouterr().out
    assert rc == 0
    assert _last_line(out) == "2 repos checked: 2 passed, 0 failed, 0 not determined."
    assert operator_alerts == []


def test_e_branch_protection_weak_only_returns_1(
    monkeypatch, tmp_path, capsys, operator_alerts,
):
    monkeypatch.setattr(bp_mod, "list_repos", lambda: _repos("repo-a", "repo-b"))
    monkeypatch.setattr(bp_mod, "classic_pat_session", lambda: contextlib.nullcontext("fake-pat"))

    def verdict(repo_obj, _pat):
        if repo_obj["name"] == "repo-a":
            return bp_mod.RepoVerdict(name="repo-a", classification="STRICT")
        return bp_mod.RepoVerdict(name="repo-b", classification="WEAK", failures=["enforce_admins=false"])

    monkeypatch.setattr(bp_mod, "audit_one_repo", verdict)
    rc = bp_mod.main(["--output", str(tmp_path / "bp.tsv")])
    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR: REPOS FAILING THE POLICY BAR OR UNKNOWN:" in err
    assert _last_line(err) == "2 repos checked: 1 passed, 1 failed, 0 not determined."
    assert len(operator_alerts) == 1
    assert operator_alerts[0]["consequence"] == "audit exited 1"


def test_e_rulesets_one_errored_repo_returns_2_and_counts_it(
    monkeypatch, tmp_path, capsys, operator_alerts,
):
    monkeypatch.setattr(rulesets_mod, "list_user_repos", lambda: _repos("repo-a", "repo-b"))

    def verdict(repo_obj):
        if repo_obj["name"] == "repo-a":
            return rulesets_mod.RepoVerdict(name="repo-a", default_branch="main")
        return rulesets_mod.RepoVerdict(name="repo-b", error="detail 500")

    monkeypatch.setattr(rulesets_mod, "audit_one", verdict)
    rc = rulesets_mod.main(["--output", str(tmp_path / "rs.tsv")])
    err = capsys.readouterr().err
    assert rc == 2
    assert "1 not determined" in err
    assert "2 repos checked: 1 passed, 0 failed, 1 not determined." in err
    assert len(operator_alerts) == 1
    assert operator_alerts[0]["consequence"] == "audit exited 2"


def test_e_readiness_not_ready_without_unknown_returns_1_and_keeps_its_closing_line(
    monkeypatch, tmp_path, capsys, operator_alerts,
):
    monkeypatch.setattr(readiness_mod, "list_repos", lambda: _repos("repo-a", "repo-b"))
    monkeypatch.setattr(readiness_mod, "classic_pat_session", lambda: contextlib.nullcontext("fake-pat"))

    def verdict(repo_obj, _pat):
        if repo_obj["name"] == "repo-a":
            return readiness_mod.RepoReadiness(name="repo-a", default_branch="main")
        return readiness_mod.RepoReadiness(
            name="repo-b", default_branch="main", failures=["no auto-merge workflow"],
        )

    monkeypatch.setattr(readiness_mod, "audit_one", verdict)
    rc = readiness_mod.main(["--output", str(tmp_path / "readiness.tsv")])
    err = capsys.readouterr().err
    assert rc == 1
    assert _last_line(err) == (
        "NOT READY FOR AUTO-MERGE: READY=1, NOT_READY=1, UNKNOWN=0 "
        "(UNKNOWN: could not be determined)."
    )
    assert len(operator_alerts) == 1
    assert operator_alerts[0]["consequence"] == "audit exited 1"
