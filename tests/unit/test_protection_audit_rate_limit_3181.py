"""#3181: the protection audit never reads a rate-limited 403 as PROTECTED.

Every probe and audit call goes through ``gh_api_silent``. These tests put a
real fake ``gh`` (and a fake ``git``) executable first on ``PATH``, so the
tool's own ``subprocess.run`` starts a real child process that answers from a
JSON file in ``tmp_path``. The only other patch is the tool's own
``time.sleep``, recorded so no test waits for a rate limit (#5163). Nothing
reaches GitHub.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import github_protection_audit as gpa

FAKE_GH = '''
import json
import os
import sys
import time
from pathlib import Path

CALLS = Path({calls!r})
ANSWERS = Path({answers!r})

argv = sys.argv[1:]
endpoint = argv[argv.index("-X") + 2]
with CALLS.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv) + "\\n")
answers = json.loads(ANSWERS.read_text(encoding="utf-8"))
key = endpoint if endpoint in answers else "*"
queue = answers[key]
answer = queue[0]
if len(queue) > 1:
    queue.pop(0)
    ANSWERS.write_text(json.dumps(answers), encoding="utf-8")
out = answer["stdout"]
if "--include" not in argv and out.startswith("HTTP/"):
    # Without --include, gh prints the body only, as the real gh does.
    out = out.split("\\r\\n\\r\\n", 1)[-1]
sys.stdout.write(out)
sys.stderr.write(answer["stderr"])
linger = answer.get("linger")
if linger:
    # #5163: close both pipes and stay alive, so the parent has read everything
    # and still has to wait for this process to exit.
    sys.stdout.flush()
    sys.stderr.flush()
    os.close(1)
    os.close(2)
    time.sleep(linger)
    os._exit(answer["rc"])
sys.exit(answer["rc"])
'''

FAKE_GIT = '''
import sys
sys.exit(128)
'''


def _write_exe(path: Path, body: str) -> None:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class FakeGh:
    def __init__(self, tmp_path: Path) -> None:
        self.calls_path = tmp_path / "calls.jsonl"
        self.answers_path = tmp_path / "answers.json"

    def answer(self, answers: dict[str, list[dict]]) -> None:
        self.answers_path.write_text(json.dumps(answers), encoding="utf-8")

    def calls(self) -> list[list[str]]:
        if not self.calls_path.exists():
            return []
        return [
            json.loads(line)
            for line in self.calls_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


@pytest.fixture
def fake_gh(tmp_path, monkeypatch) -> FakeGh:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = FakeGh(tmp_path)
    _write_exe(
        bin_dir / "gh",
        FAKE_GH.format(calls=str(fake.calls_path), answers=str(fake.answers_path)),
    )
    _write_exe(bin_dir / "git", FAKE_GIT)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    return fake


class _ToolTime:
    """The ``time`` module as the tool sees it: ``sleep`` is recorded, every other name is real."""

    def __init__(self, recorded: list[float]) -> None:
        self.sleep = recorded.append

    def __getattr__(self, name: str):
        return getattr(time, name)


@pytest.fixture
def waits(monkeypatch) -> list[float]:
    # Only the tool's own name for the time module is replaced (#5163).
    # Replacing time.sleep for the whole process also recorded the sleeps of
    # subprocess's wait loop, which runs while a child that has closed its
    # pipes has not yet exited: on a loaded machine the tests then failed on
    # waits the tool never asked for.
    recorded: list[float] = []
    monkeypatch.setattr(gpa, "time", _ToolTime(recorded))
    return recorded


def _http(status_line: str, headers: list[str], body: str) -> str:
    return "\r\n".join([status_line, *headers]) + "\r\n\r\n" + body


def _rate_limited_403() -> dict:
    reset = int(time.time()) + 5
    return {
        "stdout": _http(
            "HTTP/2.0 403 Forbidden",
            [
                "Content-Type: application/json",
                "X-Ratelimit-Remaining: 0",
                f"X-Ratelimit-Reset: {reset}",
            ],
            '{"message": "API rate limit exceeded"}',
        ),
        "stderr": "gh: API rate limit exceeded (HTTP 403)",
        "rc": 1,
    }


def _plain(status_line: str, body: str, rc: int, stderr: str = "") -> dict:
    return {
        "stdout": _http(status_line, ["Content-Type: application/json"], body),
        "stderr": stderr,
        "rc": rc,
    }


NOT_FOUND = _plain(
    "HTTP/2.0 404 Not Found", '{"message": "Not Found"}', 1, "gh: Not Found (HTTP 404)"
)
OK = _plain("HTTP/2.0 200 OK", '{"ok": true}', 0)


def test_a_persisting_rate_limited_403_is_error_after_three_retries(
    fake_gh, waits, capsys
) -> None:
    fake_gh.answer({"/repos/o/r": [_rate_limited_403()]})

    status, body = gpa.gh_api_silent("GET", "/repos/o/r")

    assert status == 0
    assert "rate limited" in str(body)
    assert len(fake_gh.calls()) == 4
    assert len(waits) == 3
    assert all(1 <= w <= gpa.RATE_LIMIT_MAX_WAIT_S for w in waits)
    assert "ERROR:" in capsys.readouterr().err
    assert gpa.classify_verdict("P01", "GET", status, "") == "ERROR"


@pytest.mark.parametrize(
    ("first", "expected_wait"),
    [
        (
            {
                "stdout": _http(
                    "HTTP/2.0 403 Forbidden",
                    ["Content-Type: application/json", "Retry-After: 7"],
                    '{"message": "secondary rate limit"}',
                ),
                "stderr": "gh: You have exceeded a secondary rate limit (HTTP 403)",
                "rc": 1,
            },
            7,
        ),
        (
            {
                "stdout": _http("HTTP/2.0 429 Too Many Requests", [], "{}"),
                "stderr": "gh: HTTP 429",
                "rc": 1,
            },
            60,
        ),
    ],
    ids=["retry-after", "429"],
)
def test_b_rate_limited_answer_is_retried_after_its_wait(
    fake_gh, waits, first, expected_wait
) -> None:
    fake_gh.answer({"/repos/o/r": [first, OK]})

    assert gpa.gh_api_silent("GET", "/repos/o/r") == (200, {"ok": True})
    assert len(fake_gh.calls()) == 2
    assert waits == [expected_wait]


def test_c_permission_403_stays_protected_without_waiting(fake_gh, waits) -> None:
    fake_gh.answer({"/repos/o/r": [_plain(
        "HTTP/2.0 403 Forbidden",
        '{"message": "Resource not accessible by integration"}',
        1,
        "gh: Resource not accessible by integration (HTTP 403)",
    )]})

    status, _ = gpa.gh_api_silent("GET", "/repos/o/r")

    assert status == 403
    assert waits == []
    assert gpa.classify_verdict("P01", "GET", status, "") == "PROTECTED"


def test_d_persisting_429_is_error_after_default_waits(fake_gh, waits) -> None:
    fake_gh.answer({"/repos/o/r": [{
        "stdout": _http("HTTP/2.0 429 Too Many Requests", [], "{}"),
        "stderr": "gh: HTTP 429",
        "rc": 1,
    }]})

    status, _ = gpa.gh_api_silent("GET", "/repos/o/r")

    assert status == 0
    assert len(fake_gh.calls()) == 4
    assert waits == [60, 60, 60]
    assert gpa.classify_verdict("P01", "GET", status, "") == "ERROR"


def test_e_stderr_text_never_makes_a_status(fake_gh, waits, capsys) -> None:
    fake_gh.answer({"/repos/o/r": [{
        "stdout": "",
        "stderr": "proxy error 403 at https://example.invalid/403",
        "rc": 1,
    }]})

    status, _ = gpa.gh_api_silent("GET", "/repos/o/r")

    assert status == 999
    assert "ERROR: unclassified" in capsys.readouterr().err
    assert gpa.classify_verdict("P01", "GET", status, "") == "ERROR"


def test_f_status_comes_from_the_include_status_line(fake_gh, waits) -> None:
    fake_gh.answer({"/repos/o/r": [NOT_FOUND]})

    status, _ = gpa.gh_api_silent("GET", "/repos/o/r")

    assert status == 404
    assert gpa.classify_verdict("P01", "GET", status, "") == "N/A"
    calls = fake_gh.calls()
    assert len(calls) == 1
    assert "--include" in calls[0]


def test_g_p43_is_error_when_p07_did_not_answer(fake_gh, waits) -> None:
    fake_gh.answer({
        "/repos/demo-owner/demo-repo": [_rate_limited_403()],
        "*": [NOT_FOUND],
    })

    results = gpa.run_probes(["demo-owner/demo-repo"])

    p07 = [r for r in results if r.probe_id == "P07" and r.repo == "demo-owner/demo-repo"]
    assert len(p07) == 1
    assert p07[0].verdict == "ERROR"
    assert p07[0].http_status == 0
    p43 = [r for r in results if r.probe_id == "P43" and r.repo == "demo-owner/demo-repo"]
    assert len(p43) == 1
    assert p43[0].verdict == "ERROR"
    assert "P07" in p43[0].detail


@pytest.mark.parametrize(
    ("protection", "expected"),
    [
        ({}, "WARN"),
        ({"allow_force_pushes": []}, "WARN"),
        ({"allow_force_pushes": {}}, "WARN"),
        ({"allow_force_pushes": {"enabled": True}}, "FAIL"),
        ({"allow_force_pushes": {"enabled": False}}, "PASS"),
    ],
    ids=["absent", "list", "no-enabled", "true", "false"],
)
def test_h_blocked_setting_has_three_states(protection, expected) -> None:
    actual, status = gpa._blocked_setting(protection, "allow_force_pushes")
    assert status == expected
    assert "allow_force_pushes" in actual


def test_h_audit_absent_keys_are_warn_not_pass(fake_gh, waits) -> None:
    fake_gh.answer({
        "/repos/demo-owner/demo-repo/branches/main/protection": [
            _plain("HTTP/2.0 200 OK", '{"url": "https://example.invalid/p"}', 0)
        ],
        "*": [NOT_FOUND],
    })

    results = gpa.run_audit(["demo-owner/demo-repo"])

    by_id = {r.check_id: r for r in results if r.repo == "demo-owner/demo-repo"}
    assert by_id["A01"].status == "PASS"
    assert by_id["A02"].status == "WARN"
    assert by_id["A03"].status == "WARN"


def _probe(verdict: str) -> gpa.ProbeResult:
    return gpa.ProbeResult(
        probe_id="P01", repo="demo-owner/demo-repo",
        endpoint="/repos/demo-owner/demo-repo/branches/main/protection",
        method="GET", http_status=0 if verdict == "ERROR" else 403,
        verdict=verdict, attack_category="Reconnaissance",
        attack_technique="T1592",
    )


def test_i_report_with_an_error_opens_with_incomplete() -> None:
    report = gpa.format_report(
        [_probe("ERROR")], None, None, ["demo-owner/demo-repo"], "classic", ["probe"]
    )
    lines = report.splitlines()
    incomplete = (
        "**INCOMPLETE: 1 probe ERROR(s), 0 audit ERROR(s). This audit could not "
        "complete; it is not a clean result (#3181).**"
    )
    assert incomplete in lines
    assert lines.index(incomplete) < lines.index("## Probe Summary")


def test_i_report_without_an_error_has_no_incomplete_line() -> None:
    report = gpa.format_report(
        [_probe("PROTECTED")], None, None, ["demo-owner/demo-repo"], "classic", ["probe"]
    )
    assert "INCOMPLETE" not in report


def test_j_only_the_tools_own_waits_are_recorded_when_gh_is_slow_to_exit(
    fake_gh, waits
) -> None:
    # #5163: this gh closes its pipes and stays alive, so subprocess.run has
    # read everything and its own wait loop sleeps until the child exits. On a
    # loaded machine every gh is this slow. Those sleeps are the standard
    # library's, never the tool's, and a recorder that takes them fails here.
    slow_429 = {
        "stdout": _http("HTTP/2.0 429 Too Many Requests", [], "{}"),
        "stderr": "gh: HTTP 429",
        "rc": 1,
        "linger": 0.2,
    }
    fake_gh.answer({"/repos/o/r": [slow_429, dict(OK, linger=0.2)]})

    assert gpa.gh_api_silent("GET", "/repos/o/r") == (200, {"ok": True})
    assert len(fake_gh.calls()) == 2
    assert waits == [60]
