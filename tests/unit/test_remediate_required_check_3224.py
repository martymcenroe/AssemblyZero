"""The branch-protection remediator requires the issue-reference check by name (#3224).

`tools/remediate_fleet_branch_protection.py` used to reduce a repo's required
status checks to one boolean, so a repo requiring some other check (`build`)
reported as already compliant and was never PUT under `--apply`. The summary
now carries the required contexts by name, and `diff_lines` gives a delta when
no required context contains `REQUIRED_CHECK_CONTEXT_FRAGMENT`, the text the
governance audit's A06 also reads from `tools/_branch_protection.py`.

The `main` tests run the remediator's real GET and PUT paths against a local
HTTP server on 127.0.0.1 standing in for the GitHub API. Only `GH_API`,
`TARGET_REPOS` and `classic_pat_session` are patched; never live GitHub.
"""

from __future__ import annotations

import ast
import contextlib
import importlib
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS = REPO_ROOT / "tools"
OWNER = "martymcenroe"
CANONICAL_CONTEXT = "pr-sentinel / issue-reference"

if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def _tool(name: str):
    """Import a tool module by name, after tools/ is on sys.path."""
    return importlib.import_module(name)


remediate = _tool("remediate_fleet_branch_protection")


class _RecordingGitHub(ThreadingHTTPServer):
    """Answers GETs from `routes`, PUTs with 200, and records both."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.routes: dict[str, tuple[int, dict]] = {}
        self.gets: list[str] = []
        self.puts: list[tuple[str, dict]] = []

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"


class _Handler(BaseHTTPRequestHandler):
    server: _RecordingGitHub

    def _answer(self, status: int, body: dict) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        self.server.gets.append(self.path)
        status, body = self.server.routes.get(self.path, (404, {"message": "Not Found"}))
        self._answer(status, body)

    def do_PUT(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        self.server.puts.append((self.path, body))
        self._answer(200, {})

    def log_message(self, format: str, *args: object) -> None:
        return


@pytest.fixture
def github(monkeypatch):
    server = _RecordingGitHub()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextlib.contextmanager
def _fake_pat_session():
    yield "not-a-token"


def _protection_at_target(contexts: list[str], checks: list[dict]) -> dict:
    """A GitHub protection blob at target in every field but the checks given."""
    return {
        "required_pull_request_reviews": {"required_approving_review_count": 1},
        "required_status_checks": {"strict": False, "contexts": contexts, "checks": checks},
        "enforce_admins": {"enabled": True},
        "allow_force_pushes": {"enabled": False},
        "allow_deletions": {"enabled": False},
    }


def _summary_at_target(**extra) -> dict:
    summary = {
        "protected": True,
        "required_reviews": 1,
        "has_status_checks": True,
        "enforce_admins": True,
        "allow_force_pushes": False,
        "allow_deletions": False,
    }
    summary.update(extra)
    return summary


# ---- (e) the summary carries the required contexts by name ----

def test_summary_carries_required_contexts_by_name():
    wrong = remediate.summarize_protection(
        {"required_status_checks": {"contexts": ["build"], "checks": [{"context": "build", "app_id": 1}]}}
    )
    assert wrong["required_contexts"] == ["build"]
    assert wrong["has_status_checks"] is True

    fleet = remediate.summarize_protection(
        {"required_status_checks": {"contexts": [], "checks": [{"context": CANONICAL_CONTEXT, "app_id": 1}]}}
    )
    assert fleet["required_contexts"] == [CANONICAL_CONTEXT]

    assert remediate.summarize_protection(None)["required_contexts"] == []


# ---- (f) diff_lines asserts the issue-reference check is required ----

_MISSING = object()


@pytest.mark.parametrize(
    ("contexts", "expected_prefix"),
    [
        (["build"], "required_status_checks: ['build'] -> [pr-sentinel / issue-reference]"),
        ([CANONICAL_CONTEXT], None),
        (["issue-reference"], None),
        (_MISSING, "required_status_checks: None ->"),
    ],
    ids=["wrong-check", "fleet-form", "bare-form", "key-missing"],
)
def test_diff_lines_requires_the_issue_reference_context(contexts, expected_prefix):
    if contexts is _MISSING:
        summary = _summary_at_target()
    else:
        summary = _summary_at_target(required_contexts=contexts)

    deltas = remediate.diff_lines(summary)

    if expected_prefix is None:
        assert deltas == []
    else:
        assert len(deltas) == 1, deltas
        assert deltas[0].startswith(expected_prefix), deltas[0]
        assert "'issue-reference'" in deltas[0]


# ---- (g) main plans and PUTs a repo that requires the wrong check ----

@pytest.fixture
def fleet(github, monkeypatch):
    monkeypatch.setattr(remediate, "GH_API", github.url)
    monkeypatch.setattr(remediate, "TARGET_REPOS", ("repo-a", "repo-b", "repo-c"))
    monkeypatch.setattr(remediate, "classic_pat_session", _fake_pat_session)
    for repo in ("repo-a", "repo-b", "repo-c"):
        github.routes[f"/repos/{OWNER}/{repo}"] = (200, {"default_branch": "main"})
    github.routes[f"/repos/{OWNER}/repo-a/branches/main/protection"] = (
        200,
        _protection_at_target(["build"], [{"context": "build", "app_id": 1}]),
    )
    github.routes[f"/repos/{OWNER}/repo-b/branches/main/protection"] = (
        200,
        _protection_at_target([CANONICAL_CONTEXT], [{"context": CANONICAL_CONTEXT, "app_id": 1}]),
    )
    github.routes[f"/repos/{OWNER}/repo-c/branches/main/protection"] = (
        403,
        {"message": "API rate limit exceeded"},
    )
    return github


def test_apply_puts_the_repo_requiring_the_wrong_check(fleet, capsys, operator_alerts):
    rc = remediate.main(["--apply", "--confirm-yes"])
    out, err = capsys.readouterr()

    assert rc == 2, out + err
    assert [path for path, _body in fleet.puts] == [f"/repos/{OWNER}/repo-a/branches/main/protection"]
    repo_a_block = out.split("--- repo-a ---", 1)[1].split("--- repo-b ---", 1)[0]
    assert "required_status_checks: ['build'] ->" in repo_a_block
    assert "no-op (already strict): repo-b" in out
    assert "FAILURES: repo-c" in out
    assert "HTTP 403" in err
    assert any(a.get("repo") == "repo-c" for a in operator_alerts), operator_alerts


def test_dry_run_records_no_put(fleet, capsys):
    rc = remediate.main([])
    out, err = capsys.readouterr()

    assert rc == 2, out + err
    assert fleet.puts == []


# ---- (h) the remediator and the audit read one shared fragment ----

def _parse(name: str) -> ast.Module:
    return ast.parse((TOOLS / name).read_text(encoding="utf-8"))


def test_audit_and_remediator_read_the_shared_fragment():
    canonical_value = None
    for node in ast.walk(_parse("test_governance_system.py")):
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "CANONICAL" for t in node.targets)
            and isinstance(node.value, ast.Dict)
        ):
            for key, value in zip(node.value.keys, node.value.values):
                if isinstance(key, ast.Constant) and key.value == "context_must_contain":
                    canonical_value = value
    assert isinstance(canonical_value, ast.Name), ast.dump(canonical_value) if canonical_value else None
    assert canonical_value.id == "REQUIRED_CHECK_CONTEXT_FRAGMENT"

    imported = [
        alias.name
        for node in ast.walk(_parse("remediate_fleet_branch_protection.py"))
        if isinstance(node, ast.ImportFrom) and node.module == "_branch_protection"
        for alias in node.names
    ]
    assert "REQUIRED_CHECK_CONTEXT_FRAGMENT" in imported

    assert _tool("test_governance_system").CANONICAL["context_must_contain"] == "issue-reference"
