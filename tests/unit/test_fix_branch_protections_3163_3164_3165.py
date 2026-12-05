"""The branch-protection fix tool writes and verifies one branch, one payload.

#3164: `main` resolves each repo's default branch once and hands it to both the
write and the read-back, which no longer look it up themselves.
#3163: the payload is a module constant that asks for one approving review,
the value standard 0016 section 3 gives.
#3165: the read-back compares every field of that constant with what GitHub
returns, so a field added to the payload is verified without a code change.

The tool is never run against GitHub. Every test drives its functions against
fakes installed by one autouse fixture: a fake `gh` executable on a PATH that
holds only the fake's folder (a real child process the tool starts through
`subprocess.run`), a local HTTP server in place of `GH_API`, a fake
`classic_pat_session` that yields a dummy token, and a recorder in place of
`write_report`. Repo names are invented.
"""

from __future__ import annotations

import contextlib
import copy
import importlib
import json
import os
import sys
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS = REPO_ROOT / "tools"
STANDARD_0016 = REPO_ROOT / "docs" / "standards" / "0016-pr-sentinel-system-architecture.md"

if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

fix = importlib.import_module("fix_branch_protections")

OWNER = fix.GITHUB_USER
LOOKUP_TAIL = ["--jq", ".default_branch"]

# The fake `gh`. It appends its argv as one JSON line to calls.jsonl beside it,
# answers a default-branch lookup with the next line of branches.txt (the last
# line again once they run out), answers a protection read by printing
# protection.json, and fails anything else.
FAKE_GH_BODY = r'''
import json
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
args = sys.argv[1:]
calls = here / "calls.jsonl"
earlier = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
with calls.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")

if args[:1] == ["api"] and args[-2:] == ["--jq", ".default_branch"]:
    branches = here / "branches.txt"
    names = branches.read_text(encoding="utf-8").split() if branches.exists() else []
    if not names:
        sys.stderr.write("gh: HTTP 404 Not Found (fake gh: no branches.txt)\n")
        sys.exit(1)
    asked = sum(1 for line in earlier if json.loads(line)[-2:] == ["--jq", ".default_branch"])
    print(names[min(asked, len(names) - 1)])
    sys.exit(0)

if args[:1] == ["api"] and len(args) == 2 and args[1].endswith("/protection"):
    protection = here / "protection.json"
    if not protection.exists():
        sys.stderr.write("gh: HTTP 404 Branch not protected (fake gh: no protection.json)\n")
        sys.exit(1)
    sys.stdout.write(protection.read_text(encoding="utf-8"))
    sys.exit(0)

sys.stderr.write("fake gh: unexpected call " + json.dumps(args) + "\n")
sys.exit(1)
'''

# A read-back written by hand in the shape of GitHub's documented
# `GET /repos/{owner}/{repo}/branches/{branch}/protection` response for a
# personal repository (no `restrictions` key). It is not built from the tool's
# payload, so the tests do not check the code against itself.
_URL = "https://api.github.com/repos/martymcenroe/repo-a/branches/main/protection"
READ_BACK: dict = {
    "url": _URL,
    "required_status_checks": {
        "url": f"{_URL}/required_status_checks",
        "strict": False,
        "contexts": ["pr-sentinel / issue-reference"],
        "contexts_url": f"{_URL}/required_status_checks/contexts",
        "checks": [{"context": "pr-sentinel / issue-reference", "app_id": None}],
    },
    "required_pull_request_reviews": {
        "url": f"{_URL}/required_pull_request_reviews",
        "dismiss_stale_reviews": False,
        "require_code_owner_reviews": False,
        "require_last_push_approval": False,
        "required_approving_review_count": 1,
    },
    "enforce_admins": {"url": f"{_URL}/enforce_admins", "enabled": True},
    "required_linear_history": {"enabled": False},
    "allow_force_pushes": {"enabled": False},
    "allow_deletions": {"enabled": False},
    "block_creations": {"enabled": False},
    "required_conversation_resolution": {"enabled": False},
    "lock_branch": {"enabled": False},
    "allow_fork_syncing": {"enabled": False},
}


class _RecordingGitHub(ThreadingHTTPServer):
    """Answers every PUT with 200 and records its path and JSON body."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.puts: list[tuple[str, dict]] = []

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"


class _Handler(BaseHTTPRequestHandler):
    server: _RecordingGitHub

    def do_PUT(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.server.puts.append((self.path, body))
        payload = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format: str, *args: object) -> None:
        return


@dataclass
class Harness:
    bin_dir: Path
    server: _RecordingGitHub
    reports: list[tuple[list, bool]]

    def set_branches(self, *names: str) -> None:
        (self.bin_dir / "branches.txt").write_text("\n".join(names) + "\n", encoding="utf-8")

    def set_read_back(self, data: object) -> None:
        (self.bin_dir / "protection.json").write_text(json.dumps(data), encoding="utf-8")

    def calls(self) -> list[list[str]]:
        log = self.bin_dir / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def lookups(self) -> list[list[str]]:
        return [call for call in self.calls() if call[-2:] == LOOKUP_TAIL]

    def protection_reads(self) -> list[list[str]]:
        return [
            call for call in self.calls()
            if len(call) == 2 and call[0] == "api" and call[1].endswith("/protection")
        ]


def _saved_audit_dir(
    tmp_path: Path, no_protection: list[str], wiki_content: list[str]
) -> Path:
    """A folder holding one saved audit-mode report whose A01 and A10 FAIL
    lines name these repos, in the format github_protection_audit writes (#3166)."""
    folder = tmp_path / "audits"
    folder.mkdir()
    lines = [
        "# GitHub Protection Audit Report",
        "",
        "**Date:** 2026-01-01T00:00:00+00:00",
        "**Token type:** classic",
        "**Mode(s):** probe, audit",
        "",
        "### FAIL Items (Require Attention)",
        "",
    ]
    lines += [
        f"- **A01** [{OWNER}/{name}] Branch protection exists: No protection on main branch"
        for name in no_protection
    ]
    lines += [
        f"- **A10** [{OWNER}/{name}] Wiki disabled or no content: Wiki enabled with content"
        for name in wiki_content
    ]
    report = folder / "audit-20260101-000000-classic.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


@pytest.fixture(autouse=True)
def harness(tmp_path, monkeypatch):
    """Install every fake at once, so no test can reach GitHub or the PAT."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n{FAKE_GH_BODY}", encoding="utf-8")
    gh.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("HOME", str(home))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")

    server = _RecordingGitHub()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(fix, "GH_API", server.url)

    @contextlib.contextmanager
    def fake_pat_session():
        yield "not-a-token"

    monkeypatch.setattr(fix, "classic_pat_session", fake_pat_session)

    reports: list[tuple[list, bool]] = []

    def record_report(results, dry_run):
        reports.append((list(results), dry_run))
        return tmp_path / "report.md"

    monkeypatch.setattr(fix, "write_report", record_report)
    monkeypatch.setattr(fix, "AUDIT_DIR", _saved_audit_dir(tmp_path, ["repo-a"], []))
    try:
        yield Harness(bin_dir=bin_dir, server=server, reports=reports)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_harness_path_holds_only_the_fake_gh(harness):
    assert os.environ["PATH"] == str(harness.bin_dir)
    assert sorted(p.name for p in harness.bin_dir.iterdir()) == ["gh"]


# ---------------------------------------------------------------------------
# #3164: the default branch is resolved once per repo, for write and read-back
# ---------------------------------------------------------------------------


def test_3164_main_resolves_the_branch_once_and_writes_and_reads_that_branch(harness):
    harness.set_branches("master", "main")
    harness.set_read_back(READ_BACK)

    rc = fix.main(["--apply"])

    assert harness.lookups() == [["api", f"/repos/{OWNER}/repo-a", *LOOKUP_TAIL]]
    assert [path for path, _ in harness.server.puts] == [
        f"/repos/{OWNER}/repo-a/branches/master/protection"
    ]
    assert harness.protection_reads() == [
        ["api", f"/repos/{OWNER}/repo-a/branches/master/protection"]
    ]
    assert rc == 0


def test_3164_set_branch_protection_uses_the_branch_it_is_given(harness):
    result = fix.set_branch_protection("repo-a", "master", "not-a-token")

    assert result.success is True, result.detail
    assert harness.calls() == []
    assert [path for path, _ in harness.server.puts] == [
        f"/repos/{OWNER}/repo-a/branches/master/protection"
    ]


def test_3164_verify_reads_the_branch_it_is_given(harness):
    harness.set_branches("main")
    harness.set_read_back(READ_BACK)

    fix.verify_branch_protection("repo-a", "master")

    assert harness.calls() == [["api", f"/repos/{OWNER}/repo-a/branches/master/protection"]]


def test_3164_failed_lookup_aborts_the_run_and_writes_nothing(harness, capsys):
    # No branches.txt: the fake gh exits 1 on the lookup.
    rc = fix.main(["--apply"])

    assert rc == 1
    assert harness.server.puts == []
    assert "ERROR:" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# #3163: the payload asks for standard 0016's one approving review
# ---------------------------------------------------------------------------

REVIEW_COUNT_ROW = "`required_pull_request_reviews.required_approving_review_count`"


def _standard_review_count() -> int:
    """Read the approving-review count from standard 0016's settings table."""
    for line in STANDARD_0016.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) < 4:
            continue
        if cells[1] == REVIEW_COUNT_ROW:
            value = cells[2].strip("`")
            assert value.isdigit(), f"standard 0016 gives an unreadable review count: {cells[2]!r}"
            return int(value)
    raise AssertionError(f"standard 0016 has no {REVIEW_COUNT_ROW} row: {STANDARD_0016}")


def test_3163_standard_0016_requires_one_approving_review():
    assert _standard_review_count() == 1


def test_3163_put_asks_for_the_standard_review_count(harness):
    result = fix.set_branch_protection("repo-a", "main", "not-a-token")

    assert result.success is True, result.detail
    assert len(harness.server.puts) == 1, harness.server.puts
    _, body = harness.server.puts[0]
    sent = body["required_pull_request_reviews"]["required_approving_review_count"]
    assert sent == _standard_review_count()


def test_3163_dry_run_preview_shows_one_approving_review(harness, capsys):
    harness.set_branches("main")

    rc = fix.main([])

    assert rc == 0
    assert '"required_approving_review_count": 1' in capsys.readouterr().out
    assert harness.server.puts == []


def test_3163_docstring_names_the_approving_review():
    assert "one approving review" in (fix.__doc__ or "")


# ---------------------------------------------------------------------------
# #3165: the read-back compares every field of the payload it sent
# ---------------------------------------------------------------------------


def _set(path: tuple[str, ...], value: object):
    """An edit that sets one field of the read-back, nested by ``path``."""

    def edit(data: dict) -> None:
        for key in path[:-1]:
            data = data[key]
        data[path[-1]] = value

    return edit


def _drop(key: str):
    """An edit that removes one top-level field of the read-back."""

    def edit(data: dict) -> None:
        del data[key]

    return edit


def _as_written(data: dict) -> None:
    return None


RESTRICTIONS = {"url": f"{_URL}/restrictions", "users": [], "teams": [], "apps": []}
REVIEW_COUNT_PATH = "required_pull_request_reviews.required_approving_review_count"

READ_BACK_CASES = [
    pytest.param(_as_written, True, None, id="a-as-written"),
    pytest.param(
        _set(("required_status_checks", "contexts"), []),
        False, "required_status_checks.contexts", id="b-contexts-empty",
    ),
    pytest.param(
        _set(("required_status_checks", "strict"), True),
        False, "required_status_checks.strict", id="c-strict-true",
    ),
    pytest.param(
        _set(("required_pull_request_reviews", "required_approving_review_count"), 0),
        False, REVIEW_COUNT_PATH, id="d-review-count-zero",
    ),
    pytest.param(
        _drop("required_pull_request_reviews"),
        False, "required_pull_request_reviews", id="e-reviews-removed",
    ),
    pytest.param(
        _set(("restrictions",), RESTRICTIONS),
        False, "restrictions", id="f-restrictions-present",
    ),
    pytest.param(
        _set(("enforce_admins", "enabled"), False),
        False, "enforce_admins", id="g-enforce-admins-off",
    ),
    pytest.param(
        _set(("required_pull_request_reviews", "required_approving_review_count"), True),
        False, REVIEW_COUNT_PATH, id="true-does-not-pass-for-1",
    ),
]


@pytest.mark.parametrize(("edit", "expect_success", "named"), READ_BACK_CASES)
def test_3165_verify_compares_each_sent_field(harness, edit, expect_success, named):
    read_back = copy.deepcopy(READ_BACK)
    edit(read_back)
    harness.set_read_back(read_back)

    result = fix.verify_branch_protection("repo-a", "main")

    assert result.success is expect_success, result.detail
    if named is not None:
        assert named in result.detail


def test_3165_a_matching_read_back_names_the_compared_fields(harness):
    harness.set_read_back(READ_BACK)

    result = fix.verify_branch_protection("repo-a", "main")

    assert result.success is True, result.detail
    assert result.detail.startswith("matches the sent payload")
    for path in (
        "required_status_checks.contexts",
        "required_status_checks.strict",
        REVIEW_COUNT_PATH,
        "enforce_admins.enabled",
        "allow_force_pushes.enabled",
        "allow_deletions.enabled",
        "restrictions",
    ):
        assert path in result.detail


def test_3165_a_field_added_to_the_payload_is_verified(harness, monkeypatch):
    monkeypatch.setitem(fix.PROTECTION_PAYLOAD, "required_linear_history", True)
    harness.set_read_back(READ_BACK)

    result = fix.verify_branch_protection("repo-a", "main")

    assert result.success is False
    assert "required_linear_history" in result.detail


def test_3165_a_payload_field_with_no_read_back_rule_fails(harness, monkeypatch):
    monkeypatch.setitem(fix.PROTECTION_PAYLOAD, "lock_branch", "yes")
    harness.set_read_back(READ_BACK)

    result = fix.verify_branch_protection("repo-a", "main")

    assert result.success is False
    assert "lock_branch: no read-back rule" in result.detail


def test_3165_a_read_back_that_is_not_an_object_fails_without_raising(harness):
    harness.set_read_back([READ_BACK])

    result = fix.verify_branch_protection("repo-a", "main")

    assert result.success is False


def test_3165_a_mismatch_is_reported_on_stderr_and_to_the_operator(harness, operator_alerts, capsys):
    read_back = copy.deepcopy(READ_BACK)
    read_back["required_status_checks"]["contexts"] = []
    harness.set_read_back(read_back)

    result = fix.verify_branch_protection("repo-a", "main")

    assert result.success is False
    assert "ERROR:" in capsys.readouterr().err
    assert len(operator_alerts) == 1
