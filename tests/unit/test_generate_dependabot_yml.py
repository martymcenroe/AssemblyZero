"""Unit tests for tools/generate_dependabot_yml.py (#1569).

All network is mocked — no real GitHub calls, no PAT decryption. Lives in
tests/unit/ so CI's fast gate runs it (#1580).
"""
import base64
import re
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest import mock

import jsonschema
import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import generate_dependabot_yml as g  # noqa: E402

# The exact parasitic regex pr-sentinel uses to extract Closes directives.
SENTINEL_RE = re.compile(r"\b(close[sd]?)\s+#(\d+)", re.IGNORECASE)

# An invented repository name; tests never name a real repository.
REPO = "example-repo"

# The part of GitHub's dependabot.yml v2 schema these files use, from the
# "Dependabot options reference": top-level `version` and `updates`, and
# per-update the keys below, with no others allowed.
DEPENDABOT_V2_SCHEMA = {
    "type": "object",
    "required": ["version", "updates"],
    "additionalProperties": False,
    "properties": {
        "version": {"const": 2},
        "updates": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["package-ecosystem", "directory", "schedule"],
                "additionalProperties": False,
                "properties": {
                    "package-ecosystem": {
                        "enum": ["pip", "npm", "docker", "github-actions"],
                    },
                    "directory": {"type": "string", "pattern": "^/"},
                    "schedule": {
                        "type": "object",
                        "required": ["interval"],
                        "additionalProperties": False,
                        "properties": {
                            "interval": {"enum": ["daily", "weekly", "monthly"]},
                            "day": {"enum": [
                                "monday", "tuesday", "wednesday", "thursday",
                                "friday", "saturday", "sunday",
                            ]},
                            "time": {"type": "string", "pattern": "^[0-2][0-9]:[0-5][0-9]$"},
                            "timezone": {"type": "string"},
                        },
                        # `day` applies to a weekly schedule only.
                        "if": {"properties": {"interval": {"const": "weekly"}}},
                        "else": {"not": {"required": ["day"]}},
                    },
                    "open-pull-requests-limit": {"type": "integer", "minimum": 0},
                    "labels": {"type": "array", "items": {"type": "string"}},
                    "commit-message": {
                        "type": "object",
                        "properties": {"prefix": {"type": "string"}},
                        "additionalProperties": False,
                    },
                    "groups": {
                        "type": "object",
                        "minProperties": 1,
                        # A group identifier starts and ends with a letter and
                        # holds letters, pipes, underscores or hyphens.
                        "propertyNames": {"pattern": "^[A-Za-z]([A-Za-z|_-]*[A-Za-z])?$"},
                        "additionalProperties": {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {
                                "applies-to": {
                                    "enum": ["version-updates", "security-updates"],
                                },
                                "patterns": {"type": "array", "items": {"type": "string"}},
                                "update-types": {
                                    "type": "array",
                                    "items": {"enum": ["major", "minor", "patch"]},
                                },
                            },
                        },
                    },
                },
            },
        },
    },
}

ALL_ECOSYSTEMS = g.ecosystems_for_markers({"pyproject.toml", "package.json", "Dockerfile"})


def _resp(status_code=200, json_data=None):
    m = mock.Mock()
    m.status_code = status_code
    m.json.return_value = json_data if json_data is not None else {}
    m.raise_for_status = mock.Mock()
    return m


# ── render reuse ─────────────────────────────────────────────────────


@pytest.mark.parametrize("private", [True, False])
def test_render_reuses_scaffolder_format(private):
    """The backfilled file is byte-identical to what new_repo_setup emits."""
    ecosystems = g.ecosystems_for_markers({"pyproject.toml"})
    content = g.render_dependabot_yml(ecosystems, private=private)
    assert content.startswith("# Dependabot version-update configuration.")
    assert "version: 2" in content
    assert 'package-ecosystem: "pip"' in content
    assert 'package-ecosystem: "github-actions"' in content
    # No marker -> npm/docker absent.
    assert 'package-ecosystem: "npm"' not in content


# ── visibility lanes (#5106 R2) ──────────────────────────────────────


@pytest.mark.parametrize("private", [True, False])
def test_rendered_yml_passes_the_v2_schema(private):
    data = yaml.safe_load(g.render_dependabot_yml(ALL_ECOSYSTEMS, private=private))
    jsonschema.validate(data, DEPENDABOT_V2_SCHEMA)
    assert [u["package-ecosystem"] for u in data["updates"]] == [
        "pip", "npm", "docker", "github-actions",
    ]


def test_private_lane_is_grouped_monthly_with_limit_2():
    data = yaml.safe_load(g.render_dependabot_yml(ALL_ECOSYSTEMS, private=True))
    for update, (_eco, label) in zip(data["updates"], ALL_ECOSYSTEMS):
        assert update["schedule"]["interval"] == "monthly"
        assert "day" not in update["schedule"]
        assert update["open-pull-requests-limit"] == 2
        assert update["groups"] == {
            f"{label}-minor": {"patterns": ["*"], "update-types": ["minor", "patch"]},
            f"{label}-security": {"applies-to": "security-updates", "patterns": ["*"]},
        }


def test_private_lane_groups_security_updates_per_ecosystem():
    """#5106 pick for R1: the file, not the Settings-page switch, groups
    security updates. One `applies-to: security-updates` group per ecosystem,
    catching every dependency, in the form GitHub's docs give."""
    text = g.render_dependabot_yml(ALL_ECOSYSTEMS, private=True)
    assert text.count("applies-to: security-updates") == len(ALL_ECOSYSTEMS)
    data = yaml.safe_load(text)
    for update, (_eco, label) in zip(data["updates"], ALL_ECOSYSTEMS):
        security = [
            name for name, group in update["groups"].items()
            if group.get("applies-to") == "security-updates"
        ]
        assert security == [f"{label}-security"]
        # No update-types limit: a major security fix is grouped too.
        assert "update-types" not in update["groups"][f"{label}-security"]


def test_public_lane_is_ungrouped_weekly_with_limit_5():
    text = g.render_dependabot_yml(ALL_ECOSYSTEMS, private=False)
    assert "groups:" not in text
    assert "applies-to" not in text
    data = yaml.safe_load(text)
    for update in data["updates"]:
        assert "groups" not in update
        assert update["schedule"]["interval"] == "weekly"
        assert update["schedule"]["day"] == "monday"
        assert update["open-pull-requests-limit"] == 5


def test_lanes_differ_only_in_schedule_limit_and_groups():
    """Strip the keys the lanes own; what is left is identical."""
    private = yaml.safe_load(g.render_dependabot_yml(ALL_ECOSYSTEMS, private=True))
    public = yaml.safe_load(g.render_dependabot_yml(ALL_ECOSYSTEMS, private=False))
    for doc in (private, public):
        for update in doc["updates"]:
            for key in ("open-pull-requests-limit", "groups"):
                update.pop(key, None)
            update["schedule"].pop("interval")
            update["schedule"].pop("day", None)
    assert private == public


def test_render_requires_a_lane():
    """No default lane: a caller that names no visibility is refused."""
    with pytest.raises(TypeError):
        g.render_dependabot_yml(ALL_ECOSYSTEMS)  # type: ignore[call-arg]


def test_header_names_the_lane():
    assert "# private lane: grouped minor+patch, monthly" in g.render_dependabot_yml(
        ALL_ECOSYSTEMS, private=True)
    assert "# public lane: ungrouped, weekly" in g.render_dependabot_yml(
        ALL_ECOSYSTEMS, private=False)
    assert "one security-updates group per ecosystem" in g.render_dependabot_yml(
        ALL_ECOSYSTEMS, private=True)
    assert "no security-updates group" in g.render_dependabot_yml(
        ALL_ECOSYSTEMS, private=False)


# ── visibility read ──────────────────────────────────────────────────


@pytest.mark.parametrize("private", [True, False])
def test_get_repo_info_reads_branch_and_visibility(private):
    payload = {"default_branch": "trunk", "private": private}
    with mock.patch.object(g.requests, "get", return_value=_resp(200, payload)):
        info = g.get_repo_info(REPO, "pat")
    assert info == g.RepoInfo(default_branch="trunk", private=private)


def test_get_repo_info_without_visibility_fails_closed():
    with mock.patch.object(g.requests, "get",
                           return_value=_resp(200, {"default_branch": "main"})), \
         pytest.raises(TypeError, match="cannot pick a dependabot.yml lane"):
        g.get_repo_info(REPO, "pat")


def test_ecosystems_for_markers_order_and_github_actions():
    """Order follows _DEPENDABOT_ECOSYSTEMS; github-actions always last."""
    out = g.ecosystems_for_markers({"Dockerfile", "pyproject.toml"})
    assert out == [
        ("pip", "python"),
        ("docker", "docker"),
        ("github-actions", "github-actions"),
    ]
    # Empty marker set still yields github-actions.
    assert g.ecosystems_for_markers(set()) == [("github-actions", "github-actions")]


# ── HTTP helpers ─────────────────────────────────────────────────────


def test_file_exists_on_branch_404_is_false():
    with mock.patch.object(g.requests, "get", return_value=_resp(404)):
        assert g.file_exists_on_branch("r", "x", "main", "pat") is False


def test_file_exists_on_branch_200_is_true():
    with mock.patch.object(g.requests, "get", return_value=_resp(200, {"sha": "a"})):
        assert g.file_exists_on_branch("r", "x", "main", "pat") is True


def test_put_new_file_normalizes_crlf_and_sends_no_sha():
    with mock.patch.object(g.requests, "put", return_value=_resp(201)) as put:
        g.put_new_file_on_branch("r", "p", "a\r\nb\r\n", "msg", "br", "pat")
    body = put.call_args.kwargs["json"]
    assert "sha" not in body  # create, not update
    assert body["branch"] == "br"
    decoded = base64.b64decode(body["content"]).decode("utf-8")
    assert decoded == "a\nb\n"  # CRLF normalized to LF


def test_put_updated_file_sends_the_existing_sha_and_normalizes_crlf():
    """#5111 R2: replacing an existing file sends its blob sha."""
    with mock.patch.object(g.requests, "put", return_value=_resp(200)) as put:
        g.put_updated_file_on_branch("r", "p", "a\r\nb\r\n", "msg", "br", "oldsha", "pat")
    body = put.call_args.kwargs["json"]
    assert body["sha"] == "oldsha"
    assert body["branch"] == "br"
    assert base64.b64decode(body["content"]).decode("utf-8") == "a\nb\n"


def test_merge_pr_returns_sha():
    with mock.patch.object(g.requests, "put", return_value=_resp(200, {"sha": "deadbeef"})):
        assert g.merge_pr("r", 1, "pat") == "deadbeef"


def test_wait_for_mergeable_accepts_unstable():
    with mock.patch.object(g, "get_mergeable_state", side_effect=["unknown", "unstable"]):
        state = g.wait_for_mergeable("r", 1, "pat", timeout_s=100, sleep_fn=lambda *_: None)
    assert state == "unstable"


def test_wait_for_mergeable_returns_dirty_immediately():
    with mock.patch.object(g, "get_mergeable_state", return_value="dirty") as gms:
        state = g.wait_for_mergeable("r", 1, "pat", timeout_s=100, sleep_fn=lambda *_: None)
    assert state == "dirty"
    assert gms.call_count == 1


# ── ecosystem detection over the API ─────────────────────────────────


def test_detect_ecosystems_via_api_probes_markers():
    def fake_exists(repo, path, branch, pat):
        return path == "pyproject.toml"

    with mock.patch.object(g, "file_exists_on_branch", side_effect=fake_exists):
        out = g.detect_ecosystems_via_api("r", "main", "pat")
    assert out == [("pip", "python"), ("github-actions", "github-actions")]


# ── process_repo orchestration ───────────────────────────────────────


def _patch_repo_io(file_exists=False, existing_pr=None, ecosystems=None, private=True,
                   landed="as-rendered", existing_text=None):
    """Patch every per-repo IO function. Returns the ExitStack-managed mocks.

    `landed` is what the post-merge read-back returns: "as-rendered" echoes
    the content handed to put_new_file_on_branch or put_updated_file_on_branch;
    anything else is returned as given (None for an absent file).
    `existing_text` is the existing dependabot.yml (#5111), read with blob
    sha "oldsha"; giving it also makes file_exists_on_branch answer True.
    """
    ecosystems = ecosystems or [("pip", "python"), ("github-actions", "github-actions")]
    written = {}
    if existing_text is not None:
        file_exists = True

    def fake_put(repo, path, content, message, branch, pat):
        written["content"] = content

    def fake_put_updated(repo, path, content, message, branch, sha, pat):
        written["content"] = content

    def fake_read(repo, path, branch, pat):
        return written.get("content") if landed == "as-rendered" else landed

    patches = {
        "get_repo_info": mock.patch.object(
            g, "get_repo_info",
            return_value=g.RepoInfo(default_branch="main", private=private)),
        "read_file_on_branch": mock.patch.object(g, "read_file_on_branch", side_effect=fake_read),
        "file_exists_on_branch": mock.patch.object(g, "file_exists_on_branch", return_value=file_exists),
        "find_existing_backfill_pr": mock.patch.object(g, "find_existing_backfill_pr", return_value=existing_pr),
        "detect_ecosystems_via_api": mock.patch.object(g, "detect_ecosystems_via_api", return_value=ecosystems),
        "create_issue": mock.patch.object(g, "create_issue", return_value=42),
        "get_branch_head": mock.patch.object(g, "get_branch_head", return_value="basesha"),
        "create_branch": mock.patch.object(g, "create_branch"),
        "put_new_file_on_branch": mock.patch.object(
            g, "put_new_file_on_branch", side_effect=fake_put),
        "read_file_and_sha_on_branch": mock.patch.object(
            g, "read_file_and_sha_on_branch",
            return_value=None if existing_text is None else (existing_text, "oldsha")),
        "put_updated_file_on_branch": mock.patch.object(
            g, "put_updated_file_on_branch", side_effect=fake_put_updated),
        "create_pr": mock.patch.object(g, "create_pr", return_value=99),
        "wait_for_mergeable": mock.patch.object(g, "wait_for_mergeable", return_value="clean"),
        "merge_pr": mock.patch.object(g, "merge_pr", return_value="mergesha0"),
    }
    return patches


def test_process_repo_dry_run_makes_no_mutations():
    patches = _patch_repo_io()
    with patches["get_repo_info"], patches["file_exists_on_branch"], \
         patches["find_existing_backfill_pr"], patches["detect_ecosystems_via_api"], \
         patches["create_issue"] as create_issue, patches["create_pr"] as create_pr, \
         patches["put_new_file_on_branch"] as put_file, patches["merge_pr"] as merge:
        result = g.process_repo(REPO, "pat", apply=False)
    assert result.ok and not result.skipped
    assert result.status.startswith("WOULD create")
    create_issue.assert_not_called()
    create_pr.assert_not_called()
    put_file.assert_not_called()
    merge.assert_not_called()


def test_process_repo_skips_an_in_lane_file_when_it_exists():
    """#5111 R1 replaced the bare `already has` skip line with a lane report."""
    in_lane = g.render_dependabot_yml(
        [("pip", "python"), ("github-actions", "github-actions")], private=True)
    result, mocks = _run_apply(existing_text=in_lane)
    assert result.skipped and result.ok
    assert result.status.startswith(f"has {g.DEPENDABOT_PATH}: in lane")
    mocks["create_issue"].assert_not_called()


def test_process_repo_skips_when_open_pr_exists():
    patches = _patch_repo_io(file_exists=False, existing_pr=7)
    with patches["get_repo_info"], patches["file_exists_on_branch"], \
         patches["find_existing_backfill_pr"], patches["create_issue"] as create_issue:
        result = g.process_repo(REPO, "pat", apply=True)
    assert result.skipped and result.ok
    assert "#7" in result.status
    create_issue.assert_not_called()


def test_process_repo_apply_full_flow_and_pr_body_is_sentinel_safe():
    patches = _patch_repo_io()
    with patches["get_repo_info"], patches["file_exists_on_branch"], \
         patches["find_existing_backfill_pr"], patches["detect_ecosystems_via_api"], \
         patches["create_issue"], patches["get_branch_head"], \
         patches["create_branch"] as create_branch, \
         patches["put_new_file_on_branch"] as put_file, \
         patches["create_pr"] as create_pr, patches["wait_for_mergeable"], \
         patches["merge_pr"] as merge, patches["read_file_on_branch"] as read_back:
        result = g.process_repo(REPO, "pat", apply=True)

    assert result.ok and not result.skipped
    # Branch named off the issue number.
    create_branch.assert_called_once()
    assert create_branch.call_args.args[1] == "42-add-dependabot-yml"
    # File content is the rendered yml.
    put_content = put_file.call_args.args[2]
    assert "version: 2" in put_content
    # PR body closes exactly the new issue, and the sentinel regex finds
    # exactly ONE match (no parasitic extraction of the AZ#1569 cross-ref).
    pr_body = create_pr.call_args.args[4]
    matches = SENTINEL_RE.findall(pr_body)
    assert matches == [("Closes", "42")]
    assert "AssemblyZero#1569" in pr_body  # cross-ref present but not a trigger
    merge.assert_called_once()
    assert "#99" in result.status
    # Read back from the default branch after the merge (#5106 R3).
    read_back.assert_called_once_with(REPO, g.DEPENDABOT_PATH, "main", "pat")
    assert "read back and verified" in result.status


def _run_apply(apply=True, convert_existing=False, security_only=False, **io):
    """Run process_repo (apply=True by default) with every IO function patched."""
    patches = _patch_repo_io(**io)
    mocks = {}
    with ExitStack() as stack:
        for key, p in patches.items():
            mocks[key] = stack.enter_context(p)
        result = g.process_repo(
            REPO, "pat", apply, g.MERGEABLE_TIMEOUT_S, security_only, convert_existing,
        )
    return result, mocks


@pytest.mark.parametrize("private", [True, False])
def test_process_repo_apply_writes_the_lane_for_the_visibility(private):
    result, mocks = _run_apply(private=private)
    assert result.ok
    assert result.visibility == ("private" if private else "public")
    put_content = mocks["put_new_file_on_branch"].call_args.args[2]
    assert ("groups:" in put_content) is private
    assert ('interval: "monthly"' in put_content) is private
    assert ('interval: "weekly"' in put_content) is not private
    pr_body = mocks["create_pr"].call_args.args[4]
    assert ("private lane" if private else "public lane") in pr_body


@pytest.mark.parametrize(
    ("landed", "fragment"),
    [
        (None, "is absent"),
        ("version: 2\nupdates: []\n", "bytes that differ"),
    ],
)
def test_process_repo_read_back_mismatch_fails_the_repo(landed, fragment, capsys):
    """Merge reported success, but the file on main is not what was rendered."""
    result, mocks = _run_apply(landed=landed)
    assert result.ok is False
    assert result.status.startswith("READ-BACK MISMATCH: PR #99 merged")
    assert fragment in result.status
    assert f"ERROR: {REPO}: READ-BACK MISMATCH" in capsys.readouterr().err
    mocks["merge_pr"].assert_called_once()


@pytest.mark.parametrize("private", [True, False])
def test_process_repo_dry_run_names_visibility_and_lane(private):
    patches = _patch_repo_io(private=private)
    with patches["get_repo_info"], patches["file_exists_on_branch"], \
         patches["find_existing_backfill_pr"], patches["detect_ecosystems_via_api"]:
        result = g.process_repo(REPO, "pat", apply=False)
    assert result.visibility == ("private" if private else "public")
    lane = "private lane: grouped" if private else "public lane: ungrouped"
    assert result.status.startswith("WOULD create") and lane in result.status


def test_process_repo_dry_run_makes_zero_write_calls_at_the_http_layer():
    """Only GETs reach requests in a dry run (#5106 R3)."""
    def fake_get(url, **_kwargs):
        if url.endswith(f"/repos/{g.GITHUB_USER}/{REPO}"):
            return _resp(200, {"default_branch": "main", "private": True})
        if url.endswith("/pulls"):
            return _resp(200, [])
        if url.endswith("/contents/pyproject.toml"):
            return _resp(200, {"sha": "a"})
        return _resp(404)

    with mock.patch.object(g.requests, "get", side_effect=fake_get) as get, \
         mock.patch.object(g.requests, "post") as post, \
         mock.patch.object(g.requests, "put") as put, \
         mock.patch.object(g.requests, "patch") as patch_, \
         mock.patch.object(g.requests, "delete") as delete:
        result = g.process_repo(REPO, "pat", apply=False)
    assert result.ok and result.status.startswith("WOULD create")
    assert get.called
    for write in (post, put, patch_, delete):
        write.assert_not_called()


def test_security_only_leaves_a_private_repo_without_a_file():
    result, mocks = _run_apply_security_only(private=True)
    assert result.ok and result.skipped
    assert "--security-only" in result.status
    mocks["create_issue"].assert_not_called()
    mocks["put_new_file_on_branch"].assert_not_called()


def test_security_only_does_not_change_the_public_lane():
    result, mocks = _run_apply_security_only(private=False)
    assert result.ok and not result.skipped
    put_content = mocks["put_new_file_on_branch"].call_args.args[2]
    assert "groups:" not in put_content


@pytest.mark.parametrize("apply", [False, True])
def test_security_only_says_grouping_is_a_manual_settings_step(apply):
    """#5106 pick for R1: with no file there is no security-updates group, and
    no REST endpoint sets the switch, so the line says it stays manual."""
    result, mocks = _run_apply_security_only(private=True, apply=apply)
    assert result.ok and result.skipped
    assert (
        'grouping of security updates stays a manual Settings-page step '
        '("Grouped security updates"); this tool does not set it'
    ) in result.status
    mocks["create_issue"].assert_not_called()


def _run_apply_security_only(private, apply=True):
    patches = _patch_repo_io(private=private)
    mocks = {}
    with ExitStack() as stack:
        for key, p in patches.items():
            mocks[key] = stack.enter_context(p)
        result = g.process_repo(REPO, "pat", apply, g.MERGEABLE_TIMEOUT_S, True)
    return result, mocks


# ── existing files: lane report and conversion (#5111) ──────────────


PIP_GA = [("pip", "python"), ("github-actions", "github-actions")]
WRITE_MOCKS = ("create_issue", "create_branch", "put_new_file_on_branch",
               "put_updated_file_on_branch", "create_pr", "merge_pr")
# The pre-lane rendering for PIP_GA, written out byte for byte from the
# renderer's source at a95c8413 (#1572), when the generator line still named
# new_repo_setup.py: grouped minor+patch, weekly, limit 5. It matches neither
# current lane byte for byte (#5120).
PRE_LANE_FILE = (
    "# Dependabot version-update configuration.\n"
    "# https://docs.github.com/code-security/dependabot/dependabot-version-updates\n"
    "# Generated by AssemblyZero new_repo_setup.py (#1334). Repo-level\n"
    "# Dependabot alerts + security updates are enabled separately by\n"
    "# enable_dependabot.py; this file is what makes version-update PRs fire.\n"
    "version: 2\n"
    "updates:\n"
    '  - package-ecosystem: "pip"\n'
    '    directory: "/"\n'
    "    schedule:\n"
    '      interval: "weekly"\n'
    '      day: "monday"\n'
    '      time: "09:00"\n'
    '      timezone: "America/Chicago"\n'
    "    open-pull-requests-limit: 5\n"
    "    labels:\n"
    '      - "dependencies"\n'
    '      - "python"\n'
    "    commit-message:\n"
    '      prefix: "chore(deps)"\n'
    "    groups:\n"
    "      python-minor:\n"
    "        patterns:\n"
    '          - "*"\n'
    "        update-types:\n"
    '          - "minor"\n'
    '          - "patch"\n'
    "\n"
    '  - package-ecosystem: "github-actions"\n'
    '    directory: "/"\n'
    "    schedule:\n"
    '      interval: "weekly"\n'
    '      day: "monday"\n'
    '      time: "09:00"\n'
    '      timezone: "America/Chicago"\n'
    "    open-pull-requests-limit: 5\n"
    "    labels:\n"
    '      - "dependencies"\n'
    '      - "github-actions"\n'
    "    commit-message:\n"
    '      prefix: "chore(deps)"\n'
    "    groups:\n"
    "      github-actions-minor:\n"
    "        patterns:\n"
    '          - "*"\n'
    "        update-types:\n"
    '          - "minor"\n'
    '          - "patch"\n'
)
# The same rendering from bea362b3 (#1611) until the lanes (e0a4dc5e, #5106):
# only the generator line changed, when the script was renamed new_repo.py.
PRE_LANE_FILE_1611 = PRE_LANE_FILE.replace(
    "# Generated by AssemblyZero new_repo_setup.py (#1334).",
    "# Generated by AssemblyZero new_repo.py (#1334).",
)
# Hand-written: no generator header, and an extra `updates` entry (R3).
CUSTOM_FILE = (
    "version: 2\n"
    "updates:\n"
    '  - package-ecosystem: "pip"\n'
    '    directory: "/"\n'
    "    schedule:\n"
    '      interval: "weekly"\n'
    '  - package-ecosystem: "pip"\n'
    '    directory: "/docs"\n'
    "    schedule:\n"
    '      interval: "monthly"\n'
    '  - package-ecosystem: "github-actions"\n'
    '    directory: "/"\n'
    "    schedule:\n"
    '      interval: "weekly"\n'
)


def _assert_no_writes(mocks):
    for name in WRITE_MOCKS:
        mocks[name].assert_not_called()


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize(("apply", "convert"), [(False, False), (True, True)])
def test_in_lane_file_is_reported_in_lane_and_left_alone(private, apply, convert):
    """R1: a file equal to the rendered lane reports `in lane`; never written."""
    in_lane = g.render_dependabot_yml(PIP_GA, private=private)
    result, mocks = _run_apply(apply=apply, convert_existing=convert,
                               private=private, existing_text=in_lane)
    assert result.ok and result.skipped
    assert result.lane_status == g.LANE_IN
    assert "in lane" in result.status
    assert g.dependabot_lane(private) in result.status
    _assert_no_writes(mocks)


@pytest.mark.parametrize("private", [True, False])
def test_other_lane_file_reports_differs_from_the_repos_lane(private):
    """R1: a public-lane file on a private repo differs from the private lane."""
    other = g.render_dependabot_yml(PIP_GA, private=not private)
    result, mocks = _run_apply(apply=False, private=private, existing_text=other)
    visibility = "private" if private else "public"
    assert result.ok and result.skipped
    assert result.lane_status == g.LANE_DIFFERS
    assert f"differs from the {visibility} lane" in result.status
    assert "--convert-existing" in result.status
    _assert_no_writes(mocks)


def test_without_the_flag_apply_never_changes_a_differing_file():
    """R2: --apply alone leaves an out-of-lane file as it is."""
    other = g.render_dependabot_yml(PIP_GA, private=False)
    result, mocks = _run_apply(apply=True, convert_existing=False,
                               private=True, existing_text=other)
    assert result.ok and result.skipped
    assert "differs from the private lane" in result.status
    _assert_no_writes(mocks)


def test_flag_without_apply_is_a_dry_run():
    """R4: --convert-existing without --apply reports WOULD convert, writes nothing."""
    other = g.render_dependabot_yml(PIP_GA, private=False)
    result, mocks = _run_apply(apply=False, convert_existing=True,
                               private=True, existing_text=other)
    assert result.ok and not result.skipped
    assert "differs from the private lane" in result.status
    assert "WOULD convert" in result.status
    _assert_no_writes(mocks)


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize(
    "existing", ["other-lane", "pre-lane-a95c8413", "pre-lane-bea362b3"])
def test_apply_with_the_flag_converts_a_generated_file(existing, private):
    """R2: the rendered lane file goes on a branch with the existing sha, a PR
    opens, merges, and the merged file is read back. #5120: the other lane's
    rendering and each recovered pre-lane rendering, unedited, still convert."""
    text = {
        "other-lane": g.render_dependabot_yml(PIP_GA, private=not private),
        "pre-lane-a95c8413": PRE_LANE_FILE,
        "pre-lane-bea362b3": PRE_LANE_FILE_1611,
    }[existing]
    result, mocks = _run_apply(apply=True, convert_existing=True,
                               private=private, existing_text=text)
    assert result.ok and not result.skipped, result.status
    assert result.lane_status == g.LANE_DIFFERS
    mocks["put_new_file_on_branch"].assert_not_called()
    put = mocks["put_updated_file_on_branch"]
    put.assert_called_once()
    args = put.call_args.args
    assert args[2] == g.render_dependabot_yml(PIP_GA, private=private)
    assert args[4] == "42-convert-dependabot-yml"
    assert args[5] == "oldsha"
    assert mocks["create_branch"].call_args.args[1] == "42-convert-dependabot-yml"
    pr_title = mocks["create_pr"].call_args.args[3]
    assert pr_title.startswith(g.CONVERT_PR_TITLE_PREFIX)
    pr_body = mocks["create_pr"].call_args.args[4]
    assert SENTINEL_RE.findall(pr_body) == [("Closes", "42")]
    mocks["merge_pr"].assert_called_once()
    mocks["read_file_on_branch"].assert_called_once_with(
        REPO, g.DEPENDABOT_PATH, "main", "pat")
    assert result.status.startswith("converted + merged")
    assert "read back and verified" in result.status


@pytest.mark.parametrize(("apply", "convert"), [(False, False), (True, False), (True, True)])
def test_hand_edited_file_is_custom_and_never_rewritten(apply, convert):
    """R3 as narrowed by the #5111 pick: no header, no exact rendering ->
    custom, never written, flag or no flag."""
    result, mocks = _run_apply(apply=apply, convert_existing=convert,
                               private=True, existing_text=CUSTOM_FILE)
    assert result.ok and result.skipped
    assert result.lane_status == g.LANE_CUSTOM
    assert "custom" in result.status
    _assert_no_writes(mocks)


# ── #5120: the generator header alone proves nothing ─────────────────


def _one_line_changed(text):
    """The same file with one line changed by hand, its header kept (#5120)."""
    old = '      timezone: "America/Chicago"\n'
    assert old in text
    return text.replace(old, '      timezone: "UTC"\n', 1)


def _known_rendering(base, private):
    return {
        "in-lane": g.render_dependabot_yml(PIP_GA, private=private),
        "other-lane": g.render_dependabot_yml(PIP_GA, private=not private),
        "pre-lane-a95c8413": PRE_LANE_FILE,
        "pre-lane-bea362b3": PRE_LANE_FILE_1611,
    }[base]


KNOWN_BASES = ("in-lane", "other-lane", "pre-lane-a95c8413", "pre-lane-bea362b3")


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize("base", KNOWN_BASES)
@pytest.mark.parametrize(("apply", "convert"),
                         [(True, True), (True, False), (False, True), (False, False)])
def test_header_file_with_one_changed_line_makes_zero_write_calls(
        base, private, apply, convert):
    """#5120 R1: a file with the generator header and one line changed, run
    under --apply with --convert-existing (and every other mode), makes zero
    write calls and is reported as edited after generation."""
    edited = _one_line_changed(_known_rendering(base, private))
    assert g.has_generator_header(edited)
    result, mocks = _run_apply(apply=apply, convert_existing=convert,
                               private=private, existing_text=edited)
    _assert_no_writes(mocks)
    assert result.ok and result.skipped, result.status
    assert result.lane_status == "edited after generation"
    assert "edited after generation" in result.status
    assert "never rewritten" in result.status
    assert "WOULD convert" not in result.status


def test_edited_file_under_apply_and_the_flag_makes_zero_writes_at_the_http_layer():
    """#5120 R1 at the HTTP layer: only GET calls, no POST, PUT, PATCH or DELETE."""
    edited = _one_line_changed(g.render_dependabot_yml(PIP_GA, private=False))
    encoded = base64.b64encode(edited.encode("utf-8")).decode("ascii")

    def fake_get(url, **_kwargs):
        if url.endswith(f"/repos/{g.GITHUB_USER}/{REPO}"):
            return _resp(200, {"default_branch": "main", "private": True})
        if url.endswith("/pulls"):
            return _resp(200, [])
        if url.endswith(f"/contents/{g.DEPENDABOT_PATH}"):
            return _resp(200, {"content": encoded, "sha": "oldsha"})
        if url.endswith("/contents/pyproject.toml"):
            return _resp(200, {"sha": "a"})
        return _resp(404)

    with mock.patch.object(g.requests, "get", side_effect=fake_get) as get, \
         mock.patch.object(g.requests, "post") as post, \
         mock.patch.object(g.requests, "put") as put, \
         mock.patch.object(g.requests, "patch") as patch_, \
         mock.patch.object(g.requests, "delete") as delete:
        result = g.process_repo(REPO, "pat", True, g.MERGEABLE_TIMEOUT_S, False, True)
    for write in (post, put, patch_, delete):
        write.assert_not_called()
    assert get.called
    assert result.ok and result.skipped
    assert "edited after generation" in result.status


def test_recovered_pre_lane_renderings_are_frozen_byte_for_byte():
    """#5120: each recovered renderer still produces its commit's exact bytes."""
    assert [commit for commit, _render in g.PRE_LANE_RENDERERS] == [
        "a95c8413", "bea362b3"]
    assert g.render_pre_lane_new_repo_setup(PIP_GA) == PRE_LANE_FILE
    assert g.render_pre_lane_new_repo(PIP_GA) == PRE_LANE_FILE_1611


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize("commit", ["a95c8413", "bea362b3"])
@pytest.mark.parametrize(
    "markers",
    [set(), {"pyproject.toml"}, {"package.json"}, {"Dockerfile"},
     {"pyproject.toml", "package.json", "Dockerfile"}])
def test_each_unedited_pre_lane_rendering_classifies_as_differs(commit, markers, private):
    """#5120: a recovered rendering, unedited, is provably generated -> differs."""
    render = dict(g.PRE_LANE_RENDERERS)[commit]
    ecosystems = g.ecosystems_for_markers(markers)
    text = render(ecosystems)
    assert g.classify_existing_file(text, ecosystems, private) == g.LANE_DIFFERS
    edited = _one_line_changed(text)
    assert g.classify_existing_file(edited, ecosystems, private) == "edited after generation"


@pytest.mark.parametrize("private", [True, False])
def test_known_rendering_without_its_header_is_custom(private):
    """#5120: a file without the generator header is still custom."""
    for base in KNOWN_BASES:
        text = _known_rendering(base, private)
        headerless = "\n".join(
            line for line in text.split("\n")
            if line not in g.GENERATOR_HEADER_LINES)
        assert not g.has_generator_header(headerless)
        assert g.classify_existing_file(headerless, PIP_GA, private) == g.LANE_CUSTOM


@pytest.mark.parametrize("argv_extra", [[], ["--convert-existing"]])
def test_main_dry_run_counts_edited_files_on_their_own_line(argv_extra, capsys):
    """#5120 R2: a dry run over a stubbed set that includes one file edited
    after generation counts it on its own line in the summary."""
    texts = {
        "alpha": g.render_dependabot_yml(PIP_GA, private=True),   # in lane
        "bravo": _one_line_changed(PRE_LANE_FILE),                # edited
        "charlie": CUSTOM_FILE,                                   # custom
        "delta": g.render_dependabot_yml(PIP_GA, private=False),  # differs
        "echo": None,                                             # no file
    }

    def fake_exists(repo, path, branch, pat):
        return path == g.DEPENDABOT_PATH and texts[repo] is not None

    def fake_read(repo, path, branch, pat):
        return None if texts[repo] is None else (texts[repo], "oldsha")

    with ExitStack() as stack:
        enter = stack.enter_context
        enter(mock.patch.object(g, "classic_pat_session", _fake_pat))
        enter(mock.patch.object(g, "list_fleet_repos", return_value=list(texts)))
        enter(mock.patch.object(g, "get_repo_info",
                                return_value=g.RepoInfo(default_branch="main", private=True)))
        enter(mock.patch.object(g, "file_exists_on_branch", side_effect=fake_exists))
        enter(mock.patch.object(g, "read_file_and_sha_on_branch", side_effect=fake_read))
        enter(mock.patch.object(g, "detect_ecosystems_via_api", return_value=PIP_GA))
        enter(mock.patch.object(g, "find_existing_backfill_pr", return_value=None))
        writes = {name: enter(mock.patch.object(g, name)) for name in WRITE_MOCKS}
        rc = g.main(["--fleet", *argv_extra])
    assert rc == 0
    _assert_no_writes(writes)
    lines = capsys.readouterr().out.splitlines()
    assert (f"Existing {g.DEPENDABOT_PATH}: 1 in lane, 1 differ from their lane, "
            f"1 custom.") in lines
    edited_lines = [line for line in lines if "edited after generation" in line
                    and line.startswith("Existing ")]
    assert edited_lines == [
        (f"Existing {g.DEPENDABOT_PATH}: 1 edited after generation (generator "
         f"header, but no known rendering; never rewritten).")]


def test_conversion_read_back_mismatch_fails_the_repo(capsys):
    """R2: a merged conversion that does not read back byte-equal fails the repo."""
    other = g.render_dependabot_yml(PIP_GA, private=False)
    result, mocks = _run_apply(apply=True, convert_existing=True, private=True,
                               existing_text=other, landed=other)
    assert result.ok is False
    assert result.status.startswith("READ-BACK MISMATCH: PR #99 merged")
    assert f"ERROR: {REPO}: READ-BACK MISMATCH" in capsys.readouterr().err
    mocks["merge_pr"].assert_called_once()


def test_open_conversion_pr_skips_the_repo():
    other = g.render_dependabot_yml(PIP_GA, private=False)
    result, mocks = _run_apply(apply=True, convert_existing=True, private=True,
                               existing_text=other, existing_pr=7)
    assert result.ok and result.skipped
    assert "#7" in result.status
    _assert_no_writes(mocks)


def test_security_only_leaves_an_existing_private_file_as_is():
    other = g.render_dependabot_yml(PIP_GA, private=False)
    result, mocks = _run_apply(apply=True, convert_existing=True, security_only=True,
                               private=True, existing_text=other)
    assert result.ok and result.skipped
    assert "--security-only" in result.status
    _assert_no_writes(mocks)


def test_unreadable_existing_file_fails_the_repo(capsys):
    patches = _patch_repo_io(file_exists=True)
    mocks = {}
    with ExitStack() as stack:
        for key, p in patches.items():
            mocks[key] = stack.enter_context(p)
        result = g.process_repo(REPO, "pat", True, g.MERGEABLE_TIMEOUT_S, False, True)
    assert result.ok is False
    assert "could not be read back" in result.status
    assert f"ERROR: {REPO}:" in capsys.readouterr().err
    _assert_no_writes(mocks)


@pytest.mark.parametrize("convert", [False, True])
def test_dry_run_on_an_out_of_lane_file_makes_only_get_calls(convert):
    """R4: the HTTP-layer dry run over an existing out-of-lane file calls only GET."""
    existing = g.render_dependabot_yml(PIP_GA, private=False)
    encoded = base64.b64encode(existing.encode("utf-8")).decode("ascii")

    def fake_get(url, **_kwargs):
        if url.endswith(f"/repos/{g.GITHUB_USER}/{REPO}"):
            return _resp(200, {"default_branch": "main", "private": True})
        if url.endswith("/pulls"):
            return _resp(200, [])
        if url.endswith(f"/contents/{g.DEPENDABOT_PATH}"):
            return _resp(200, {"content": encoded, "sha": "oldsha"})
        if url.endswith("/contents/pyproject.toml"):
            return _resp(200, {"sha": "a"})
        return _resp(404)

    with mock.patch.object(g.requests, "get", side_effect=fake_get) as get, \
         mock.patch.object(g.requests, "post") as post, \
         mock.patch.object(g.requests, "put") as put, \
         mock.patch.object(g.requests, "patch") as patch_, \
         mock.patch.object(g.requests, "delete") as delete:
        result = g.process_repo(REPO, "pat", False, g.MERGEABLE_TIMEOUT_S, False, convert)
    assert result.ok
    assert "differs from the private lane" in result.status
    assert ("WOULD convert" in result.status) is convert
    assert get.called
    for write in (post, put, patch_, delete):
        write.assert_not_called()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("header", True),
        ("other-header", True),
        ("none", False),
    ],
)
def test_has_generator_header(text, expected):
    sample = {
        "header": g.render_dependabot_yml(PIP_GA, private=True),
        "other-header": PRE_LANE_FILE,
        "none": CUSTOM_FILE,
    }[text]
    assert g.has_generator_header(sample) is expected


# ── CLI ──────────────────────────────────────────────────────────────


@contextmanager
def _fake_pat():
    yield "faketoken"


def test_main_dry_run_single_repo_exits_zero():
    with mock.patch.object(g, "classic_pat_session", _fake_pat), \
         mock.patch.object(g, "process_repo",
                           return_value=g.BackfillResult("foo", "WOULD create ...", ok=True)) as pr:
        rc = g.main(["--repo", "martymcenroe/foo"])
    assert rc == 0
    # Owner stripped before processing.
    assert pr.call_args.args[0] == "foo"


@pytest.mark.parametrize(("argv_extra", "expected"), [([], False), (["--security-only"], True)])
def test_main_security_only_flag_is_off_by_default(argv_extra, expected):
    with mock.patch.object(g, "classic_pat_session", _fake_pat), \
         mock.patch.object(g, "process_repo",
                           return_value=g.BackfillResult("foo", "WOULD create ...", ok=True)) as pr:
        rc = g.main(["--repo", "martymcenroe/foo", *argv_extra])
    assert rc == 0
    assert pr.call_args.args[4] is expected
    # Dry-run is still the default: apply is False without --apply.
    assert pr.call_args.args[2] is False


@pytest.mark.parametrize(("argv_extra", "expected"),
                         [([], False), (["--convert-existing"], True)])
def test_main_convert_existing_flag_is_off_by_default(argv_extra, expected):
    """#5111 R2: the conversion flag is off unless named; dry run stays default."""
    with mock.patch.object(g, "classic_pat_session", _fake_pat), \
         mock.patch.object(g, "process_repo",
                           return_value=g.BackfillResult("foo", "x", ok=True)) as pr:
        rc = g.main(["--repo", "martymcenroe/foo", *argv_extra])
    assert rc == 0
    assert pr.call_args.args[5] is expected
    assert pr.call_args.args[2] is False


def test_main_summary_counts_each_existing_files_lane(capsys):
    """#5111 R1 acceptance: the run names how many existing files are in lane."""
    results = iter([
        g.BackfillResult("a", "in", ok=True, skipped=True, lane_status=g.LANE_IN),
        g.BackfillResult("b", "differs", ok=True, skipped=True,
                         lane_status=g.LANE_DIFFERS),
        g.BackfillResult("c", "custom", ok=True, skipped=True,
                         lane_status=g.LANE_CUSTOM),
        g.BackfillResult("d", "WOULD create", ok=True),
    ])
    with mock.patch.object(g, "classic_pat_session", _fake_pat), \
         mock.patch.object(g, "list_fleet_repos", return_value=["a", "b", "c", "d"]), \
         mock.patch.object(g, "process_repo", side_effect=lambda *_a: next(results)):
        rc = g.main(["--fleet"])
    assert rc == 0
    out = capsys.readouterr().out
    assert (f"Existing {g.DEPENDABOT_PATH}: 1 in lane, 1 differ from their lane, "
            f"1 custom.") in out


def test_main_rejects_repo_without_slash():
    rc = g.main(["--repo", "noslash"])
    assert rc == 1


def test_main_returns_2_on_per_repo_error():
    with mock.patch.object(g, "classic_pat_session", _fake_pat), \
         mock.patch.object(g, "process_repo",
                           return_value=g.BackfillResult("foo", "ERROR: boom", ok=False)):
        rc = g.main(["--repo", "martymcenroe/foo"])
    assert rc == 2
