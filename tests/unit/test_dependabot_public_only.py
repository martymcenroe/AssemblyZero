"""#4750: the dependabot nightly acts only on public repositories.

On a private repository every approval and merge, and every @dependabot
rebase or recreate, runs workflows that spend GitHub Actions minutes. The
operator ruled on 2026-11-13 that this stays off until December, and that
public repositories may go ahead. These tests drive main() over a fleet of
one public and one private repository, with the real process_repo and
process_pr, and every action helper recorded with the repository it names.

#5105: a fleet sweep now acts on private repositories while the month's
private Actions Linux minutes stay under the 2,500-minute ceiling, failing
closed to public-only. The harness answers the billing usage call with
OVER_CEILING unless a test passes its own, so the #4750 tests below still see
the private repository skipped; the #5105 tests are at the end. Every
repository name here is invented.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

# Load the tools/ script as a module without polluting sys.path, as
# test_dependabot_review.py does.
TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
_spec = importlib.util.spec_from_file_location(
    "dependabot_review", TOOLS_DIR / "dependabot_review.py"
)
dr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dr)

# #4743: no test here may start `gh`, or git against a network remote.
pytestmark = pytest.mark.usefixtures("no_network_commands")

PUBLIC = "o/public"
PRIVATE = "o/private"
SKIP_LABEL = "Skipped (private, #4750)"
BILLING_ENDPOINT = "users/o/settings/billing/usage?year=2026&month=12"


def _usage(minutes: dict[str, list[float]]) -> str:
    """A billing usage report in the shape GitHub returns: one Actions Linux
    entry per repository per listed day, and beside each repository an
    Actions storage entry large enough to cross the ceiling if it counted."""
    items = []
    for repo, days in minutes.items():
        name = repo.split("/")[1]
        for day, quantity in enumerate(days, start=1):
            items.append({
                "date": f"2026-12-{day:02d}T00:00:00Z", "product": "actions",
                "sku": "Actions Linux", "quantity": quantity,
                "unitType": "Minutes", "pricePerUnit": 0.006,
                "grossAmount": quantity * 0.006,
                "discountAmount": quantity * 0.006, "netAmount": 0,
                "repositoryName": name,
            })
        items.append({
            "date": "2026-12-01T00:00:00Z", "product": "actions",
            "sku": "Actions storage", "quantity": 99999,
            "unitType": "GigabyteHours", "pricePerUnit": 0.0,
            "grossAmount": 0, "discountAmount": 0, "netAmount": 0,
            "repositoryName": name,
        })
    return json.dumps({"usageItems": items})


UNDER_CEILING = (0, _usage({PRIVATE: [300, 25], PUBLIC: [1402]}), "")
OVER_CEILING = (0, _usage({PRIVATE: [2500], PUBLIC: [1402]}), "")

# The helpers that act on a PR or read its state, each recorded with the
# repository it was called for. All but list_dependabot_prs and
# has_automated_review take (number or pr, repo, ...).
_ACTIONS = {
    "approve_pr": True,
    "squash_merge": dr.Outcome("merged", "merged by the external merge driver"),
    "wait_for_mergeable": True,
    "comment_on_pr": None,
    "review_comment_on_pr": True,
    "request_dependabot_rebase": None,
    "request_dependabot_recreate": None,
    "inject_no_issue": True,
    "is_pr_branch_stale": False,
    "already_deferred_at_head": False,
}


def _pr(number: int = 1) -> dr.PRInfo:
    return dr.PRInfo(
        number=number, title=f"bump p{number}", author_login="app/dependabot",
        body="", head_ref=f"dependabot/pip/p{number}", head_oid="sha-a",
        created_at="2026-11-01T00:00:00Z",
    )


@contextmanager
def _fleet(tmp_path: Path, extra_argv: list[str], *,
           listed_visibility: dict[str, str | None],
           view_results: dict[str, tuple[int, str, str]] | None = None,
           fleet: bool = True, repo: str = PUBLIC,
           billing: tuple[int, str, str] | Exception = OVER_CEILING,
           driver_ready: bool = True):
    """Run main() with no network. ``listed_visibility`` is what the fleet
    listing reports per repository (None leaves the field out);
    ``view_results`` is what ``gh repo view`` returns per repository;
    ``billing`` is what the billing usage call returns, or raises;
    ``driver_ready`` is whether the external merge driver can merge."""
    view_results = view_results or {}
    calls: list[tuple[str, str]] = []
    gh_cmds: list[list[str]] = []
    main_repo = tmp_path / "main"
    (main_repo / ".git").mkdir(parents=True)

    def fake_run(cmd, *args, **kwargs):
        gh_cmds.append(list(cmd))
        if cmd[:2] == ["gh", "api"]:
            if isinstance(billing, Exception):
                raise billing
            code, out, err = billing
            return subprocess.CompletedProcess(cmd, code, out, err)
        if cmd[:3] == ["gh", "repo", "list"]:
            rows = []
            for name, vis in listed_visibility.items():
                row = {"name": name.split("/")[1], "nameWithOwner": name,
                       "isArchived": False, "isFork": False}
                if vis is not None:
                    row["visibility"] = vis
                rows.append(row)
            return subprocess.CompletedProcess(cmd, 0, json.dumps(rows), "")
        if cmd[:3] == ["gh", "search", "prs"]:
            rows = [{"repository": {"nameWithOwner": n}}
                    for n in listed_visibility]
            return subprocess.CompletedProcess(cmd, 0, json.dumps(rows), "")
        if cmd[:3] == ["gh", "repo", "view"]:
            code, out, err = view_results[cmd[3]]
            return subprocess.CompletedProcess(cmd, code, out, err)
        raise AssertionError(f"command this test does not expect: {cmd}")

    def recorder(name, result):
        def fake(*args, **kwargs):
            target = args[1] if len(args) > 1 else kwargs.get("repo")
            calls.append((name, str(target)))
            return result
        return fake

    def fake_list_prs(repo_full):
        calls.append(("list_dependabot_prs", repo_full))
        return [_pr()]

    def fake_has_review(pr, repo_full):
        calls.append(("has_automated_review", repo_full))
        return False

    def fake_target(repo_full, default_parent):
        path = tmp_path / "clones" / repo_full.split("/")[1]
        path.mkdir(parents=True, exist_ok=True)
        return path

    def fake_create(target_repo, number):
        worktree = tmp_path / "wt" / f"{target_repo.name}-{number}"
        worktree.mkdir(parents=True, exist_ok=True)
        return worktree, f"dependabot-audit-{number}"

    def fake_tests(worktree):
        calls.append(("run_tests_detailed", worktree.name))
        return 0, "1 passed"

    argv = ["dependabot_review.py", "--main-repo", str(main_repo),
            "--no-run-log"]
    argv += ["--fleet"] if fleet else ["--repo", repo]
    argv += extra_argv
    with ExitStack() as stack:
        def stub(name, **kwargs):
            return stack.enter_context(patch.object(dr, name, **kwargs))

        stack.enter_context(patch.object(sys, "argv", argv))
        stub("GITHUB_USER", new="o")
        stub("billing_month", return_value=(2026, 12))
        stub("merge_driver_unready", return_value=None if driver_ready
             else dr._merge_driver.dependabot_failure(
                 "not_configured", "the external merge driver is not "
                 "configured (stubbed)"))
        stub("IN_FLIGHT_LEDGER", new=tmp_path / "ledger" / "in-flight.json")
        stub("guard_not_worktree")
        stub("_force_utf8_streams")
        stub("setup_run_log")
        stub("run", side_effect=fake_run)
        stub("list_dependabot_prs", side_effect=fake_list_prs)
        stub("has_automated_review", side_effect=fake_has_review)
        stub("resolve_target_repo_dir", side_effect=fake_target)
        stub("check_for_orphan_worktrees", return_value=[])
        stub("create_audit_worktree", side_effect=fake_create)
        stub("cleanup_worktree", return_value=True)
        stub("checkout_pr_into_worktree", return_value=True)
        stub("_pr_changed_files", return_value=["poetry.lock"])
        stub("fake_root_guard_gap", return_value=([], ""))
        stub("evict_poetry_venv")
        stub("install_deps", return_value=True)
        stub("run_tests_detailed", side_effect=fake_tests)
        stub("run_baseline_gate", return_value=(0, ""))
        for name, result in _ACTIONS.items():
            stub(name, side_effect=recorder(name, result))
        stub("alert_operator")
        stack.enter_context(patch.object(dr.time, "sleep"))
        yield SimpleNamespace(calls=calls, gh_cmds=gh_cmds)


def _touched(calls: list[tuple[str, str]], repo: str) -> list[str]:
    """Every recorded call that acted on, listed or tested ``repo``."""
    short = repo.split("/")[1]
    return [name for name, target in calls
            if target == repo or target.startswith(f"{short}-")]


def _summary_lists(out: str) -> dict[str, list[str]]:
    """The lists the Summary printed, keyed by the label before the colon."""
    assert out.count("=== Summary ===") == 1, "expected exactly one Summary"
    section = out.split("=== Summary ===", 1)[1]
    lists: dict[str, list[str]] = {}
    for line in section.splitlines():
        stripped = line.strip()
        if "[" in stripped and stripped.endswith("]"):
            label = stripped.split(":", 1)[0]
            lists[label] = ast.literal_eval(stripped[stripped.index("["):])
    return lists


def _skip_lines(out: str, repo: str) -> list[str]:
    return [ln for ln in out.splitlines()
            if ln.strip().startswith(f"[SKIP] {repo}:")]


# ---------------------------------------------------------------------------
# #4750 test 1: the public repository is processed, the private one untouched
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("extra_argv", [
    pytest.param(["--workers", "3"], id="worker-pool"),
    pytest.param(["--workers", "1"], id="sequential"),
    pytest.param(["--limit", "5"], id="pre-pass-and-limit"),
])
def test_private_repo_gets_no_review_comment_merge_or_test(tmp_path, capsys,
                                                          extra_argv):
    with _fleet(tmp_path, extra_argv,
                listed_visibility={PUBLIC: "PUBLIC",
                                   PRIVATE: "PRIVATE"}) as h:
        dr.main()
    out = capsys.readouterr().out

    # The public repository went through the whole merge path.
    public = _touched(h.calls, PUBLIC)
    for name in ("list_dependabot_prs", "run_tests_detailed", "approve_pr",
                 "wait_for_mergeable", "squash_merge"):
        assert name in public, (name, public)
    # The private one was not even listed.
    assert _touched(h.calls, PRIVATE) == []
    assert not [c for c in h.gh_cmds if PRIVATE in c
                and c[:3] != ["gh", "repo", "list"]]
    assert _summary_lists(out)["Merged"] == [f"{PUBLIC}#1"]
    assert len(_skip_lines(out, PRIVATE)) == 1
    assert "visibility is PRIVATE" in _skip_lines(out, PRIVATE)[0]
    assert f"REPO: {PRIVATE}" not in out


def test_repo_mode_skips_a_private_repo(tmp_path, capsys):
    with _fleet(tmp_path, [], listed_visibility={}, fleet=False, repo=PRIVATE,
                view_results={PRIVATE: (0, "PRIVATE\n", "")}) as h:
        dr.main()
    out = capsys.readouterr().out

    assert _touched(h.calls, PRIVATE) == []
    assert len(_skip_lines(out, PRIVATE)) == 1
    assert _summary_lists(out)[SKIP_LABEL] == [PRIVATE]
    # #5105: a sweep of one named repository reads no billing.
    assert not [c for c in h.gh_cmds if c[:2] == ["gh", "api"]]
    assert "Private Actions minutes this month" not in out


# ---------------------------------------------------------------------------
# #4750 test 2: a visibility that cannot be read means skipped, reason printed
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fleet", [
    pytest.param(True, id="fleet-listing-without-visibility"),
    pytest.param(False, id="repo-mode"),
])
def test_unreadable_visibility_skips_the_repo_and_says_why(tmp_path, capsys,
                                                         fleet):
    failed = (1, "", "HTTP 502: Bad Gateway")
    with _fleet(tmp_path, ["--workers", "1"], fleet=fleet, repo=PRIVATE,
                listed_visibility={PUBLIC: "PUBLIC", PRIVATE: None},
                view_results={PRIVATE: failed}) as h:
        dr.main()
    out = capsys.readouterr().out

    assert _touched(h.calls, PRIVATE) == []
    lines = _skip_lines(out, PRIVATE)
    assert len(lines) == 1, lines
    assert "visibility could not be read" in lines[0]
    assert "HTTP 502: Bad Gateway" in lines[0]
    assert "treated as private" in lines[0]
    assert _summary_lists(out)[SKIP_LABEL] == [PRIVATE]


# ---------------------------------------------------------------------------
# #4750 test 3: the switch on means the private repository is processed
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("how", ["flag", "constant"])
def test_switch_on_processes_the_private_repo(tmp_path, capsys, how):
    """#5105: under the ceiling, the switch (on by default) or, with the
    switch off, --include-private lets the private repository through."""
    extra = ["--workers", "1"] + (["--include-private"] if how == "flag"
                                  else [])
    with ExitStack() as stack:
        stack.enter_context(
            patch.object(dr, "INCLUDE_PRIVATE_REPOS", how == "constant"))
        h = stack.enter_context(_fleet(
            tmp_path, extra, billing=UNDER_CEILING,
            listed_visibility={PUBLIC: "PUBLIC", PRIVATE: "PRIVATE"}))
        dr.main()
    out = capsys.readouterr().out

    private = _touched(h.calls, PRIVATE)
    for name in ("run_tests_detailed", "approve_pr", "squash_merge"):
        assert name in private, (name, private)
    assert _skip_lines(out, PRIVATE) == []
    lists = _summary_lists(out)
    assert sorted(lists["Merged"]) == [f"{PRIVATE}#1", f"{PUBLIC}#1"]
    assert SKIP_LABEL not in lists


def test_the_switch_defaults_on_behind_the_ruled_ceiling():
    """#5105 R3: private repositories run by default, behind the operator's
    ruling of 2,500 private Linux minutes a month."""
    assert dr.INCLUDE_PRIVATE_REPOS is True
    assert dr.PRIVATE_MINUTES_CEILING == 2500


# ---------------------------------------------------------------------------
# #4750 test 4: the zero-review pre-pass skips a private repository's PR
# ---------------------------------------------------------------------------

def test_prepass_skips_a_private_repos_pr(tmp_path, capsys):
    with _fleet(tmp_path, ["--limit", "5"],
                listed_visibility={PUBLIC: "PUBLIC",
                                   PRIVATE: "PRIVATE"}) as h:
        dr.main()
    out = capsys.readouterr().out

    prepass = out.split("Zero-review pre-pass", 1)[1].split("PRE-PASS REPO", 1)[0]
    assert f"{PUBLIC}#1" in prepass
    assert PRIVATE not in prepass
    assert f"PRE-PASS REPO: {PUBLIC}" in out
    assert f"PRE-PASS REPO: {PRIVATE}" not in out
    # The pre-pass never even read the private repository's reviews.
    assert ("has_automated_review", PRIVATE) not in h.calls
    assert ("has_automated_review", PUBLIC) in h.calls


# ---------------------------------------------------------------------------
# #4750 test 5: the Summary lists the skipped private repositories
# ---------------------------------------------------------------------------

def test_summary_lists_skipped_private_repos_apart(tmp_path, capsys):
    other = "o/private-two"
    with _fleet(tmp_path, ["--workers", "1"],
                listed_visibility={PUBLIC: "PUBLIC", PRIVATE: "PRIVATE",
                                   other: "INTERNAL"}):
        dr.main()
    out = capsys.readouterr().out

    lists = _summary_lists(out)
    assert lists[SKIP_LABEL] == [PRIVATE, other]
    assert lists["Merged"] == [f"{PUBLIC}#1"]
    for label in ("Merged", "Deferred", "Errored"):
        assert PRIVATE not in " ".join(lists[label])
        assert other not in " ".join(lists[label])
    # The skipped list sits inside the Summary, after the outcome lists.
    summary = out.split("=== Summary ===", 1)[1]
    assert summary.index("Errored") < summary.index(SKIP_LABEL)


def test_fleet_listing_visibility_needs_no_second_call(tmp_path, capsys):
    """R2: visibility is read in each run, from the fleet listing when it has
    it, so a listed repository costs no gh repo view."""
    with _fleet(tmp_path, ["--workers", "1"],
                listed_visibility={PUBLIC: "PUBLIC",
                                   PRIVATE: "PRIVATE"}) as h:
        dr.main()
    capsys.readouterr()
    assert not [c for c in h.gh_cmds if c[:3] == ["gh", "repo", "view"]]
    # main() starts each run from an empty record.
    assert dr._REPO_VISIBILITY == {PUBLIC: "PUBLIC", PRIVATE: "PRIVATE"}
    dr._REPO_VISIBILITY["o/stale"] = "PUBLIC"
    with _fleet(tmp_path / "again", ["--workers", "1"],
                listed_visibility={PUBLIC: "PUBLIC"},
                billing=(0, _usage({PUBLIC: [5]}), "")):
        dr.main()
    capsys.readouterr()
    assert "o/stale" not in dr._REPO_VISIBILITY


# ---------------------------------------------------------------------------
# #5105: private repositories behind the monthly private-minutes ceiling
# ---------------------------------------------------------------------------

BUDGET_LINE = "Private Actions minutes this month (#5105): "
SKIPPED_LINE = "Private repositories skipped this run (#5105): "


def _budget_lines(out: str) -> list[str]:
    return [ln for ln in out.splitlines() if ln.startswith(BUDGET_LINE)]


def _budget_line(shown: str, ceiling: str = "2500") -> str:
    """The startup line, whole, for ``shown`` minutes against ``ceiling``."""
    return (f"{BUDGET_LINE}{shown} / {ceiling} (2026-12, Actions Linux, "
            f"private repositories only)")


def _skipped_reason(out: str) -> str:
    """The one line saying why private repositories were skipped."""
    lines = [ln for ln in out.splitlines() if ln.startswith(SKIPPED_LINE)]
    assert len(lines) == 1, lines
    return lines[0]


def _billing_calls(gh_cmds: list[list[str]]) -> list[list[str]]:
    return [c for c in gh_cmds if c[:2] == ["gh", "api"]]


def _assert_private_ran(out: str, calls) -> None:
    private = _touched(calls, PRIVATE)
    for name in ("run_tests_detailed", "approve_pr", "squash_merge"):
        assert name in private, (name, private)
    lists = _summary_lists(out)
    assert sorted(lists["Merged"]) == [f"{PRIVATE}#1", f"{PUBLIC}#1"]
    assert SKIP_LABEL not in lists
    assert not [ln for ln in out.splitlines() if ln.startswith(SKIPPED_LINE)]


def _assert_public_only(out: str, calls) -> None:
    assert _touched(calls, PRIVATE) == []
    lists = _summary_lists(out)
    assert lists["Merged"] == [f"{PUBLIC}#1"]
    assert lists[SKIP_LABEL] == [PRIVATE]
    assert "Private repositories included this run" not in out


def test_r1_under_the_ceiling_private_and_public_both_run(tmp_path, capsys):
    """R1 (a): 325 private minutes and 1,402 public ones: the private total
    is 325, under 2,500, so private repositories run. The storage entries
    and the public minutes are left out of the sum."""
    with _fleet(tmp_path, ["--workers", "1"], billing=UNDER_CEILING,
                listed_visibility={PUBLIC: "PUBLIC",
                                   PRIVATE: "PRIVATE"}) as h:
        dr.main()
    out = capsys.readouterr().out

    assert _budget_lines(out) == [_budget_line("325")]
    assert [c[2] for c in _billing_calls(h.gh_cmds)] == [BILLING_ENDPOINT]
    _assert_private_ran(out, h.calls)


def test_r1_public_minutes_never_count_against_the_ceiling(tmp_path, capsys):
    with _fleet(tmp_path, ["--workers", "1"],
                billing=(0, _usage({PRIVATE: [2499],
                                    PUBLIC: [100000]}), ""),
                listed_visibility={PUBLIC: "PUBLIC",
                                   PRIVATE: "PRIVATE"}) as h:
        dr.main()
    out = capsys.readouterr().out

    assert _budget_lines(out)[0].startswith(f"{BUDGET_LINE}2499 / 2500 ")
    _assert_private_ran(out, h.calls)


@pytest.mark.parametrize("days, shown", [
    pytest.param([2500], "2500", id="at-the-ceiling"),
    pytest.param([2499.5, 0.5], "2500", id="at-the-ceiling-over-two-days"),
    pytest.param([1800, 1200.25], "3000.25", id="over-the-ceiling"),
])
@pytest.mark.parametrize("extra_argv", [
    pytest.param(["--workers", "3"], id="worker-pool"),
    pytest.param(["--limit", "5"], id="pre-pass-and-limit"),
])
def test_r1_at_or_over_the_ceiling_skips_private_keeps_public(
        tmp_path, capsys, days, shown, extra_argv):
    """R1 (b): at 2,500 private minutes or more, private repositories are
    skipped for the rest of the month and public ones run as usual."""
    with _fleet(tmp_path, extra_argv,
                billing=(0, _usage({PRIVATE: days, PUBLIC: [10]}), ""),
                listed_visibility={PUBLIC: "PUBLIC",
                                   PRIVATE: "PRIVATE"}) as h:
        dr.main()
    out = capsys.readouterr().out

    assert _budget_lines(out) == [_budget_line(shown)]
    assert _skipped_reason(out) == (
        f"{SKIPPED_LINE}{shown} private minutes this month reached the "
        f"2500-minute ceiling.")
    _assert_public_only(out, h.calls)
    assert f"PRE-PASS REPO: {PRIVATE}" not in out


@pytest.mark.parametrize("billing, listed, views, reason", [
    pytest.param((1, "", "HTTP 403: Resource not accessible (stub)"),
                 {}, {}, "the billing usage API failed (HTTP 403: Resource "
                 "not accessible (stub))", id="http-error"),
    pytest.param(FileNotFoundError(2, "No such file or directory"),
                 {}, {}, "the billing usage API could not be called "
                 "(FileNotFoundError", id="gh-missing"),
    pytest.param((0, "{not json", ""), {}, {},
                 "the billing usage API returned malformed JSON",
                 id="malformed-json"),
    pytest.param((0, json.dumps({"usage": []}), ""), {}, {},
                 "unexpected JSON (no usageItems list)",
                 id="no-usage-items"),
    pytest.param((0, json.dumps({"usageItems": [
        {"sku": "Actions Linux", "repositoryName": "private",
         "unitType": "Minutes"}]}), ""), {}, {},
                 "unexpected JSON (an Actions Linux entry without",
                 id="entry-without-quantity"),
    pytest.param((0, json.dumps({"usageItems": [
        {"sku": "Actions Linux", "repositoryName": "private",
         "unitType": "Minutes", "quantity": -5}]}), ""), {}, {},
                 "unexpected JSON (an Actions Linux entry without",
                 id="negative-quantity"),
    pytest.param((0, _usage({"o/gone": [1], PRIVATE: [1]}), ""), {},
                 {"o/gone": (1, "", "GraphQL: Could not resolve (stub)")},
                 "the visibility of a repository billed this month could "
                 "not be resolved", id="unknown-visibility"),
    pytest.param((0, _usage({PRIVATE: [1]}), ""), {PRIVATE: None},
                 {PRIVATE: (1, "", "HTTP 502: Bad Gateway")},
                 "the visibility of a repository billed this month could "
                 "not be resolved", id="listed-without-visibility"),
])
def test_r2_an_unreadable_billing_report_fails_closed_to_public_only(
        tmp_path, capsys, billing, listed, views, reason):
    """R2: an HTTP error, a missing gh, malformed or unexpected JSON, or a
    billed repository whose visibility cannot be resolved skips every
    private repository, says why once, and public repositories still run."""
    listed_visibility = {PUBLIC: "PUBLIC", PRIVATE: "PRIVATE", **listed}
    with _fleet(tmp_path, ["--workers", "1"], billing=billing,
                listed_visibility=listed_visibility,
                view_results=views) as h:
        dr.main()
    out = capsys.readouterr().out

    assert _budget_lines(out) == [_budget_line("unknown")]
    line = _skipped_reason(out)
    assert line.startswith(
        f"{SKIPPED_LINE}failing closed, this month's private minutes are "
        f"unknown: "), line
    assert reason in line, line
    assert out.count("failing closed") == 1
    assert len(_billing_calls(h.gh_cmds)) == 1
    _assert_public_only(out, h.calls)


@pytest.mark.parametrize("extra_argv", [
    pytest.param([], id="default"),
    pytest.param(["--public-only"], id="public-only"),
    pytest.param(["--limit", "5"], id="limit"),
    pytest.param(["--private-minutes-ceiling", "100"], id="ceiling-flag"),
])
def test_r3_every_fleet_run_starts_with_the_budget_line(tmp_path, capsys,
                                                        extra_argv):
    with _fleet(tmp_path, extra_argv, billing=UNDER_CEILING,
                listed_visibility={PUBLIC: "PUBLIC", PRIVATE: "PRIVATE"}):
        dr.main()
    out = capsys.readouterr().out

    ceiling = ("100" if "--private-minutes-ceiling" in extra_argv
               else "2500")
    lines = _budget_lines(out)
    assert lines == [_budget_line("325", ceiling)]
    # It comes before any repository is acted on.
    first_action = min(out.index(m) for m in ("REPO: ", "PRE-PASS")
                       if m in out)
    assert out.index(lines[0]) < first_action


def test_r3_public_only_overrides_private_even_under_budget(tmp_path, capsys):
    with _fleet(tmp_path, ["--workers", "1", "--public-only"],
                billing=UNDER_CEILING,
                listed_visibility={PUBLIC: "PUBLIC",
                                   PRIVATE: "PRIVATE"}) as h:
        dr.main()
    out = capsys.readouterr().out

    assert _budget_lines(out)[0].startswith(f"{BUDGET_LINE}325 / 2500 ")
    assert _skipped_reason(out) == f"{SKIPPED_LINE}--public-only was passed."
    _assert_public_only(out, h.calls)


@pytest.mark.parametrize("ceiling, days, runs", [
    pytest.param("300", [325], False, id="lowered-below-the-month"),
    pytest.param("4000", [2600], True, id="raised-above-the-month"),
    pytest.param("0", [0], False, id="zero-skips-private"),
])
def test_r3_the_ceiling_flag_overrides_the_ruling(tmp_path, capsys, ceiling,
                                                   days, runs):
    with _fleet(tmp_path, ["--workers", "1", "--private-minutes-ceiling",
                           ceiling],
                billing=(0, _usage({PRIVATE: days, PUBLIC: [1]}), ""),
                listed_visibility={PUBLIC: "PUBLIC",
                                   PRIVATE: "PRIVATE"}) as h:
        dr.main()
    out = capsys.readouterr().out

    shown = str(days[0])
    assert _budget_lines(out)[0].startswith(
        f"{BUDGET_LINE}{shown} / {ceiling} ")
    if runs:
        _assert_private_ran(out, h.calls)
    else:
        assert _skipped_reason(out) == (
            f"{SKIPPED_LINE}{shown} private minutes this month reached the "
            f"{ceiling}-minute ceiling.")
        _assert_public_only(out, h.calls)


def test_r3_switch_off_makes_the_fleet_public_only(tmp_path, capsys):
    with ExitStack() as stack:
        stack.enter_context(patch.object(dr, "INCLUDE_PRIVATE_REPOS", False))
        h = stack.enter_context(_fleet(
            tmp_path, ["--workers", "1"], billing=UNDER_CEILING,
            listed_visibility={PUBLIC: "PUBLIC", PRIVATE: "PRIVATE"}))
        dr.main()
    out = capsys.readouterr().out

    assert _budget_lines(out)[0].startswith(f"{BUDGET_LINE}325 / 2500 ")
    assert "the INCLUDE_PRIVATE_REPOS switch is off" in _skipped_reason(out)
    _assert_public_only(out, h.calls)


@pytest.mark.parametrize("bad_argv", [
    pytest.param(["--private-minutes-ceiling", "-1"], id="negative-ceiling"),
    pytest.param(["--public-only", "--include-private"], id="contradiction"),
])
def test_contradictory_or_negative_flags_stop_before_anything_runs(
        tmp_path, capsys, bad_argv):
    with (_fleet(tmp_path, bad_argv, billing=UNDER_CEILING,
                 listed_visibility={PUBLIC: "PUBLIC",
                                    PRIVATE: "PRIVATE"}) as h,
          pytest.raises(SystemExit) as exc):
        dr.main()
    assert exc.value.code not in (0, None)
    assert h.gh_cmds == []
    assert h.calls == []


def test_repo_mode_with_include_private_reads_no_billing(tmp_path, capsys):
    """A sweep of one named repository behaves as before #5105: with
    --include-private it acts on the private repository and never reads the
    billing report, even when this month is over the ceiling."""
    with _fleet(tmp_path, ["--include-private"], listed_visibility={},
                fleet=False, repo=PRIVATE, billing=OVER_CEILING) as h:
        dr.main()
    out = capsys.readouterr().out

    private = _touched(h.calls, PRIVATE)
    for name in ("run_tests_detailed", "approve_pr", "squash_merge"):
        assert name in private, (name, private)
    assert _billing_calls(h.gh_cmds) == []
    assert _budget_lines(out) == []


def test_a_merge_driver_that_cannot_merge_skips_private(tmp_path, capsys):
    """Under the ceiling, a private repository is still skipped when the
    external merge driver could not merge it: a night that cannot merge
    would spend private minutes for nothing."""
    with _fleet(tmp_path, ["--workers", "1"], billing=UNDER_CEILING,
                driver_ready=False,
                listed_visibility={PUBLIC: "PUBLIC",
                                   PRIVATE: "PRIVATE"}) as h:
        dr.main()
    out = capsys.readouterr().out

    assert _skipped_reason(out) == (
        f"{SKIPPED_LINE}the external merge driver is not configured "
        f"(stubbed), so no private repository's PR could be merged.")
    assert _touched(h.calls, PRIVATE) == []
    assert _summary_lists(out)[SKIP_LABEL] == [PRIVATE]


# merge_driver_unready reads the real environment variable and file; the
# driver here is an invented file under tmp_path.

def test_merge_driver_unready_when_unset(monkeypatch):
    monkeypatch.delenv(dr._merge_driver.DRIVER_ENV, raising=False)
    blocker = dr.merge_driver_unready()
    assert blocker is not None
    assert blocker.stage == "not_configured"
    assert not blocker.merged


def test_merge_driver_unready_names_no_path(tmp_path, monkeypatch):
    missing = tmp_path / "invented-driver-home" / "land.py"
    monkeypatch.setenv(dr._merge_driver.DRIVER_ENV, str(missing))
    blocker = dr.merge_driver_unready()
    assert blocker.stage == "not_configured"
    assert "invented-driver-home" not in blocker.detail
    assert str(tmp_path) not in blocker.detail


def test_merge_driver_unready_without_the_dependabot_mode(tmp_path,
                                                          monkeypatch):
    driver = tmp_path / "invented-driver-home" / "land.py"
    driver.parent.mkdir()
    driver.write_text("print('no such mode here')\n", encoding="utf-8")
    monkeypatch.setenv(dr._merge_driver.DRIVER_ENV, str(driver))
    blocker = dr.merge_driver_unready()
    assert blocker.stage == "no_dependabot_mode"
    assert "invented-driver-home" not in blocker.detail


def test_merge_driver_unready_when_unreadable(tmp_path, monkeypatch):
    driver = tmp_path / "invented-driver-home" / "land.py"
    driver.parent.mkdir()
    driver.write_text("x\n", encoding="utf-8")
    monkeypatch.setenv(dr._merge_driver.DRIVER_ENV, str(driver))

    def unreadable(path):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(dr._merge_driver, "has_dependabot_mode", unreadable)
    blocker = dr.merge_driver_unready()
    assert blocker.stage == "driver_unreadable"
    assert "PermissionError" in blocker.detail
    assert "invented-driver-home" not in blocker.detail


def test_merge_driver_ready_with_the_dependabot_mode(tmp_path, monkeypatch):
    driver = tmp_path / "invented-driver-home" / "land.py"
    driver.parent.mkdir()
    driver.write_text(f"FLAG = '{dr._merge_driver.DEPENDABOT_FLAG}'\n",
                      encoding="utf-8")
    monkeypatch.setenv(dr._merge_driver.DRIVER_ENV, str(driver))
    assert dr.merge_driver_unready() is None
