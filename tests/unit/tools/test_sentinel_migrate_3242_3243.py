"""sentinel_migrate.py keeps every other required check and PUTs only on --apply.

#3242: the PUT payload replaced the whole required-checks list with the one
new context, so a repo that also required CI lost CI from branch protection,
and the post-PUT check (new present, old absent) printed a success tick.
The payload now carries the other checks through, a repo with other checks
is refused unless the caller passes --allow-other-checks, and the run
verifies that the surviving set equals the intended one.

#3243: a bare run PUT branch protection on every repo the audit CSV listed.
Dry run is now the default, `--apply` mutates, and `--dry-run` is kept as a
no-op alias. The other half of #3243, the exit code, was already fixed on
main: a run with any failed repo exits 1 (the last test here shows it).

The tool talks to a real HTTP server on 127.0.0.1 that stands in for the
GitHub branch-protection API and records every PUT; only the gpg-decrypted
PAT session is replaced, with one that yields a dummy token.
"""

from __future__ import annotations

import copy
import csv
import json
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))

import sentinel_migrate

OLD = sentinel_migrate.OLD_CONTEXT
NEW = sentinel_migrate.NEW_CONTEXT
WORKER = sentinel_migrate.WORKER_APP_ID
LEGACY_APP = 15368
CI = "CI"


def _protection(checks: list[dict]) -> dict:
    """A branch-protection GET body in GitHub's shape."""
    return {
        "required_status_checks": {
            "strict": True,
            "contexts": [c["context"] for c in checks],
            "checks": copy.deepcopy(checks),
        },
        "enforce_admins": {"enabled": True},
        "required_pull_request_reviews": {
            "dismiss_stale_reviews": False,
            "require_code_owner_reviews": False,
            "required_approving_review_count": 0,
        },
        "restrictions": None,
        "required_linear_history": {"enabled": False},
    }


OUTLIER_ONLY = [{"context": OLD, "app_id": LEGACY_APP}]
OUTLIER_WITH_CI = [
    {"context": OLD, "app_id": LEGACY_APP},
    {"context": CI, "app_id": LEGACY_APP},
]


class FakeGitHub(ThreadingHTTPServer):
    """The four endpoints the tool calls, with branch protection held per repo."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.protection: dict[str, dict] = {}
        self.puts: list[tuple[str, dict]] = []
        self.drop_on_put: set[str] = set()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def contexts(self, repo: str) -> list[str]:
        return [c["context"] for c in self.protection[repo]["required_status_checks"]["checks"]]


class _Handler(BaseHTTPRequestHandler):
    server: FakeGitHub

    def log_message(self, *_args) -> None:  # keep test output clean
        return None

    def _send(self, status: int, body: object) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _repo(self) -> tuple[str, list[str]]:
        parts = self.path.split("?", 1)[0].strip("/").split("/")
        # repos / <owner> / <repo> / ...
        return parts[2], parts[3:]

    def do_GET(self) -> None:
        repo, rest = self._repo()
        if rest == ["branches", "main", "protection"]:
            if repo not in self.server.protection:
                self._send(500, {"message": "server error"})
                return
            self._send(200, self.server.protection[repo])
        elif rest == ["pulls"]:
            self._send(200, [{"head": {"sha": "abc123"}}])
        elif rest == ["commits", "abc123", "check-runs"]:
            self._send(200, {"check_runs": [{"name": NEW, "conclusion": "success"}]})
        else:
            self._send(404, {"message": "Not Found"})

    def do_PUT(self) -> None:
        repo, rest = self._repo()
        assert rest == ["branches", "main", "protection"], self.path
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.puts.append((repo, payload))
        checks = payload["required_status_checks"]["checks"]
        if repo in self.server.drop_on_put:
            checks = [c for c in checks if c["context"] == NEW]
        stored = _protection(
            [{"context": c["context"], "app_id": c.get("app_id")} for c in checks]
        )
        self.server.protection[repo] = stored
        self._send(200, stored)


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch):
    server = FakeGitHub()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setattr(sentinel_migrate, "GH_API", server.url)
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextmanager
def _dummy_pat_session():
    yield "dummy-token-for-tests"


@pytest.fixture
def audit_csv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Write an audit CSV listing the given repos as outliers; point the tool at it."""

    def write(*repos: str) -> Path:
        path = tmp_path / "branch-protection-audit.csv"
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["repo", "review_count", "strict", "contexts", "app_ids", "enforce_admins"])
            for repo in repos:
                w.writerow([repo, "0", "true", OLD, str(LEGACY_APP), "true"])
        monkeypatch.setattr(sentinel_migrate, "AUDIT_CSV", path)
        return path

    monkeypatch.setattr(sentinel_migrate, "classic_pat_session", _dummy_pat_session)
    return write


# --- #3242: the payload swaps one entry -----------------------------------


class TestPayloadSwapsOneEntry3242:
    def test_other_checks_are_carried_through(self):
        payload = sentinel_migrate.build_put_payload(_protection(OUTLIER_WITH_CI))

        assert payload["required_status_checks"]["checks"] == [
            {"context": CI, "app_id": LEGACY_APP},
            {"context": NEW, "app_id": WORKER},
        ]
        assert payload["required_status_checks"]["strict"] is True

    def test_legacy_contexts_form_is_carried_through(self):
        protection = _protection(OUTLIER_WITH_CI)
        del protection["required_status_checks"]["checks"]

        payload = sentinel_migrate.build_put_payload(protection)

        assert payload["required_status_checks"]["checks"] == [
            {"context": CI},
            {"context": NEW, "app_id": WORKER},
        ]

    def test_new_context_is_not_listed_twice(self):
        both = OUTLIER_ONLY + [{"context": NEW, "app_id": WORKER}]

        payload = sentinel_migrate.build_put_payload(_protection(both))

        assert payload["required_status_checks"]["checks"] == [
            {"context": NEW, "app_id": WORKER},
        ]


class TestGuardAndVerificationSeeTheSet3242:
    def test_repo_with_other_checks_is_refused_without_opt_in(self, github, operator_alerts):
        github.protection["svc"] = _protection(OUTLIER_WITH_CI)

        status = sentinel_migrate.migrate_repo("svc", "tok", dry_run=False)

        assert ": REFUSING" in status
        assert CI in status and "--allow-other-checks" in status
        assert github.puts == []
        assert github.contexts("svc") == [OLD, CI]
        assert [a["what"] for a in operator_alerts] == [
            "Refused sentinel migration because other required checks are present"
        ]

    def test_opt_in_keeps_ci_required(self, github):
        github.protection["svc"] = _protection(OUTLIER_WITH_CI)

        status = sentinel_migrate.migrate_repo(
            "svc", "tok", dry_run=False, allow_other_checks=True
        )

        assert "✓" in status, status
        [(repo, payload)] = github.puts
        assert repo == "svc"
        assert [c["context"] for c in payload["required_status_checks"]["checks"]] == [CI, NEW]
        assert github.contexts("svc") == [CI, NEW]

    def test_dry_run_names_what_is_kept_removed_and_added(self, github):
        github.protection["svc"] = _protection(OUTLIER_WITH_CI)

        status = sentinel_migrate.migrate_repo(
            "svc", "tok", dry_run=True, allow_other_checks=True
        )

        assert github.puts == []
        plan = json.loads(status.split("\n", 1)[1])
        assert plan["kept"] == [CI]
        assert plan["removed"] == [OLD]
        assert plan["added"] == [NEW]

    def test_a_check_missing_after_the_put_is_an_error(self, github, operator_alerts):
        """New present and old gone is not enough: CI went missing, so it fails."""
        github.protection["svc"] = _protection(OUTLIER_WITH_CI)
        github.drop_on_put.add("svc")

        status = sentinel_migrate.migrate_repo(
            "svc", "tok", dry_run=False, allow_other_checks=True
        )

        assert ": ERROR" in status
        assert "verification did not show expected state" in status
        assert "missing=['CI']" in status
        assert len(github.puts) == 1
        assert operator_alerts[-1]["what"] == "Post-PUT branch protection verification failed"


# --- #3243: dry run is the default ----------------------------------------


class TestDryRunIsTheDefault3243:
    def test_bare_run_never_puts(self, github, audit_csv, capsys):
        github.protection["svc"] = _protection(OUTLIER_ONLY)
        audit_csv("svc")

        rc = sentinel_migrate.main([])

        out = capsys.readouterr().out
        assert rc == 0
        assert github.puts == []
        assert github.contexts("svc") == [OLD]
        assert "svc: DRY-RUN" in out
        assert "--apply" in out

    def test_dry_run_flag_is_a_no_op_alias(self, github, audit_csv, capsys):
        github.protection["svc"] = _protection(OUTLIER_ONLY)
        audit_csv("svc")

        rc = sentinel_migrate.main(["--dry-run"])

        assert rc == 0
        assert github.puts == []
        assert "svc: DRY-RUN" in capsys.readouterr().out

    def test_apply_puts_and_verifies(self, github, audit_csv, capsys):
        github.protection["svc"] = _protection(OUTLIER_ONLY)
        audit_csv("svc")

        rc = sentinel_migrate.main(["--apply"])

        assert rc == 0
        assert len(github.puts) == 1
        assert github.contexts("svc") == [NEW]
        assert f"svc: {OLD} → {NEW}  ✓" in capsys.readouterr().out

    def test_apply_with_dry_run_is_refused(self, github, audit_csv):
        github.protection["svc"] = _protection(OUTLIER_ONLY)
        audit_csv("svc")

        with pytest.raises(SystemExit) as exc:
            sentinel_migrate.main(["--apply", "--dry-run"])

        assert exc.value.code == 2
        assert github.puts == []

    def test_apply_with_opt_in_keeps_ci(self, github, audit_csv):
        github.protection["svc"] = _protection(OUTLIER_WITH_CI)
        audit_csv("svc")

        rc = sentinel_migrate.main(["--apply", "--allow-other-checks"])

        assert rc == 0
        assert github.contexts("svc") == [CI, NEW]

    def test_apply_without_opt_in_refuses_and_exits_1(self, github, audit_csv):
        github.protection["svc"] = _protection(OUTLIER_WITH_CI)
        audit_csv("svc")

        rc = sentinel_migrate.main(["--apply"])

        assert rc == 1
        assert github.puts == []
        assert github.contexts("svc") == [OLD, CI]

    def test_usage_text_says_dry_run_is_the_default(self):
        doc = sentinel_migrate.__doc__
        assert "Default is live execution" not in doc
        assert "--apply" in doc
        assert "--allow-other-checks" in doc

    def test_every_repo_failing_exits_1(self, github, audit_csv, capsys):
        """The exit-code half of #3243, already fixed on main before this change."""
        audit_csv("gone")  # the fake server answers 500 for an unknown repo

        rc = sentinel_migrate.main([])

        assert rc == 1
        assert "gone: ERROR fetching current protection" in capsys.readouterr().out
