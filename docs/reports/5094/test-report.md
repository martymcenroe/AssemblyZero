# Test report: #5094

## New test

`tests/unit/test_alert_importers_stdlib_5094.py`: two tests.

* `test_the_set_is_built_from_the_search_not_a_list`: the run-time set holds at least the 109 files #5094 counted, includes `tools/_gate.py` and a package module, and its count equals `grep -rlF` over `tools`.
* `test_every_alert_importer_loads_under_the_stdlib_interpreter`: imports each of the files in a child of the real `/usr/bin/python3 -I -B`; 71 are clean, 38 are on the declared poetry-only list with reasons; the real alerts log fingerprint is unchanged.

Both pass: 2 passed.

## Proof it fails fast

With a temporary `tools/zz_probe_5094.py` (imports `orjson` and the alert module) added, the second test failed naming `tools/zz_probe_5094.py: import stopped: ModuleNotFoundError: No module named 'orjson'`. The probe was then removed.

## Regression test of #5093

With the fix in `tools/_gate.py` taken out, `tests/unit/test_gate_stdlib_no_boto3_5093.py` failed (1 failed); with it restored the tree was clean.

## Full suite and ruff

`poetry run pytest`: 18498 passed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings in 655.94s (0:10:55), exit code 0.

`poetry run ruff check tests/unit/test_alert_importers_stdlib_5094.py`: all checks passed.
