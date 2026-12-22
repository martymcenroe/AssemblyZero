"""Tests for tools/enable_dependabot.py (#1331)."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import enable_dependabot
from enable_dependabot import (
    GROUPED_SECURITY_SWITCH_NOTE,
    dependabot_lane,
    enable_dependabot_for_repo,
    list_fleet_repos,
)


@pytest.fixture(autouse=True)
def _no_retry_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enable_dependabot.time, "sleep", lambda _s: None)

# ────────────────────────────────────────────────────────────────────
# enable_dependabot_for_repo — dry-run path
# ────────────────────────────────────────────────────────────────────


_NOT_SENT = object()


def _mock_get_response(
    status_code: int = 200,
    sa: dict | None = _NOT_SENT,
    private: object = False,
) -> MagicMock:
    """GET /repos answer. `private` is the visibility field GitHub always
    sends; pass _NOT_SENT to leave it out. Pass sa=None to model JSON null."""
    r = MagicMock()
    r.status_code = status_code
    body: dict = {"security_and_analysis": {} if sa is _NOT_SENT else sa}
    if private is not _NOT_SENT:
        body["private"] = private
    r.json.return_value = body
    r.text = ""
    return r


def _mock_put_or_patch_response(status_code: int = 204) -> MagicMock:
    r = MagicMock()
    r.status_code = status_code
    r.text = ""
    return r


def _routed_get(
    *,
    first_sa: object = _NOT_SENT,
    after_sa: object = _NOT_SENT,
    private: object = False,
    after_repo_status: int = 200,
    alerts_status: int = 204,
    fixes_status: int = 200,
    fixes_enabled: bool | None = True,
):
    """A requests.get stand-in that answers by URL, like GitHub does.

    The first GET /repos returns `first_sa` (the before-state); every later
    GET /repos returns `after_sa` (the read-back). Defaults model a repo
    where every setting applied.
    """
    resolved_after_sa = (
        {"dependabot_security_updates": {"status": "enabled"}}
        if after_sa is _NOT_SENT
        else after_sa
    )
    repo_gets = {"n": 0}

    def fake_get(url, **_kwargs):
        if url.endswith("/vulnerability-alerts"):
            return _mock_put_or_patch_response(alerts_status)
        if url.endswith("/automated-security-fixes"):
            r = _mock_put_or_patch_response(fixes_status)
            r.json.return_value = (
                {} if fixes_enabled is None else {"enabled": fixes_enabled, "paused": False}
            )
            return r
        repo_gets["n"] += 1
        if repo_gets["n"] == 1:
            return _mock_get_response(sa=first_sa, private=private)
        return _mock_get_response(
            status_code=after_repo_status, sa=resolved_after_sa, private=private,
        )

    return fake_get


def _assert_no_writes(mock_requests: MagicMock) -> None:
    assert not mock_requests.patch.called
    assert not mock_requests.put.called
    assert not mock_requests.post.called
    assert not mock_requests.delete.called


@patch("enable_dependabot.requests")
def test_dry_run_makes_no_mutations(mock_requests: MagicMock) -> None:
    """apply=False: one GET for the state read; no PATCH / PUT / POST / DELETE
    and no read-back GETs (#5106 R3)."""
    mock_requests.get.return_value = _mock_get_response(
        sa={"dependabot_security_updates": {"status": "disabled"}}
    )
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=False)
    assert result.ok is True
    assert mock_requests.get.call_count == 1
    _assert_no_writes(mock_requests)
    for v in result.actions.values():
        assert v.startswith("DRY-RUN")
    assert "READ-BACK" in result.actions


# ────────────────────────────────────────────────────────────────────
# Visibility and lane line (#5106, the pick that replaces R1)
# ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("private", [True, False])
@patch("enable_dependabot.requests")
def test_dry_run_line_names_visibility_lane_and_switch(
    mock_requests: MagicMock, private: bool,
) -> None:
    """The dry-run prints the repo's visibility and lane, and says the
    Settings-page switch is not set by the tool (GitHub has no REST
    endpoint for it)."""
    mock_requests.get.return_value = _mock_get_response(private=private)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=False)
    assert result.ok is True
    visibility = "private" if private else "public"
    line = result.actions["LANE"]
    assert line.startswith(f"DRY-RUN visibility={visibility}; {dependabot_lane(private)}; ")
    assert line.endswith(
        'the Settings-page switch "Grouped security updates" is not set by this tool'
    )
    assert GROUPED_SECURITY_SWITCH_NOTE in line
    _assert_no_writes(mock_requests)


def test_lane_descriptions_differ_by_visibility() -> None:
    assert dependabot_lane(True).startswith("private lane: grouped minor+patch, monthly")
    assert "one security-updates group per ecosystem" in dependabot_lane(True)
    assert dependabot_lane(False).startswith("public lane: ungrouped, weekly")
    assert "no security-updates group" in dependabot_lane(False)


@patch("enable_dependabot.requests")
def test_apply_line_names_visibility_without_dry_run(mock_requests: MagicMock) -> None:
    mock_requests.get.side_effect = _routed_get(first_sa={})
    mock_requests.patch.return_value = _mock_put_or_patch_response(200)
    mock_requests.put.return_value = _mock_put_or_patch_response(204)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=True)
    assert result.ok is True
    assert result.actions["LANE"].startswith("visibility=public; public lane: ")


@pytest.mark.parametrize("private", [_NOT_SENT, None, "true"])
@patch("enable_dependabot.requests")
def test_unknown_visibility_fails_closed_before_any_write(
    mock_requests: MagicMock, private: object,
) -> None:
    """A GET /repos without a boolean `private` fails the repo: no lane is
    named and nothing is written, even with apply=True."""
    mock_requests.get.return_value = _mock_get_response(private=private)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=True)
    assert result.ok is False
    assert "LANE" not in result.actions
    assert result.actions["GET /repos"].startswith("FAILED: GET /repos gave no boolean")
    _assert_no_writes(mock_requests)


@patch("enable_dependabot.requests")
def test_apply_makes_three_api_calls(mock_requests: MagicMock) -> None:
    """apply=True: GET (state) + PATCH + 2 PUTs, then 3 read-back GETs."""
    mock_requests.get.side_effect = _routed_get(first_sa={})
    mock_requests.patch.return_value = _mock_put_or_patch_response(200)
    mock_requests.put.return_value = _mock_put_or_patch_response(204)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=True)
    assert result.ok is True
    assert mock_requests.get.call_count == 4
    assert mock_requests.patch.call_count == 1
    assert mock_requests.put.call_count == 2
    assert all("DRY-RUN" not in v for v in result.actions.values())


@patch("enable_dependabot.requests")
def test_apply_records_http_status_per_action(mock_requests: MagicMock) -> None:
    mock_requests.get.side_effect = _routed_get(first_sa={})
    mock_requests.patch.return_value = _mock_put_or_patch_response(200)
    mock_requests.put.return_value = _mock_put_or_patch_response(204)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=True)
    assert "HTTP 200" in result.actions["PATCH security_and_analysis.dependabot_security_updates"]
    assert "HTTP 204" in result.actions["PUT vulnerability-alerts"]
    assert "HTTP 204" in result.actions["PUT automated-security-fixes"]


# ────────────────────────────────────────────────────────────────────
# Read-back after --apply (#5106 R3, #1340)
# ────────────────────────────────────────────────────────────────────


@patch("enable_dependabot.requests")
def test_apply_read_back_verifies_every_setting(mock_requests: MagicMock) -> None:
    """After the writes, each setting is read back with a GET and named."""
    mock_requests.get.side_effect = _routed_get(first_sa={})
    mock_requests.patch.return_value = _mock_put_or_patch_response(200)
    mock_requests.put.return_value = _mock_put_or_patch_response(204)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=True)
    assert result.ok is True
    urls = [c.args[0] for c in mock_requests.get.call_args_list]
    assert urls[1:] == [
        "https://api.github.com/repos/owner/repo",
        "https://api.github.com/repos/owner/repo/vulnerability-alerts",
        "https://api.github.com/repos/owner/repo/automated-security-fixes",
    ]
    assert result.actions["READ-BACK"] == (
        "verified: dependabot_security_updates=enabled, "
        "vulnerability-alerts=enabled, automated-security-fixes=enabled"
    )


@pytest.mark.parametrize(
    ("routing", "expected_fragment"),
    [
        (
            {"after_sa": {"dependabot_security_updates": {"status": "disabled"}}},
            "dependabot_security_updates expected enabled, got disabled",
        ),
        (
            {"after_sa": {}},
            "dependabot_security_updates expected enabled, got absent",
        ),
        (
            {"alerts_status": 404},
            "vulnerability-alerts expected enabled, got disabled",
        ),
        (
            {"fixes_enabled": False},
            "automated-security-fixes expected enabled, got disabled",
        ),
        (
            {"fixes_status": 403},
            "automated-security-fixes expected enabled, got HTTP 403",
        ),
    ],
)
@patch("enable_dependabot.requests")
def test_apply_read_back_mismatch_fails_and_names_it(
    mock_requests: MagicMock, routing: dict, expected_fragment: str,
) -> None:
    """Writes returned success, but a setting reads back wrong: the repo
    fails, and the action line names the setting, expected and observed."""
    mock_requests.get.side_effect = _routed_get(first_sa={}, **routing)
    mock_requests.patch.return_value = _mock_put_or_patch_response(200)
    mock_requests.put.return_value = _mock_put_or_patch_response(204)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=True)
    assert result.ok is False
    detail = result.actions["READ-BACK"]
    assert detail.startswith("FAILED READ-BACK: ")
    assert expected_fragment in detail


@pytest.mark.parametrize("after_sa", [None, {}])
@patch("enable_dependabot.requests")
def test_apply_read_back_private_repo_null_sa_verified_via_fixes(
    mock_requests: MagicMock, after_sa: dict | None,
) -> None:
    """GitHub omits security_and_analysis (null) on personal private repos.
    When vulnerability-alerts and automated-security-fixes both read back
    enabled, read-back succeeds (#5153)."""
    mock_requests.get.side_effect = _routed_get(
        first_sa=None, after_sa=after_sa, private=True,
    )
    mock_requests.patch.return_value = _mock_put_or_patch_response(200)
    mock_requests.put.return_value = _mock_put_or_patch_response(204)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=True)
    assert result.ok is True
    assert result.actions["READ-BACK"] == (
        "verified: dependabot_security_updates=omitted-on-private"
        "(verified via automated-security-fixes=enabled), "
        "vulnerability-alerts=enabled, automated-security-fixes=enabled"
    )


@patch("enable_dependabot.requests")
def test_apply_read_back_private_repo_populated_sa_enabled(
    mock_requests: MagicMock,
) -> None:
    """Private repo with security_and_analysis populated (e.g., GHAS org) still
    reports standard verified line (#5153)."""
    mock_requests.get.side_effect = _routed_get(
        first_sa={},
        after_sa={"dependabot_security_updates": {"status": "enabled"}},
        private=True,
    )
    mock_requests.patch.return_value = _mock_put_or_patch_response(200)
    mock_requests.put.return_value = _mock_put_or_patch_response(204)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=True)
    assert result.ok is True
    assert result.actions["READ-BACK"] == (
        "verified: dependabot_security_updates=enabled, "
        "vulnerability-alerts=enabled, automated-security-fixes=enabled"
    )


@pytest.mark.parametrize(
    ("routing", "expected_fragment"),
    [
        (
            {"private": False, "after_sa": None},
            "dependabot_security_updates expected enabled, got absent",
        ),
        (
            {
                "private": True,
                "after_sa": {"dependabot_security_updates": {"status": "disabled"}},
            },
            "dependabot_security_updates expected enabled, got disabled",
        ),
        (
            {"private": True, "after_sa": None, "after_repo_status": 500},
            "dependabot_security_updates expected enabled, got HTTP 500",
        ),
        (
            {"private": True, "after_sa": None, "alerts_status": 404},
            "vulnerability-alerts expected enabled, got disabled",
        ),
        (
            {"private": True, "after_sa": None, "fixes_enabled": False},
            "automated-security-fixes expected enabled, got disabled",
        ),
    ],
)
@patch("enable_dependabot.requests")
def test_apply_read_back_private_and_public_failure_modes_still_fail(
    mock_requests: MagicMock, routing: dict, expected_fragment: str,
) -> None:
    """Every genuine mismatch still fails loud on both private and public repos (#5153)."""
    mock_requests.get.side_effect = _routed_get(first_sa=None, **routing)
    mock_requests.patch.return_value = _mock_put_or_patch_response(200)
    mock_requests.put.return_value = _mock_put_or_patch_response(204)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=True)
    assert result.ok is False
    detail = result.actions["READ-BACK"]
    assert detail.startswith("FAILED READ-BACK: ")
    assert expected_fragment in detail


@patch("enable_dependabot.requests")
def test_apply_marks_non_2xx_as_error(mock_requests: MagicMock) -> None:
    """Non-success HTTP code on PATCH/PUT flips ok=False but doesn't crash."""
    mock_requests.get.return_value = _mock_get_response(sa={})
    mock_requests.patch.return_value = _mock_put_or_patch_response(403)
    mock_requests.put.return_value = _mock_put_or_patch_response(204)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=True)
    assert result.ok is False
    assert "HTTP 403" in result.actions["PATCH security_and_analysis.dependabot_security_updates"]


@patch("enable_dependabot.requests")
def test_get_failure_returns_early(mock_requests: MagicMock) -> None:
    """If GET /repos fails, return immediately with error — no further calls."""
    mock_requests.get.return_value = _mock_get_response(status_code=404)
    result = enable_dependabot_for_repo("owner", "nope", pat="fake", apply=True)
    assert result.ok is False
    assert "GET /repos" in result.actions
    assert "HTTP 404" in result.actions["GET /repos"]
    # No further mutations attempted
    assert not mock_requests.patch.called
    assert not mock_requests.put.called


@patch("enable_dependabot.requests")
def test_get_state_surfaced_in_result(mock_requests: MagicMock) -> None:
    """The before-state from GET is preserved in EnableResult.before."""
    sa = {
        "dependabot_security_updates": {"status": "disabled"},
        "secret_scanning": {"status": "enabled"},
    }
    mock_requests.get.return_value = _mock_get_response(sa=sa)
    result = enable_dependabot_for_repo("owner", "repo", pat="fake", apply=False)
    assert result.before == sa


# ────────────────────────────────────────────────────────────────────
# Fleet enumeration
# ────────────────────────────────────────────────────────────────────


@patch("enable_dependabot.subprocess")
def test_list_fleet_excludes_forks_and_archives(mock_subprocess: MagicMock) -> None:
    fake_stdout = """[
        {"name": "live", "nameWithOwner": "u/live", "isArchived": false, "isFork": false},
        {"name": "old", "nameWithOwner": "u/old", "isArchived": true, "isFork": false},
        {"name": "fork", "nameWithOwner": "u/fork", "isArchived": false, "isFork": true},
        {"name": "live2", "nameWithOwner": "u/live2", "isArchived": false, "isFork": false}
    ]"""
    mock_subprocess.run.return_value = MagicMock(returncode=0, stdout=fake_stdout, stderr="")
    repos = list_fleet_repos("u")
    assert repos == ["u/live", "u/live2"]


@patch("enable_dependabot.subprocess")
def test_list_fleet_exits_on_gh_failure(mock_subprocess: MagicMock) -> None:
    mock_subprocess.run.return_value = MagicMock(returncode=1, stdout="", stderr="auth error")
    with pytest.raises(SystemExit):
        list_fleet_repos("u")
