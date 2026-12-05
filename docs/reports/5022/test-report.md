# Test report: #5022, tools/_gate.py loads under the stdlib /usr/bin/python3

Logs are in `data/scratch-2026-12-05-p0-5022/` of the primary checkout. Around every pytest run the real `~/.assemblyzero/alerts.jsonl` was measured by `wc -l`, `wc -c` and `sha256sum` only, recorded in `alerts-figures.txt`.

New file: `tests/unit/test_gate_stdlib_python_5022.py`. Each test starts the real `/usr/bin/python3 -I -B` (Python 3.14.4 on this host) with its own `HOME`, a `PATH` of `/usr/bin:/bin` and no project virtual environment on `sys.path`, which the child reports and the test checks. Where `/usr/bin/python3` does not exist, every test in the file is skipped with the reason `SKIPPED_NO_SYSTEM_PYTHON`.

## Before the fix, `red-run-origin-main.txt`

6 failed, 0 passed, against origin/main 0dbbda55 with only the new test added. Each child stopped at its import with `ModuleNotFoundError: No module named 'orjson'`, raised from `assemblyzero/telemetry/store.py` line 17. The real log was unchanged.

## After the fix

AFTER_PENDING

## Full suite

SUITE_PENDING
