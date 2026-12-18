"""Keep every pytest run, and every process it starts, off the operator's
alert channel (#4948).

``tests/conftest.py`` patches ``assemblyzero.core.alert`` inside the pytest
process. A child process never loads ``conftest.py``: before #4948 it
inherited the real home and the real AWS setup, so a failure path it reached
mailed the operator through SES and appended to the real
``~/.assemblyzero/alerts.jsonl``, and so did an in-process call through a
module that bound ``alert_operator`` by name at import (#4898).

``install`` changes the process environment once, before collection, and
every child inherits it:

* ``HOME`` becomes a stand-in home: one symlink per entry of the real home,
  except ``.aws`` (absent) and ``.assemblyzero`` (a real folder holding one
  symlink per entry of the real one, except ``alerts.jsonl`` and
  ``alert.json``). git, gh, poetry, ssh and gpg read the same files as
  before; the alerts log lands in the stand-in, whose ``alert.json`` names
  the stand-in sender ``tests@example.invalid``, so an alert reaches the SES
  client step as it did on the operator's machine, and stops there.
* Every ``AWS_`` variable is removed, the credentials and config files point
  at paths that do not exist, and the instance metadata lookup is off, so no
  AWS credentials resolve in any child.
* ``tests/alert_isolation_site`` goes first on ``PYTHONPATH``; its
  ``sitecustomize`` blocks the SES client in every child that loads it.

A child started with ``-I``, ``-E`` or ``-S`` skips the sitecustomize, and
the system interpreter cannot import assemblyzero; the home and the AWS
variables cover both. Off POSIX the home is not replaced (``Path.home()``
reads ``USERPROFILE`` there and a symlink needs a privilege).

Three children slipped past the environment until #5090, and are now caught:

* A nested pytest that inherits the ``ASSEMBLYZERO_TEST_ALERT_DIR`` marker
  is checked against ``gaps``; when ``HOME`` is missing or the real home,
  ``PYTHONPATH`` does not start with the site folder, or an AWS credential
  variable is back, its session installs the isolation again, keeping a home
  of its own that is not the real one.
* ``guard_python_children`` refuses, before it starts, a Python child given an
  explicit ``env`` whose ``HOME`` is missing or outside this run's temp
  folders: without ``HOME``, ``Path.home()`` reads the password database and
  finds the real home. The refusal also fails the session, even when the test
  swallowed it.
* A child whose sitecustomize could not patch the alert module records it in
  ``$ASSEMBLYZERO_TEST_ALERT_DIR/patch-failures.jsonl``; the session that
  watched that file fails, naming the child and #4948.
"""

from __future__ import annotations

import functools
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path

#: The sender in the stand-in ``alert.json``; the conftest's stand-in too.
STAND_IN_SENDER = "tests@example.invalid"
REAL_HOME_ENV = "ASSEMBLYZERO_TEST_REAL_HOME"
ALERT_DIR_ENV = "ASSEMBLYZERO_TEST_ALERT_DIR"
SITE_DIR = Path(__file__).resolve().parent / "alert_isolation_site"

#: Entries of the real home the stand-in leaves out, and of its .assemblyzero.
HOME_LEFT_OUT = frozenset({".aws", ".assemblyzero"})
STATE_LEFT_OUT = frozenset({"alerts.jsonl", "alert.json"})

#: The AWS variables an inherited isolation must not carry (#5090).
AWS_CREDENTIAL_VARS = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE")
#: Where a child's sitecustomize records a failed patch; its twin is there.
PATCH_FAILURES = "patch-failures.jsonl"
HEADLINE = (
    "FAIL: a child Python process of this run could reach the operator's alert "
    "channel (#4948, #5090):"
)


def real_home() -> Path:
    """The operator's home, as the outermost pytest run found it."""
    recorded = os.environ.get(REAL_HOME_ENV)
    return Path(recorded) if recorded else Path.home()


def _real_homes() -> set[str]:
    """The real home as the outermost run recorded it and as the password
    database has it, the one ``Path.home()`` falls back to without ``HOME``."""
    homes = set()
    recorded = os.environ.get(REAL_HOME_ENV)
    if recorded:
        homes.add(os.path.realpath(recorded))
    import pwd

    try:
        homes.add(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))
    except KeyError:
        pass  # no password entry, so no home for Path.home() to fall back to
    return homes


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def home_gap() -> str | None:
    """Why ``HOME`` leaves this process on the real home, or None (#5090).
    Off POSIX the home is not replaced (#5089), so there is nothing to check."""
    if sys.platform == "win32":
        return None
    home = os.environ.get("HOME")
    if not home:
        return "HOME is missing"
    resolved = os.path.realpath(home)
    if any(_within(real, resolved) for real in _real_homes()):
        return f"HOME {home} is the real home or holds it"
    return None


def gaps() -> list[str]:
    """What is missing from the isolation the inherited marker claims (#5090)."""
    found = []
    gap = home_gap()
    if gap:
        found.append(gap)
    first = os.environ.get("PYTHONPATH", "").split(os.pathsep)[0]
    if not first or os.path.realpath(first) != os.path.realpath(SITE_DIR):
        found.append(f"PYTHONPATH does not start with {SITE_DIR}")
    found.extend(f"{name} is set" for name in AWS_CREDENTIAL_VARS if name in os.environ)
    return found


def _mirror(source: Path, target: Path, left_out: frozenset[str]) -> None:
    target.mkdir(parents=True, exist_ok=True)
    if not source.is_dir():
        return
    for name in sorted(os.listdir(source)):
        if name not in left_out:
            os.symlink(source / name, target / name)


def build_home(home: Path, root: Path) -> Path:
    """The stand-in home under ``root``; see the module docstring."""
    stand_in = root / "home"
    _mirror(home, stand_in, HOME_LEFT_OUT)
    _mirror(home / ".assemblyzero", stand_in / ".assemblyzero", STATE_LEFT_OUT)
    (stand_in / ".assemblyzero" / "alert.json").write_text(
        json.dumps({"email_from": STAND_IN_SENDER}), encoding="utf-8"
    )
    return stand_in


def install(root: Path, keep_home: bool = False) -> dict[str, str | None]:
    """Isolate this process and its children; return what to restore.

    ``keep_home`` leaves a ``HOME`` that ``home_gap`` passed: a nested run
    installing again keeps its own home rather than a stand-in linked into
    the real one (#5090)."""
    home = real_home()
    site = os.path.realpath(SITE_DIR)
    rest = [
        p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep)
        if p and os.path.realpath(p) != site
    ]
    changes: dict[str, str | None] = {
        REAL_HOME_ENV: str(home),
        ALERT_DIR_ENV: str(root / "alert-state"),
        "PYTHONPATH": os.pathsep.join([str(SITE_DIR), *rest]),
        "AWS_SHARED_CREDENTIALS_FILE": str(root / "no-aws" / "credentials"),
        "AWS_CONFIG_FILE": str(root / "no-aws" / "config"),
        "AWS_EC2_METADATA_DISABLED": "true",
    }
    for name in os.environ:
        if name.startswith("AWS_") and name not in changes:
            changes[name] = None
    if sys.platform != "win32" and not keep_home:
        changes["HOME"] = str(build_home(home, root))
    previous = {name: os.environ.get(name) for name in changes}
    for name, value in changes.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    return previous


def restore(previous: dict[str, str | None]) -> None:
    for name, value in previous.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


class PythonChildWithoutTempHome(RuntimeError):
    """A test started a Python child whose explicit env has no temp HOME (#5090)."""


#: The wrapped ``Popen.__init__`` and the allowed roots, while a guard is on.
_GUARD: dict[str, object] = {}
#: Every refusal of the guard, for the session that owns it to report.
_REFUSED: list[str] = []


def _program(arguments: dict) -> str:
    """The program a ``Popen`` call runs, as text; "" when there is none."""
    program = arguments.get("executable")
    if program is None:
        args = arguments.get("args")
        if isinstance(args, (str, bytes, os.PathLike)):
            program = args
        elif args:
            program = args[0]
        else:
            return ""
    text = os.fsdecode(program)
    if arguments.get("shell"):
        words = text.split()
        text = words[0] if words else ""
    return text


def _is_python(program: str) -> bool:
    if not program:
        return False
    name = os.path.basename(program).lower().removesuffix(".exe")
    if name.startswith(("python", "pypy")):
        return True
    return os.path.realpath(program) == os.path.realpath(sys.executable)


def child_home_problem(env, roots: list[str]) -> str | None:
    """Why ``env`` leaves a Python child able to find the real home, or None."""
    home = env.get("HOME")
    if home is None:
        home = env.get(b"HOME")
    if not home:
        return "HOME is missing"
    home = os.fsdecode(home)
    if not any(_within(os.path.realpath(home), root) for root in roots):
        return f"HOME {home} is not a temp folder of this pytest run"
    return None


def guard_python_children(basetemp: Path) -> bool:
    """Refuse, before it starts, a Python child given an explicit ``env``
    whose ``HOME`` is missing or outside this run's temp folders (#5090).

    The allowed roots are the run's base temp folder and the home this
    process runs under once isolated, which ``home_gap`` passed: a nested
    run's stand-in home lies under the outer run's temp folder. False, and
    nothing changed, off POSIX (#5089) or when a guard is already on."""
    if sys.platform == "win32" or _GUARD:
        return False
    roots = [os.path.realpath(basetemp)]
    if home_gap() is None:
        roots.append(os.path.realpath(os.environ["HOME"]))
    original = subprocess.Popen.__init__
    signature = inspect.signature(original)

    @functools.wraps(original)
    def __init__(self, *args, **kwargs):
        arguments = signature.bind(self, *args, **kwargs).arguments
        env = arguments.get("env")
        if env is not None:
            program = _program(arguments)
            problem = child_home_problem(env, roots) if _is_python(program) else None
            if problem:
                test = os.environ.get("PYTEST_CURRENT_TEST", "collection").rsplit(" ", 1)[0]
                message = (
                    f"#5090: {test} starts a Python child ({program}) whose env has "
                    f"no temp HOME: {problem}. Build the env from os.environ, or set "
                    "HOME to a folder under tmp_path, so the child cannot reach the "
                    "real home's alerts log (#4948)."
                )
                _REFUSED.append(message)
                raise PythonChildWithoutTempHome(message)
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = __init__
    _GUARD.update(original=original, roots=roots)
    return True


def unguard_python_children() -> None:
    original = _GUARD.pop("original", None)
    if original is not None:
        subprocess.Popen.__init__ = original
    _GUARD.clear()


def watch_children(config) -> None:
    """``pytest_sessionstart``'s part, once the isolation is in place: arm the
    Python-child guard and note where the patch-failure record stands now."""
    folder = os.environ.get(ALERT_DIR_ENV)
    path = Path(folder) / PATCH_FAILURES if folder else None
    offset = path.stat().st_size if path is not None and path.is_file() else 0
    config._alert_patch_failures = (path, offset)
    config._python_child_guard = guard_python_children(config._tmp_path_factory.getbasetemp())


def fail_session_on_children(session) -> None:
    """``pytest_sessionfinish``'s part: name every refused Python child and
    every child whose alert module went unpatched during this session, and
    fail it, even where the test swallowed the refusal."""
    config = session.config
    lines = []
    if getattr(config, "_python_child_guard", False):
        lines.extend("refused: " + message for message in _REFUSED)
        _REFUSED.clear()
        unguard_python_children()
    path, offset = getattr(config, "_alert_patch_failures", (None, 0))
    if path is not None and path.is_file():
        with path.open("rb") as handle:
            handle.seek(offset)
            recorded = handle.read().decode("utf-8", "replace")
        lines.extend(
            "the alert module was not patched: " + line
            for line in recorded.splitlines() if line.strip()
        )
    if not lines:
        return
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line("")
        reporter.write_line(HEADLINE)
        for line in lines:
            reporter.write_line("  " + line)
    session.exitstatus = 1
