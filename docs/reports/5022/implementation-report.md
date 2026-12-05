# Implementation report: #5022, tools/_gate.py loads under the stdlib /usr/bin/python3

## Cause

Commit 8f64a99e, per PR #4847 and see #4637, made `tools/_gate.py` import `assemblyzero.core.alert`. `alert` and the one module it imports, `operator_notify`, are stdlib only, but importing any module of `assemblyzero.core` first ran the package's `__init__.py`, which imported `audit`, `config`, `gemini_client`, `state` and `workspace_context` to re-export eighteen names. `gemini_client` imports `assemblyzero.telemetry`, whose `store.py` imports `orjson`. The system interpreter `/usr/bin/python3` has no `orjson`, so `from _gate import require_confirmation` failed there with `ModuleNotFoundError`, and so did every tool that imports the gate.

## Fix

The cause is removed where it is: `assemblyzero/core/__init__.py` no longer imports its modules. Its eighteen exported names are unchanged and load on first use through a module `__getattr__` (PEP 562) from a map of each name to its module; the old import lines stay under `if TYPE_CHECKING:` for type checkers. Any other name raises `AttributeError`, so `from assemblyzero.core import alert` goes on to import the submodule alone. An `ImportError` from a module is raised as it is, where the name is first used; nothing falls back. `tools/_gate.py` and `assemblyzero/core/alert.py` are not changed. The gate's import chain under the system interpreter is now `assemblyzero`, `assemblyzero.core`, `alert` and `operator_notify`, all stdlib only.

## Other tools

The four tools that call `require_confirmation`, `tools/batch_deploy_hooks.py`, `tools/batch_cleanup_quality_hooks.py`, `tools/batch_cleanup_security_hooks.py` and `tools/speedrun_reset.py`, also import `assemblyzero.core.alert` at their top, three of them `assemblyzero.core.projects_root` as well, and stopped at the same import. They are mended by the same change, and a test now imports each under the system interpreter. In all, 103 files under `tools/` import the alert module; no file in this repository names a tool that the system interpreter runs, so the other 98 are not checked here.

Found while testing, not changed: under the system interpreter `boto3` is not installed, so on a real refusal `alert_operator` writes its stderr line and its log record, then raises `AlertDeliveryError` for the email step (`No module named 'boto3'`), and the tool stops with exit 1 and a traceback instead of exit 2. The refusal holds and nothing is changed. A probe, `probe-no-boto3-refusal.txt`, showed it: a wrong phrase under `env -i` and `/usr/bin/python3 -I -B`, with a stand-in home, exited 1, printed `ERROR [ALERT] NOT DELIVERED to the operator: email: ModuleNotFoundError: No module named 'boto3'`, and wrote one record to the stand-in alerts log. That is the alert module's designed loud failure, not this issue's cause.

## Version

The package's exported names, and the objects they name, are unchanged; only what importing `assemblyzero.core` loads at once has changed. The version stays 0.1.0, as earlier batches left it.

## Full suite

18138 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 39 warnings, in 1102.18s (0:18:22), exit code 0, with no firing of the home-state guard or the drive-root guard. The real `~/.assemblyzero/alerts.jsonl` was 8605 lines, 3935022 bytes, SHA-256 `6e2edfa4bd2ddf98e17a683a9cb2ce3a96ef07ae330cce6652a61abab2529be1` before and after the run; the test report gives the other three files' figures.

Follow-ups: #5093 for the exit code of a real refusal under the system interpreter, and #5094 for the other tools that import the alert module.
