# Implementation report: #5090, a pytest child without the alert isolation cannot reach the real alerts log

## Cause

The isolation of #4948 works through the environment, and three children slipped past it:

- A Python child started with an explicit `env=` that leaves `HOME` out. `Path.home()` then reads the password database and finds the real home, so such a child that reached `assemblyzero.core.alert` would write the real `alerts.jsonl`.
- A nested pytest that inherits the `ASSEMBLYZERO_TEST_ALERT_DIR` marker. `pytest_sessionstart` skipped the install whenever the marker was set and checked nothing else, so a child pytest with `HOME` set back to the recorded real home, the site folder off `PYTHONPATH`, or an AWS credential variable restored ran with no isolation.
- A child whose `sitecustomize` failed to patch the alert module. `_PatchingLoader.exec_module` caught the error and passed, so the child kept the real `_ses_client`, `_toast_runner` and `_state_dir` and nothing said so.

## Change

- `tests/alert_isolation.py`:
  - `gaps()` lists what an inherited marker lacks: `HOME` missing, or the real home (recorded or from the password database) or a folder holding it; `PYTHONPATH` not starting with `tests/alert_isolation_site`; `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` or `AWS_PROFILE` set.
  - `install()` takes `keep_home`: a nested run installing again keeps its own `HOME` when that home passed the check, instead of getting a stand-in linked into the real home. The site folder is put first on `PYTHONPATH` once, with any later copy removed.
  - `guard_python_children()` wraps `subprocess.Popen.__init__`. A Python child (the program's name starts with `python` or `pypy`, or is `sys.executable`) given an explicit `env` whose `HOME` is missing or outside the run's base temp folder and the isolated home is refused before it starts. The `PythonChildWithoutTempHome` error names the test and the missing temp `HOME`, and is recorded.
  - `watch_children()` arms the guard and notes the size of `$ASSEMBLYZERO_TEST_ALERT_DIR/patch-failures.jsonl`. `fail_session_on_children()` names every refusal and every line that file gained during the session, and fails it, even when the test swallowed the refusal.
- `tests/conftest.py`: `pytest_sessionstart` installs the isolation when the marker is absent or `gaps()` finds anything, and stops naming #4948 and the gaps when that install fails. A real session (one with a temp path factory) then calls `watch_children`. `pytest_sessionfinish` calls `fail_session_on_children` before the isolation is restored.
- `tests/alert_isolation_site/sitecustomize.py`: a failed `_patch` goes to `_report_patch_failure`, which adds a line to `patch-failures.jsonl` (pid, argv, error) and writes a line naming #4948 to stderr. The child carries on as it would have without the patch.
- `assemblyzero/core/alert.py` is unchanged.

## Not covered

- Windows: the home is not replaced there, so the `HOME` check and the guard are off (#5089).
- A Python child started by a non-Python program (a shell script, `poetry run`) with an explicit env, a child started through `os.exec*` or `os.posix_spawn`, and a refused child's own children are not checked by the guard.
- A failed patch is recorded only when the child's environment carries `ASSEMBLYZERO_TEST_ALERT_DIR`; without it, the stderr line is the only report.
