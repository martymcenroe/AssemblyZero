# Implementation report: #5093, a refused gate confirmation exits 2 under the stdlib python

## Cause

Under `/usr/bin/python3`, `boto3` is not installed. On a refusal `tools/_gate.py` called `alert.alert_operator(...)`; its email step failed with `No module named 'boto3'` and `alert_operator`, after writing its stderr line and its log record, raised `AlertDeliveryError`. The raise went past `sys.exit(EXIT_REFUSED)`, so the tool stopped with exit 1 and a traceback instead of exit 2.

## Fix

`tools/_gate.py` catches `alert.AlertDeliveryError` around the alert call, prints one more stderr line saying the refusal alert was NOT DELIVERED in full (with the error), and exits with `EXIT_REFUSED`. `assemblyzero/core/alert.py` is not changed: it still names the undelivered step on stderr (`NOT DELIVERED ... boto3`) and writes its record to the alerts log before raising, and nothing falls back silently. The handler exits, so it is not a fail-open.

## Version

No distributable package behaviour changed beyond a tool's exit code on a path that failed before; the version stays 0.1.0.
