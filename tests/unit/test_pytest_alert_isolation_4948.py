"""No pytest run sends operator alert mail or writes the real alerts log (#4948).

``tests/conftest.py`` patches the alert module inside the pytest process, but
a child Python process never loads ``conftest.py``. Before #4948 such a child
inherited the real home and the real AWS setup, so a failure path it reached
mailed the operator through SES and appended to the real
``~/.assemblyzero/alerts.jsonl``.

Every child these tests start first proves the isolation is in place and
exits non-zero, without calling ``alert_operator()``, when it is not: a run of
this file on a tree without the fix fails without sending anything.

Only the real log's line count, byte size and SHA-256 are read, never its
lines.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the home redirect is the POSIX side (#4948)"
)

REPO = Path(__file__).resolve().parents[2]
SITE_DIR = REPO / "tests" / "alert_isolation_site"
STAND_IN_SENDER = "tests@example.invalid"
REAL_HOME_ENV = "ASSEMBLYZERO_TEST_REAL_HOME"
ALERT_DIR_ENV = "ASSEMBLYZERO_TEST_ALERT_DIR"


def _real_home() -> str:
    """The operator's home, never the redirected one: what the conftest
    recorded, else the password database."""
    recorded = os.environ.get(REAL_HOME_ENV)
    if recorded:
        return os.path.realpath(recorded)
    import pwd

    return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)


def _real_log() -> Path:
    return Path(_real_home()) / ".assemblyzero" / "alerts.jsonl"


def _fingerprint(path: Path) -> tuple[int, int, str] | None:
    """Line count, byte size and SHA-256 of ``path``; None when absent."""
    if not path.is_file():
        return None
    data = path.read_bytes()
    return data.count(b"\n"), len(data), hashlib.sha256(data).hexdigest()


def _isolation_problems() -> list[str]:
    """What is missing from this process's environment for a child to be safe."""
    problems = []
    if os.path.realpath(os.path.expanduser("~")) == _real_home():
        problems.append("HOME is the real home")
    entries = [os.path.realpath(p) for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    if os.path.realpath(SITE_DIR) not in entries:
        problems.append(f"{SITE_DIR} is not on PYTHONPATH")
    for name in ("AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE"):
        value = os.environ.get(name, "")
        if not value or os.path.exists(value):
            problems.append(f"{name} does not point at a missing file")
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"):
        if name in os.environ:
            problems.append(f"{name} is set")
    if not os.environ.get(ALERT_DIR_ENV):
        problems.append(f"{ALERT_DIR_ENV} is not set")
    return problems


def _blocked_attempts() -> int:
    folder = os.environ.get(ALERT_DIR_ENV)
    if not folder:
        return 0
    path = Path(folder) / "ses-stand-in.jsonl"
    return path.read_text(encoding="utf-8").count("\n") if path.is_file() else 0


# A child that loads the test-only sitecustomize. It proves the SES stub and
# the state-dir redirect are installed and that its log is not the real one,
# and exits 3 before alerting when any of that is missing.
_SITE_CHILD = r'''
import os, sys
real_state = os.path.join(os.path.realpath(sys.argv[1]), ".assemblyzero")
from assemblyzero.core import alert
if not getattr(alert._ses_client, "pytest_alert_stub", False):
    sys.stdout.write("NO-SES-STUB\n"); sys.exit(3)
if not getattr(alert._state_dir, "pytest_alert_stub", False):
    sys.stdout.write("NO-STATE-REDIRECT\n"); sys.exit(3)
log = alert.alerts_log_path()
if os.path.realpath(str(log.parent)) == real_state:
    sys.stdout.write("REAL-STATE-DIR\n"); sys.exit(3)
try:
    alert.alert_operator(what="isolation probe 4948", where="sitecustomize child",
                         cause="probe", consequence="none")
    sys.stdout.write("DELIVERED-TO-STAND-IN\n")
except alert.AlertDeliveryError as exc:
    sys.stdout.write("NOT-DELIVERED " + str(exc) + "\n")
sys.stdout.write("BOTO3-LOADED " + str("boto3" in sys.modules) + "\n")
sys.stdout.write("LOG " + str(log) + "\n")
'''

# A child started with -I, which ignores PYTHONPATH and so never loads the
# sitecustomize: only the environment protects it. It proves its home is not
# the real one and that no AWS credentials resolve, and exits before alerting
# when either fails.
_ISOLATED_CHILD = r'''
import os, sys
real_home = os.path.realpath(sys.argv[1])
if os.path.realpath(os.path.expanduser("~")) == real_home:
    sys.stdout.write("REAL-HOME\n"); sys.exit(3)
import boto3
if boto3.Session().get_credentials() is not None:
    sys.stdout.write("AWS-CREDENTIALS\n"); sys.exit(4)
from assemblyzero.core import alert
if getattr(alert._ses_client, "pytest_alert_stub", False):
    sys.stdout.write("SITECUSTOMIZE-LOADED\n"); sys.exit(5)
log = alert.alerts_log_path()
if os.path.realpath(str(log.parent)) == os.path.join(real_home, ".assemblyzero"):
    sys.stdout.write("REAL-STATE-DIR\n"); sys.exit(6)
try:
    alert.alert_operator(what="isolated probe 4948", where="-I child",
                         cause="probe", consequence="none")
except alert.AlertDeliveryError as exc:
    sys.stdout.write("NOT-DELIVERED " + str(exc) + "\n")
sys.stdout.write("LOG " + str(log) + "\n")
'''

_HOOK_CHECK = (
    "import os, sys\n"
    "hooked = any(type(f).__name__ == '_PatchOnImport' for f in sys.meta_path)\n"
    "home = os.path.realpath(os.path.expanduser('~'))\n"
    "sys.stdout.write(f'{hooked} {home == os.path.realpath(sys.argv[1])}')\n"
)


def _log_line(stdout: str) -> Path:
    lines = [line for line in stdout.splitlines() if line.startswith("LOG ")]
    assert lines, stdout
    return Path(lines[-1][4:])


def test_in_process_alert_log_is_not_the_real_one():
    """An in-process call of the real ``alert_operator`` (a module that bound
    the name at import, #4898) appends under the redirected home."""
    from assemblyzero.core import alert

    assert os.path.realpath(alert.alerts_log_path()) != os.path.realpath(_real_log())
    assert os.path.realpath(alert._state_dir()) != os.path.realpath(_real_log().parent)


def test_a_child_alert_sends_no_mail_and_writes_no_real_log():
    """(a) A real child Python process calls ``alert_operator()``: the email
    goes to the stand-in SES client (no boto3 is even loaded), the record
    lands in the redirected log, and the real log is byte-for-byte
    unchanged."""
    before = _fingerprint(_real_log())
    attempts_before = _blocked_attempts()
    env = dict(os.environ, AZ_OPERATOR_EMAIL_FROM=STAND_IN_SENDER)

    result = subprocess.run(
        [sys.executable, "-c", _SITE_CHILD, _real_home()],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=120, check=False,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "DELIVERED-TO-STAND-IN" in result.stdout, result.stdout
    assert "BOTO3-LOADED False" in result.stdout, "a real SES client was built"
    assert _blocked_attempts() == attempts_before + 1
    log = _log_line(result.stdout)
    assert "isolation probe 4948" in log.read_text(encoding="utf-8")
    assert _fingerprint(_real_log()) == before


def test_an_isolated_child_is_protected_by_the_environment_alone():
    """A ``-I`` child skips the sitecustomize; the redirected home and the AWS
    variables alone stop the send and the real write."""
    before = _fingerprint(_real_log())
    env = dict(os.environ, AZ_OPERATOR_EMAIL_FROM=STAND_IN_SENDER)

    result = subprocess.run(
        [sys.executable, "-I", "-c", _ISOLATED_CHILD, _real_home()],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=120, check=False,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "NOT-DELIVERED email:" in result.stdout, result.stdout
    assert "NoCredentialsError" in result.stdout, result.stdout
    log = _log_line(result.stdout)
    assert "isolated probe 4948" in log.read_text(encoding="utf-8")
    assert _fingerprint(_real_log()) == before


@pytest.mark.skipif(not Path("/usr/bin/python3").is_file(), reason="no system python3")
def test_a_stdlib_child_loads_the_hook_without_error(tmp_path):
    """The sitecustomize is stdlib-only: the system interpreter, which cannot
    import assemblyzero, loads it silently, and its home is redirected too."""
    result = subprocess.run(
        ["/usr/bin/python3", "-c", _HOOK_CHECK, _real_home()],
        cwd=tmp_path, env=dict(os.environ), capture_output=True, text=True,
        timeout=60, check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "True False"
    assert result.stderr == ""


def test_a_child_with_its_own_sitecustomize_still_runs_it(tmp_path):
    """The test-only sitecustomize hands on to the next one on the path."""
    own = tmp_path / "own"
    own.mkdir()
    marker = tmp_path / "ran.txt"
    (own / "sitecustomize.py").write_text(
        f"open({str(marker)!r}, 'w', encoding='utf-8').write('ran')\n", encoding="utf-8"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (env.get("PYTHONPATH", ""), str(own)) if p)

    result = subprocess.run(
        [sys.executable, "-c", _HOOK_CHECK, _real_home()],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60, check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == "True False"
    assert marker.read_text(encoding="utf-8") == "ran"


def test_the_named_offenders_leave_the_real_alerts_log_unchanged():
    """(b) The two test files #4948 names, run whole in a child pytest, leave
    the real alerts log byte-for-byte unchanged. Nothing is started unless
    this process's environment already isolates its children."""
    problems = _isolation_problems()
    if problems:
        pytest.fail("not starting the child pytest: " + "; ".join(problems))
    before = _fingerprint(_real_log())

    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q",
            "tests/unit/test_pat_session_terminal.py",
            "tests/unit/tools/test_open_issues_vs_main_4439.py",
        ],
        cwd=REPO, env=dict(os.environ), capture_output=True, text=True,
        timeout=600, check=False,
    )

    assert result.returncode == 0, result.stdout[-2000:]
    assert _fingerprint(_real_log()) == before


def _isolation_env() -> dict[str, str]:
    """The variables the isolation sets or removes, as they stand now."""
    names = {"HOME", "PYTHONPATH", REAL_HOME_ENV, ALERT_DIR_ENV}
    return {k: v for k, v in os.environ.items() if k in names or k.startswith("AWS_")}


# Taken when pytest imports this module, which is collection time.
_PROBLEMS_AT_COLLECTION = _isolation_problems() if sys.platform != "win32" else []


def test_the_isolation_is_there_at_collection_and_a_stand_in_session_leaves_it(
    tmp_path, monkeypatch
):
    """The isolation was in place when this module was collected, and a second
    ``pytest_sessionstart`` with a stand-in session, as test_drive_root_guard.py
    makes, neither fails nor re-installs nor removes it; nor does the stand-in's
    ``pytest_sessionfinish``. Nothing here alerts or starts a child."""
    assert _PROBLEMS_AT_COLLECTION == []
    assert _isolation_problems() == []
    from tests import conftest, drive_root_guard

    monkeypatch.setattr(drive_root_guard, "GUARDED_ROOTS", (tmp_path / "fake",))
    reporter = SimpleNamespace(write_line=lambda line: None)
    session = SimpleNamespace(
        config=SimpleNamespace(
            pluginmanager=SimpleNamespace(get_plugin=lambda name: reporter)
        ),
        exitstatus=0,
    )
    before = _isolation_env()

    conftest.pytest_sessionstart(session)
    after_start = _isolation_env()
    conftest.pytest_sessionfinish(session, 0)

    assert after_start == before
    assert _isolation_env() == before
    assert not hasattr(session.config, "_alert_isolation_restore")
    assert _isolation_problems() == []
