# Implementation report: #5094, the alert importers are checked under the stdlib python

## Gap

#5022 tested `tools/_gate.py` and four tools under `/usr/bin/python3`. Every other file under `tools/` that imports `assemblyzero.core.alert` (109 in all, counting two packages) was unchecked, so a stdlib-run tool could break the way `_gate.py` did with no test seeing it.

## Change

One new test file, `tests/unit/test_alert_importers_stdlib_5094.py`. No production code changed.

* R1: the set is built at run time from the issue's search (every file under `tools/`, recursively, holding either phrase); a cross-check runs `grep -rlF` and requires equal counts. A new importer joins the set with no edit.
* R2: each file is imported by a child of the real `/usr/bin/python3 -I -B` with its own `HOME`, `PATH` of `/usr/bin:/bin`, the repository and `tools/` first on `sys.path`, and no virtual environment. The child reports the modules the import loaded in load order; the first one that is not stdlib and not a file of this repository, or the missing module an import stopped on, is the file's verdict. The test skips with a named reason where `/usr/bin/python3` is absent.
* R3: `POETRY_ONLY` declares the 38 tools that need the poetry environment (langgraph, orjson, requests, cryptography), each with its reason. The test fails naming any other non-clean file, and any declared file that no longer exists.
* R4: each child has its own `HOME` and `boto3` made unimportable, so no SES client exists; the real `~/.assemblyzero/alerts.jsonl` is fingerprinted (lines, bytes, SHA-256) before and after.

The other 71 files are clean under the stdlib interpreter.

## Version

Test only; the version stays 0.1.0.
