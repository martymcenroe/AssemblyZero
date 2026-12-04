"""#3119: the auto-merge readiness audit's closing line gives all three counts.

`tools/audit_fleet_auto_merge_readiness.py` closed a clean run with "All
audited repos ready for auto-merge." and no count, and its failure alert named
the NOT_READY and UNKNOWN counts but not the READY one. The closing line now
says how many repos were ready, how many were not, and how many could not be
determined, on both paths, and a run with any UNKNOWN repo still exits 2.

Each test runs main() with `gh repo list` answered by a stand-in `gh` on PATH
(a real child process) and the GitHub REST calls answered by a real HTTP
server on 127.0.0.1, which the module's GH_API is pointed at. The classic PAT
session, which decrypts a real token with gpg, is replaced by a placeholder
token; nothing reaches GitHub.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import tools.audit_fleet_auto_merge_readiness as readiness

STRICT = {
    "required_pull_request_reviews": {"required_approving_review_count": 1},
    "required_status_checks": {"contexts": ["pr-sentinel / issue-reference"]},
    "enforce_admins": {"enabled": True},
    "allow_force_pushes": {"enabled": False},
}

# Protection answer per repository: (HTTP status, JSON body).
PROTECTION = {
    "ready-a": (200, STRICT),
    "ready-b": (200, STRICT),
    "not-ready": (404, {"message": "Branch not protected"}),
    "unknown-a": (503, {"message": "Service Unavailable"}),
    "unknown-b": (502, {"message": "Bad Gateway"}),
}

STAND_IN_GH = '''
import json
import os
import sys

args = sys.argv[1:]
if args[:2] == ["repo", "list"]:
    names = os.environ["READINESS_STANDIN_REPOS"].split(",")
    repos = [
        {"name": n, "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}
        for n in names
    ]
    sys.stdout.write(json.dumps(repos))
    sys.exit(0)
sys.stderr.write("stand-in gh refuses: " + " ".join(args) + "\\n")
sys.exit(1)
'''


class _GitHub(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        parts = self.path.split("?")[0].strip("/").split("/")
        # repos/<owner>/<repo>/...
        repo = parts[2]
        if parts[3:5] == ["branches", "main"] and parts[-1] == "protection":
            status, body = PROTECTION[repo]
        elif parts[3] == "contents":
            status, body = 404, {"message": "Not Found"}
        elif parts[3] in ("actions", "dependabot") and parts[4] == "secrets":
            status, body = 200, {"total_count": 0, "secrets": []}
        else:
            status, body = 418, {"message": f"unexpected path {self.path}"}
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args) -> None:
        return None


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    """Stand-in gh on PATH and a local GitHub API; returns a runner taking repo names."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _GitHub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(readiness, "GH_API", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(readiness, "classic_pat_session", lambda: contextlib.nullcontext("stand-in-token"))

    gh_bin = tmp_path / "gh-bin"
    gh_bin.mkdir()
    gh = gh_bin / "gh"
    gh.write_text(f"#!{sys.executable}\n" + STAND_IN_GH, encoding="utf-8")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", str(gh_bin) + os.pathsep + os.environ.get("PATH", ""))

    def run(*names: str) -> int:
        monkeypatch.setenv("READINESS_STANDIN_REPOS", ",".join(names))
        return readiness.main(["--output", str(tmp_path / "readiness.tsv")])

    yield run
    server.shutdown()
    server.server_close()


def _last_line(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    assert lines, "no output"
    return lines[-1]


def test_mixed_run_closing_line_gives_ready_not_ready_and_unknown(fleet, capsys, operator_alerts):
    rc = fleet("ready-a", "not-ready", "unknown-a")

    out, err = capsys.readouterr()
    assert rc == 2
    assert _last_line(err) == (
        "NOT READY FOR AUTO-MERGE: READY=1, NOT_READY=1, UNKNOWN=1 "
        "(UNKNOWN: could not be determined)."
    )
    assert "ready for auto-merge." not in out
    assert operator_alerts[-1]["cause"] == "READY=1, NOT_READY=1, UNKNOWN=1"


def test_unknown_alone_exits_2_and_the_closing_line_counts_it(fleet, capsys, operator_alerts):
    rc = fleet("ready-a", "ready-b", "unknown-a", "unknown-b")

    out, err = capsys.readouterr()
    assert rc == 2
    assert _last_line(err) == (
        "NOT READY FOR AUTO-MERGE: READY=2, NOT_READY=0, UNKNOWN=2 "
        "(UNKNOWN: could not be determined)."
    )
    assert "All audited repos ready" not in out
    assert operator_alerts[-1]["cause"] == "READY=2, NOT_READY=0, UNKNOWN=2"


def test_clean_run_closing_line_gives_the_counts(fleet, capsys, operator_alerts):
    rc = fleet("ready-a", "ready-b")

    out, _err = capsys.readouterr()
    assert rc == 0
    assert _last_line(out) == (
        "All audited repos ready for auto-merge: READY=2, NOT_READY=0, UNKNOWN=0."
    )
    assert operator_alerts == []


def test_tsv_records_each_verdict(fleet, tmp_path, capsys, operator_alerts):
    fleet("ready-a", "not-ready", "unknown-a")

    rows = (tmp_path / "readiness.tsv").read_text(encoding="utf-8").splitlines()[1:]
    verdicts = {row.split("\t")[0]: row.split("\t")[1] for row in rows}
    assert verdicts == {"ready-a": "READY", "not-ready": "NOT_READY", "unknown-a": "UNKNOWN"}
