# Implementation report: batch D29 (#2947, #2966, #2967, #2956, #2972)

Lead issue: #2947. Built on origin/main `611da5c9`.

## #2947: the harvest probe's interpreter

- Requirement (1), the interpreter: `probe_harvest` now runs the script as
  `[sys.executable, script_path]` (`assemblyzero/workflows/janitor/probes/harvest.py`).
  `sys.executable` is the interpreter running the janitor, the project's own
  Poetry environment under `poetry run`. A named absolute path (the issue's
  `bootstrap.sh` example) was not chosen: it would pin one machine's layout
  into the code, and on this Ubuntu root the interpreter that runs the probe
  is by construction the project's. The docstring says so in one clause.
- Requirement (2), the return code: already met at the tip.
  `harvest.py` `if result.returncode != 0:` logs, prints an ERROR line,
  alerts and raises `RuntimeError`; the timeout and generic-exception paths
  also alert and raise. Nothing built; guard test (c) keeps it.
