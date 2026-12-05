# Implementation report: #5022, tools/_gate.py loads under the stdlib /usr/bin/python3

## Cause

Commit 8f64a99e (#4847, see #4637) made `tools/_gate.py` import `assemblyzero.core.alert`. `alert` and the one module it imports, `operator_notify`, are stdlib only, but importing any module of `assemblyzero.core` first ran the package's `__init__.py`, which imported `audit`, `config`, `gemini_client`, `state` and `workspace_context` to re-export eighteen names. `gemini_client` imports `assemblyzero.telemetry`, whose `store.py` imports `orjson`. The system interpreter `/usr/bin/python3` has no `orjson`, so `from _gate import require_confirmation` failed there with `ModuleNotFoundError`, and so did every tool that imports the gate.

## Fix

FIX_PENDING

## Other tools

OTHERS_PENDING

## Version

VERSION_PENDING

## Full suite

SUITE_PENDING
