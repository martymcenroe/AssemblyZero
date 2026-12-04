"""Every branch-protection writer sends standard 0016's `strict` value (#3222).

Standard 0016 section 3 gives `required_status_checks.strict` as `false`, and
the governance audit (tools/test_governance_system.py, test A07) fails a repo
that carries anything else. Two tools wrote `true`. The fix is one shared
constant, `tools/_branch_protection.REQUIRED_STATUS_CHECKS_STRICT`, used by
every tool that builds a protection payload.

The payload tests run each tool's real PUT path against a local HTTP server
standing in for the GitHub API, with a stub `gh` on PATH answering the
default-branch lookup as a real child process. Each test reads the body the
tool actually sent and compares its `strict` value with the value parsed from
the standard's own table, so a writer and the standard cannot drift apart.
"""

from __future__ import annotations

import ast
import importlib
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS = REPO_ROOT / "tools"
STANDARD_0016 = REPO_ROOT / "docs" / "standards" / "0016-pr-sentinel-system-architecture.md"

# The tools that PUT a branch-protection body they build themselves.
WRITERS = (
    "fix_branch_protections.py",
    "new_repo.py",
    "remediate_fleet_branch_protection.py",
)

# The audit's own CANONICAL table keeps its literal for now: this batch may not
# edit that file. Its value is held to the shared constant by
# test_governance_audit_canonical_equals_shared_constant below.
LITERAL_ALLOWED = {"test_governance_system.py"}

if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def _tool(name: str):
    """Import a tool module by name, after tools/ is on sys.path."""
    return importlib.import_module(name)


def _standard_strict_value() -> bool:
    """Read `required_status_checks.strict` from standard 0016's settings table."""
    words = {"true": True, "false": False}
    for line in STANDARD_0016.read_text(encoding="utf-8").splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) < 4:
            continue
        if cells[1] == "`required_status_checks.strict`":
            value = cells[2].strip("`").lower()
            assert value in words, f"standard 0016 gives an unreadable strict value: {cells[2]!r}"
            return words[value]
    raise AssertionError(
        f"standard 0016 has no `required_status_checks.strict` row: {STANDARD_0016}"
    )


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


@pytest.fixture
def gh_on_path(tmp_path, monkeypatch):
    """A stub `gh` that answers every call with the branch name `main`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "gh"
    stub.write_text(f"#!{sys.executable}\nprint('main')\n", encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return stub


def _only_put_strict(server: _RecordingGitHub, repo: str) -> object:
    assert len(server.puts) == 1, f"expected one PUT, got {server.puts}"
    path, body = server.puts[0]
    assert path == f"/repos/martymcenroe/{repo}/branches/main/protection"
    return body["required_status_checks"]["strict"]


# ---- Requirement 1: the standard's value, held once ----

def test_standard_0016_gives_strict_false():
    assert _standard_strict_value() is False


def test_shared_constant_equals_standard_0016():
    shared = _tool("_branch_protection")
    assert shared.REQUIRED_STATUS_CHECKS_STRICT is _standard_strict_value()


def test_governance_audit_canonical_equals_shared_constant():
    shared = _tool("_branch_protection")
    audit = _tool("test_governance_system")
    assert audit.CANONICAL["strict"] is shared.REQUIRED_STATUS_CHECKS_STRICT


# ---- Requirement 2: each writer sends the standard's value ----

def test_remediate_fleet_put_sends_standard_strict(github, monkeypatch):
    remediate = _tool("remediate_fleet_branch_protection")
    monkeypatch.setattr(remediate, "GH_API", github.url)

    assert remediate.apply_protection("repo-3222", "main", "not-a-token") is True

    assert _only_put_strict(github, "repo-3222") is _standard_strict_value()


def test_fix_branch_protections_put_sends_standard_strict(github, gh_on_path, monkeypatch):
    fix = _tool("fix_branch_protections")
    monkeypatch.setattr(fix, "GH_API", github.url)

    result = fix.set_branch_protection("repo-3222", "not-a-token")

    assert result.success is True, result.detail
    assert _only_put_strict(github, "repo-3222") is _standard_strict_value()


def test_new_repo_put_sends_standard_strict(github, gh_on_path, monkeypatch):
    new_repo = _tool("new_repo")
    monkeypatch.setattr(new_repo, "_GH_API", github.url)

    assert new_repo.configure_branch_protection("martymcenroe", "repo-3222", "not-a-token") is True

    assert _only_put_strict(github, "repo-3222") is _standard_strict_value()


# ---- Requirement 3: no writer holds its own opinion ----

def _strict_entries(path: Path) -> list[ast.expr]:
    """Every value stored under the dict key "strict" in one source file."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[ast.expr] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=True):
            if isinstance(key, ast.Constant) and key.value == "strict":
                found.append(value)
    return found


def test_each_writer_takes_strict_from_shared_constant():
    for name in WRITERS:
        values = _strict_entries(TOOLS / name)
        assert values, f"tools/{name} no longer builds a strict entry; update WRITERS"
        for value in values:
            assert isinstance(value, ast.Name) and value.id == "REQUIRED_STATUS_CHECKS_STRICT", (
                f"tools/{name} line {value.lineno} sets strict to "
                f"{ast.unparse(value)} instead of REQUIRED_STATUS_CHECKS_STRICT"
            )


def test_no_tool_writes_a_literal_strict_value():
    offenders: list[str] = []
    for path in sorted(TOOLS.rglob("*.py")):
        rel = path.relative_to(TOOLS)
        if "done" in rel.parts or rel.name in LITERAL_ALLOWED:
            continue
        for value in _strict_entries(path):
            if isinstance(value, ast.Constant) and isinstance(value.value, bool):
                offenders.append(f"tools/{rel.as_posix()}:{value.lineno} strict={value.value}")
    assert offenders == [], (
        "a tool holds its own strict value; use "
        "_branch_protection.REQUIRED_STATUS_CHECKS_STRICT: " + ", ".join(offenders)
    )
