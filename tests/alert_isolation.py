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
"""

from __future__ import annotations

import json
import os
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


def real_home() -> Path:
    """The operator's home, as the outermost pytest run found it."""
    recorded = os.environ.get(REAL_HOME_ENV)
    return Path(recorded) if recorded else Path.home()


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


def install(root: Path) -> dict[str, str | None]:
    """Isolate this process and its children; return what to restore."""
    home = real_home()
    changes: dict[str, str | None] = {
        REAL_HOME_ENV: str(home),
        ALERT_DIR_ENV: str(root / "alert-state"),
        "PYTHONPATH": os.pathsep.join(
            p for p in (str(SITE_DIR), os.environ.get("PYTHONPATH", "")) if p
        ),
        "AWS_SHARED_CREDENTIALS_FILE": str(root / "no-aws" / "credentials"),
        "AWS_CONFIG_FILE": str(root / "no-aws" / "config"),
        "AWS_EC2_METADATA_DISABLED": "true",
    }
    for name in os.environ:
        if name.startswith("AWS_") and name not in changes:
            changes[name] = None
    if sys.platform != "win32":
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
