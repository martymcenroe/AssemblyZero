"""The branch-protection fix tool takes its targets from a saved audit report (#3166).

Its Phase 1 repos are the A01 FAIL lines, and its Phase 2 repos the A10 FAIL
lines, of an audit-mode report written by `tools/github_protection_audit.py`:
`--from-audit <path>`, or by default the newest `audit-*.md` in `AUDIT_DIR`
whose `**Mode(s):**` line lists `audit`. The run prints that report's name,
date and age before it acts, dry runs included. The two literal lists copied
from one March audit are gone.

The tool is never run against GitHub. Every test drives its functions against
fakes installed by one autouse fixture: a fake `gh` executable on a PATH that
holds only the fake's folder (a real child process the tool starts through
`subprocess.run`), a local HTTP server in place of `GH_API` that records PUTs
and PATCHes, a fake `classic_pat_session` that yields a dummy token, and
`AUDIT_DIR` pointed at a fresh folder under `tmp_path`, which `write_report`
writes into for real. Repo names are invented; no test reads the real
`docs/audits/github-protection/` folder.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS = REPO_ROOT / "tools"

if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

fix = importlib.import_module("fix_branch_protections")

OWNER = fix.GITHUB_USER
LOOKUP_TAIL = ["--jq", ".default_branch"]

# The fake `gh`, copied from test_fix_branch_protections_3163_3164_3165.py. It
# appends its argv as one JSON line to calls.jsonl beside it, answers a
# default-branch lookup with the next line of branches.txt (the last line again
# once they run out), answers a protection read by printing protection.json,
# and fails anything else.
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
# personal repository, copied from test_fix_branch_protections_3163_3164_3165.py.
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
    """Answers every PUT and PATCH with 200 and records its path and JSON body."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.puts: list[tuple[str, dict]] = []
        self.patches: list[tuple[str, dict]] = []

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"


class _Handler(BaseHTTPRequestHandler):
    server: _RecordingGitHub

    def _record(self, into: list[tuple[str, dict]]) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        into.append((self.path, body))
        payload = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_PUT(self) -> None:
        self._record(self.server.puts)

    def do_PATCH(self) -> None:
        self._record(self.server.patches)

    def log_message(self, format: str, *args: object) -> None:
        return


@dataclass
class Harness:
    bin_dir: Path
    server: _RecordingGitHub
    audit_dir: Path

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


@pytest.fixture(autouse=True)
def harness(tmp_path, monkeypatch):
    """Install every fake at once, so no test can reach GitHub, the PAT or docs/."""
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

    audit_dir = tmp_path / "audits"
    audit_dir.mkdir()
    monkeypatch.setattr(fix, "AUDIT_DIR", audit_dir, raising=False)
    try:
        yield Harness(bin_dir=bin_dir, server=server, audit_dir=audit_dir)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ---------------------------------------------------------------------------
# Saved reports, in the format `format_report` writes
# ---------------------------------------------------------------------------

A01_TAIL = "Branch protection exists: No protection on main branch"
A10_TAIL = (
    "Wiki disabled or no content: Wiki enabled with content — no branch protection, "
    "no review gate, no push notifications available"
)


def _report_text(
    *,
    date: datetime | str | None,
    modes: str,
    a01: list[str] | tuple[str, ...] = (),
    a10: list[str] | tuple[str, ...] = (),
    owner: str = OWNER,
) -> str:
    """A report laid out as github_protection_audit.format_report lays one out."""
    lines = ["# GitHub Protection Audit Report", ""]
    if date is not None:
        stamp = date.isoformat() if isinstance(date, datetime) else date
        lines.append(f"**Date:** {stamp}")
    lines += [
        "**Token type:** classic",
        f"**Mode(s):** {modes}",
        f"**Repos scanned:** {len(a01) + len(a10)}",
        "",
        "---",
        "",
        "## Audit Results",
        "",
    ]
    for name in a01:
        # The per-repo table rows, which the parser must not read.
        lines += [
            f"### {owner}/{name}",
            "| A01 | Branch protection exists | Protection rules configured | x | **FAIL** |",
            "| A02 | Force push blocked | n/a | No branch protection | **FAIL** |",
            "",
        ]
    lines += ["### FAIL Items (Require Attention)", ""]
    for name in a01:
        lines.append(f"- **A01** [{owner}/{name}] {A01_TAIL}")
        lines.append(f"- **A02** [{owner}/{name}] Force push blocked: No branch protection")
    for name in a10:
        lines.append(f"- **A10** [{owner}/{name}] {A10_TAIL}")
    lines += ["", "---", ""]
    return "\n".join(lines)


def _write(folder: Path, name: str, text: str) -> Path:
    path = folder / name
    path.write_text(text, encoding="utf-8")
    return path


def _standard_report(folder: Path, date: datetime) -> Path:
    return _write(
        folder,
        "audit-20260101-000000-classic.md",
        _report_text(date=date, modes="probe, audit", a01=["repo-a", "repo-b"], a10=["repo-c"]),
    )


def _audit_folder(folder: Path) -> None:
    """The folder of test (a): one audit-mode report among probe, hooks and fix files."""
    _standard_report(folder, datetime(2026, 1, 1, tzinfo=UTC))
    _write(
        folder,
        "audit-20260201-000000-classic.md",
        _report_text(date=datetime(2026, 2, 1, tzinfo=UTC), modes="probe"),
    )
    _write(
        folder,
        "audit-20260115-000000-n-a.md",
        _report_text(date=datetime(2026, 1, 15, tzinfo=UTC), modes="hooks"),
    )
    _write(
        folder,
        "fix-20260301-000000.md",
        "# Branch Protection Fix Report\n\n**Date:** 2026-03-01T00:00:00+00:00\n**Mode:** APPLIED\n",
    )


def _findings_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("Findings from ")]


# ---------------------------------------------------------------------------
# (a), (b): the default report is the newest audit-mode report by file name
# ---------------------------------------------------------------------------


def test_3166_a_latest_report_is_the_newest_audit_mode_report(harness):
    _audit_folder(harness.audit_dir)

    found = fix.find_latest_audit_report(harness.audit_dir)

    assert found == harness.audit_dir / "audit-20260101-000000-classic.md"


def test_3166_a_name_order_decides_not_mtime(harness):
    _audit_folder(harness.audit_dir)
    older = harness.audit_dir / "audit-20251201-000000-classic.md"
    older.write_text(
        _report_text(date=datetime(2025, 12, 1, tzinfo=UTC), modes="audit", a01=["repo-z"]),
        encoding="utf-8",
    )
    # Touched last, so newest by mtime; still older by the timestamp in its name.
    os.utime(older, (2_000_000_000, 2_000_000_000))

    found = fix.find_latest_audit_report(harness.audit_dir)

    assert found.name == "audit-20260101-000000-classic.md"


@pytest.mark.parametrize("contents", ["probe-and-hooks-only", "empty"])
def test_3166_b_no_audit_mode_report_raises_naming_the_folder(harness, contents):
    if contents == "probe-and-hooks-only":
        _audit_folder(harness.audit_dir)
        (harness.audit_dir / "audit-20260101-000000-classic.md").unlink()

    with pytest.raises(RuntimeError) as caught:
        fix.find_latest_audit_report(harness.audit_dir)

    message = str(caught.value)
    assert str(harness.audit_dir) in message
    assert "tools/github_protection_audit.py --audit" in message


def test_3166_b_main_with_no_audit_report_fails_before_any_call(harness, operator_alerts, capsys):
    harness.set_branches("main")

    rc = fix.main([])

    assert rc == 1
    assert "ERROR:" in capsys.readouterr().err
    assert len(operator_alerts) == 1
    assert str(harness.audit_dir) in operator_alerts[0]["cause"]
    assert harness.calls() == []


# ---------------------------------------------------------------------------
# (c): the parser reads the report the audit tool really writes
# ---------------------------------------------------------------------------

# Run in a child process with telemetry switched off and HOME under tmp_path:
# importing the audit module registers a telemetry flush at interpreter exit,
# which must not reach the operator's buffer or DynamoDB.
WRITE_AUDIT_REPORT = r'''
import sys
from pathlib import Path

tools, out, owner = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, str(tools))
import github_protection_audit as gpa

settings = dict(gpa.AUDIT_CHECKS)
records = []
repos = [f"{owner}/{name}" for name in ("repo-a", "repo-b", "repo-c", "repo-d")]
for repo in repos:
    name = repo.split("/", 1)[1]
    if name in ("repo-a", "repo-b"):
        # As run_audit writes a 404: A01 FAIL, then the skipped checks as FAIL.
        records.append(gpa.AuditCheck(
            "A01", repo, settings["A01"], "Protection rules configured",
            "No protection on main branch", "FAIL"))
        for check_id in ["A02", "A03", "A04", "A05", "A06", "A07", "A09"]:
            records.append(gpa.AuditCheck(
                check_id, repo, settings[check_id], "n/a", "No branch protection", "FAIL"))
    else:
        records.append(gpa.AuditCheck(
            "A01", repo, settings["A01"], "Protection rules configured",
            "Protection rules present", "PASS"))
    if name == "repo-c":
        records.append(gpa.AuditCheck(
            "A10", repo, settings["A10"], "Wiki disabled or no unprotected content",
            "Wiki enabled with content", "FAIL"))
    else:
        records.append(gpa.AuditCheck(
            "A10", repo, settings["A10"], "Wiki disabled or no unprotected content",
            "Wiki disabled", "PASS"))

out.write_text(
    gpa.format_report(None, records, None, repos, "classic", ["probe", "audit"]),
    encoding="utf-8",
)
'''


def test_3166_c_reads_the_report_format_report_writes(harness, tmp_path):
    script = tmp_path / "write_audit_report.py"
    script.write_text(WRITE_AUDIT_REPORT, encoding="utf-8")
    report = harness.audit_dir / "audit-20261204-000000-classic.md"
    env = dict(os.environ, ASSEMBLYZERO_TELEMETRY="0")
    done = subprocess.run(
        [sys.executable, str(script), str(TOOLS), str(report), OWNER],
        capture_output=True, text=True, timeout=60, check=False, env=env,
    )
    assert done.returncode == 0, done.stderr

    targets = fix.read_audit_targets(report)

    assert targets.report == report
    assert targets.no_protection == ["repo-a", "repo-b"]
    assert targets.wiki_content == ["repo-c"]
    assert targets.date.astimezone(UTC).date() == datetime.now(UTC).date()


def test_3166_c_duplicates_drop_and_a_report_with_no_fails_is_empty(harness):
    doubled = _write(
        harness.audit_dir,
        "audit-20260101-000000-classic.md",
        _report_text(
            date=datetime(2026, 1, 1, tzinfo=UTC), modes="audit",
            a01=["repo-b", "repo-a", "repo-b"], a10=["repo-c", "repo-c"],
        ),
    )
    clean = _write(
        harness.audit_dir,
        "audit-20260102-000000-classic.md",
        _report_text(date=datetime(2026, 1, 2, tzinfo=UTC), modes="probe, audit"),
    )

    first = fix.read_audit_targets(doubled)
    second = fix.read_audit_targets(clean)

    assert (first.no_protection, first.wiki_content) == (["repo-b", "repo-a"], ["repo-c"])
    assert (second.no_protection, second.wiki_content) == ([], [])


# ---------------------------------------------------------------------------
# (d): a report the tool cannot trust stops the run before any call
# ---------------------------------------------------------------------------

REFUSALS = {
    "probe-only": (
        lambda: _report_text(date=datetime(2026, 1, 1, tzinfo=UTC), modes="probe", a01=["repo-a"]),
        "does not list audit",
    ),
    "no-date": (
        lambda: _report_text(date=None, modes="probe, audit", a01=["repo-a"]),
        "no **Date:** line",
    ),
    "unparseable-date": (
        lambda: _report_text(date="last Tuesday", modes="probe, audit", a01=["repo-a"]),
        "does not parse",
    ),
    "date-without-offset": (
        lambda: _report_text(date="2026-01-01T00:00:00", modes="probe, audit", a01=["repo-a"]),
        "no UTC offset",
    ),
    "other-owner": (
        lambda: _report_text(
            date=datetime(2026, 1, 1, tzinfo=UTC), modes="probe, audit",
            a01=["repo-a"], owner="someone-else",
        ),
        "not under",
    ),
    "no-closing-bracket": (
        lambda: _report_text(
            date=datetime(2026, 1, 1, tzinfo=UTC), modes="probe, audit", a01=["repo-a"],
        ).replace(f"[{OWNER}/repo-a]", f"[{OWNER}/repo-a"),
        "has no closing ]",
    ),
    "no-repo-name": (
        lambda: _report_text(date=datetime(2026, 1, 1, tzinfo=UTC), modes="probe, audit", a01=[""]),
        "names no repo",
    ),
}


@pytest.mark.parametrize("mode", [[], ["--apply"]], ids=["dry-run", "apply"])
@pytest.mark.parametrize("case", sorted(REFUSALS))
def test_3166_d_a_report_it_cannot_trust_is_refused(harness, operator_alerts, capsys, case, mode):
    build, reason = REFUSALS[case]
    report = _write(harness.audit_dir, "audit-20260101-000000-classic.md", build())
    harness.set_branches("main")
    harness.set_read_back(READ_BACK)

    rc = fix.main([*mode, "--from-audit", str(report)])

    assert rc == 1
    assert "ERROR:" in capsys.readouterr().err
    assert len(operator_alerts) == 1
    assert reason in operator_alerts[0]["cause"]
    assert str(report) in operator_alerts[0]["cause"]
    assert harness.calls() == []
    assert harness.server.puts == []
    assert harness.server.patches == []


def test_3166_d_a_report_it_cannot_read_is_refused(harness, operator_alerts, capsys):
    missing = harness.audit_dir / "audit-20260101-000000-classic.md"

    rc = fix.main(["--from-audit", str(missing)])

    assert rc == 1
    assert "ERROR:" in capsys.readouterr().err
    assert len(operator_alerts) == 1
    assert "cannot be read" in operator_alerts[0]["cause"]
    assert harness.calls() == []


# ---------------------------------------------------------------------------
# (e), (f): the run says whose findings it acts on, and how old they are
# ---------------------------------------------------------------------------


def test_3166_e_dry_run_prints_the_report_date_and_acts_on_its_repos(harness, capsys):
    dated = datetime.now(UTC) - timedelta(days=10, hours=1)
    report = _standard_report(harness.audit_dir, dated)
    harness.set_branches("main")

    rc = fix.main(["--from-audit", str(report)])

    out = capsys.readouterr().out
    assert rc == 0
    expected = (
        f"Findings from audit-20260101-000000-classic.md, "
        f"dated {dated.strftime('%Y-%m-%d')} (10 days old)"
    )
    assert _findings_lines(out) == [expected]
    assert out.index(expected) < out.index("Phase 1")
    assert harness.lookups() == [
        ["api", f"/repos/{OWNER}/repo-a", *LOOKUP_TAIL],
        ["api", f"/repos/{OWNER}/repo-b", *LOOKUP_TAIL],
    ]
    previews = [line for line in out.splitlines() if "would PATCH" in line]
    assert previews == [f"  would PATCH /repos/{OWNER}/repo-c {{has_wiki: false}}"]
    assert harness.server.puts == []
    assert harness.server.patches == []


def test_3166_f_default_run_names_the_newest_audit_mode_report(harness, capsys):
    _audit_folder(harness.audit_dir)
    harness.set_branches("main")

    rc = fix.main([])

    findings = _findings_lines(capsys.readouterr().out)
    assert rc == 0
    assert len(findings) == 1
    assert findings[0].startswith(
        "Findings from audit-20260101-000000-classic.md, dated 2026-01-01 ("
    )


# ---------------------------------------------------------------------------
# (g): --apply writes to the report's repos and saves its fix report
# ---------------------------------------------------------------------------


def test_3166_g_apply_writes_exactly_the_report_repos(harness, capsys):
    report = _standard_report(harness.audit_dir, datetime.now(UTC) - timedelta(days=3))
    harness.set_branches("main")
    harness.set_read_back(READ_BACK)

    rc = fix.main(["--apply", "--from-audit", str(report)])

    capsys.readouterr()
    assert rc == 0
    assert [path for path, _ in harness.server.puts] == [
        f"/repos/{OWNER}/repo-a/branches/main/protection",
        f"/repos/{OWNER}/repo-b/branches/main/protection",
    ]
    assert harness.server.patches == [(f"/repos/{OWNER}/repo-c", {"has_wiki": False})]
    assert len(sorted(harness.audit_dir.glob("fix-*.md"))) == 1


# ---------------------------------------------------------------------------
# (h): the literal lists are gone
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["REPOS_NO_PROTECTION", "REPOS_WIKI_CONTENT"])
def test_3166_h_the_literal_target_lists_are_gone(name):
    assert not hasattr(fix, name)
