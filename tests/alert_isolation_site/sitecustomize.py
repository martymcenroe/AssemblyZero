# ruff: noqa: BLE001, S110 -- start-up code that must never raise in a child (#4948)
"""Test-only sitecustomize for the child Python processes of a pytest run (#4948).

``tests/alert_isolation.py`` puts this folder first on ``PYTHONPATH`` for the
whole run, so every child Python process that honours ``PYTHONPATH`` loads
this file at start-up. A child never loads ``conftest.py``, so before #4948 a
failure path it reached mailed the operator through SES and appended to the
real ``~/.assemblyzero/alerts.jsonl``.

When the child imports ``assemblyzero.core.alert`` (never before: this file
imports nothing from assemblyzero), the module is patched:

* ``_ses_client`` returns a stand-in client that sends nothing: each email
  asked of it adds one line to ``$ASSEMBLYZERO_TEST_ALERT_DIR/ses-stand-in.jsonl``
  and the child carries on as it did when the real mail went out;
  ``_toast_runner`` records the attempt and raises;
* ``_state_dir`` keeps whatever it resolves to, except the real home's
  ``.assemblyzero`` (``$ASSEMBLYZERO_TEST_REAL_HOME``, else the password
  database), which becomes ``$ASSEMBLYZERO_TEST_ALERT_DIR``.

Stdlib only, and it never raises: a child under the system interpreter, which
cannot import assemblyzero, starts as before. A child that skips this file
(``-I``, ``-E``, ``-S``) is covered by the environment ``alert_isolation``
sets. The next ``sitecustomize`` on the path, if any, still runs.

A patch that fails leaves the child with the real alert module and carries
on as the child would have without this file, but never silently (#5090): it
says so on stderr, naming #4948, and adds a line to
``$ASSEMBLYZERO_TEST_ALERT_DIR/patch-failures.jsonl``, which fails the pytest
session watching that folder.
"""

import os
import sys

_TARGET = "assemblyzero.core.alert"
_ALERT_DIR_ENV = "ASSEMBLYZERO_TEST_ALERT_DIR"
_REAL_HOME_ENV = "ASSEMBLYZERO_TEST_REAL_HOME"
_PATCH_FAILURES = "patch-failures.jsonl"  # tests/alert_isolation.PATCH_FAILURES
_HERE = os.path.dirname(os.path.abspath(__file__))


class SesBlockedUnderPytest(RuntimeError):
    """A child process of a pytest run asked for the real SES client."""


def _append(name, record):
    """Add ``record`` as one JSON line to ``name`` in the alert folder; True
    when it was written."""
    folder = os.environ.get(_ALERT_DIR_ENV)
    if not folder:
        return False
    try:
        import json

        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name), "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    except Exception:
        return False
    return True


def _record(kind):
    _append("ses-stand-in.jsonl", {"blocked": kind, "pid": os.getpid(), "argv": sys.argv[:3]})


def _report_patch_failure(exc):
    """Make a failed patch visible to the pytest session (#5090)."""
    error = f"{type(exc).__name__}: {exc}"
    recorded = _append(_PATCH_FAILURES, {"pid": os.getpid(), "argv": sys.argv[:3], "error": error})
    unrecorded = "" if recorded else "; it could not be recorded for the pytest session"
    try:
        sys.stderr.write(
            f"#4948: the alert isolation could not patch {_TARGET} in this child "
            f"(pid {os.getpid()}, {sys.argv[:3]!r}), which keeps the real alert "
            f"module: {error}{unrecorded}\n"
        )
    except Exception:
        pass  # no stderr left to write to; the record above is the report


class _StandInSesClient:
    """Takes the email the real SES client would have sent, and keeps only a
    line saying one was asked for: the child carries on as if it was sent."""

    def send_email(self, **_kwargs):
        _record("ses")
        return {"MessageId": "pytest-stand-in-4948"}


def _blocked_ses_client(*_args, **_kwargs):
    return _StandInSesClient()


def _blocked_toast_runner(*_args, **_kwargs):
    _record("toast")
    raise SesBlockedUnderPytest("the toast is blocked in a child process of a pytest run (#4948)")


def _real_state_dirs():
    homes = [os.environ.get(_REAL_HOME_ENV, "")]
    try:
        import pwd

        homes.append(pwd.getpwuid(os.getuid()).pw_dir)
    except Exception:
        pass
    return {os.path.realpath(os.path.join(home, ".assemblyzero")) for home in homes if home}


def _patch(module):
    _blocked_ses_client.pytest_alert_stub = True
    _blocked_toast_runner.pytest_alert_stub = True
    module._ses_client = _blocked_ses_client
    module._toast_runner = _blocked_toast_runner
    original = module._state_dir
    redirect = os.environ.get(_ALERT_DIR_ENV)
    real = _real_state_dirs()

    def _state_dir():
        found = original()
        if redirect and os.path.realpath(str(found)) in real:
            return type(found)(redirect)
        return found

    _state_dir.pytest_alert_stub = True
    module._state_dir = _state_dir


class _PatchingLoader:
    """The alert module's own loader, patching the module once it has run."""

    def __init__(self, loader):
        self._loader = loader

    def create_module(self, spec):
        create = getattr(self._loader, "create_module", None)
        return create(spec) if create is not None else None

    def exec_module(self, module):
        self._loader.exec_module(module)
        try:
            _patch(module)
        except Exception as exc:
            _report_patch_failure(exc)

    def __getattr__(self, name):
        return getattr(self._loader, name)


class _PatchOnImport:
    """Finds ``assemblyzero.core.alert`` as the other finders do, and wraps its loader."""

    def find_spec(self, fullname, path=None, target=None):
        if fullname != _TARGET:
            return None
        for finder in sys.meta_path:
            if finder is self:
                continue
            find_spec = getattr(finder, "find_spec", None)
            if find_spec is None:
                continue
            try:
                spec = find_spec(fullname, path, target)
            except Exception:
                return None
            if spec is not None:
                if spec.loader is not None and hasattr(spec.loader, "exec_module"):
                    spec.loader = _PatchingLoader(spec.loader)
                return spec
        return None

    def invalidate_caches(self):
        pass


def _chain_next_sitecustomize():
    """Run the ``sitecustomize`` this file shadows, as ``site`` would have."""
    try:
        import importlib.machinery
        import importlib.util

        rest = [p for p in sys.path if os.path.abspath(p or os.curdir) != _HERE]
        spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
        if spec is None or spec.loader is None:
            return
        if os.path.dirname(os.path.abspath(spec.origin or "")) == _HERE:
            return
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:
        try:
            sys.stderr.write(
                "Error in sitecustomize; set PYTHONVERBOSE for traceback:\n"
                f"{type(exc).__name__}: {exc}\n"
            )
        except Exception:
            pass


try:
    if not any(type(finder).__name__ == "_PatchOnImport" for finder in sys.meta_path):
        sys.meta_path.insert(0, _PatchOnImport())
except Exception:
    pass
_chain_next_sitecustomize()
