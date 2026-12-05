# Implementation report: #4948, pytest runs send no operator alert and write no real alerts log

## Cause

`tests/conftest.py` patched the alert module only inside the pytest process. A child Python process inherited the real home and AWS setup, so its alerts mailed the operator and appended to the real `alerts.jsonl`; modules that bind `alert_operator` by name (see #4898) wrote the real log in process too. The full list of paths is the R1 list posted on #4948.

## Change

- `tests/alert_isolation.py`, called first in `pytest_sessionstart`, before collection: `HOME` becomes a stand-in home (one symlink per entry of the real home except `.aws`; its `.assemblyzero` mirrors the real one except `alerts.jsonl` and `alert.json`, and holds a stand-in `alert.json` naming `tests@example.invalid`); every `AWS_` variable is removed, the credentials and config files point at missing paths and instance metadata is off; `tests/alert_isolation_site` goes first on `PYTHONPATH`. Restored at the end of `pytest_sessionfinish`.
- Installed once per process tree: `pytest_sessionstart` installs only when `ASSEMBLYZERO_TEST_ALERT_DIR` is not already set, by this process or by the pytest run that started it. A second call with a stand-in session (`tests/unit/test_drive_root_guard.py`) neither fails nor re-installs nor removes it, and a nested pytest child that sets its own `HOME` (`tests/unit/test_home_state_guard.py`, `tests/unit/test_speedrun_and_isolation_4286.py`) keeps that home instead of a new stand-in linked into the real one. A first install that fails raises a `RuntimeError` naming #4948, and the run stops with INTERNALERROR, exit 3, before any test runs.
- `tests/alert_isolation_site/sitecustomize.py`: stdlib only, never raises, runs the sitecustomize it shadows. When a child imports `assemblyzero.core.alert` it replaces `_ses_client` with a stand-in that records each email and sends nothing, and `_state_dir` so it never resolves to the real home's `.assemblyzero`.
- In process: the existing fixtures are unchanged; the stand-in home sends the log append of a name-bound call to the stand-in.
- `-I`, `-E` and `-S` children and the system interpreter skip the sitecustomize; the stand-in home and the AWS variables stop the send and the write.
- git, gh, poetry, ssh and gpg read the same files through the symlinks; the home-state guard's paths are computed after the switch and reach the same real files.
- `assemblyzero/core/alert.py` is unchanged. Not covered: Windows (`Path.home()` reads `USERPROFILE`), and a child given an environment built from nothing, without `HOME` or `PYTHONPATH`.

## Full suite (R2)

One full unit suite on branch head 4f776639, 2026-12-05 00:48 to 01:00 CST, `full-suite-2.txt` (rootdir `/home/mcwiz/Projects/AssemblyZero-4948`): 18131 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 39 warnings in 721.84s. The log holds no home-state guard failure and no drive-root guard failure.

| Real file (Ubuntu) | Before, 00:47 CST | After, 01:00 CST |
|---|---|---|
| `/home/mcwiz/.assemblyzero/alerts.jsonl` | 8605 lines, 3935022 bytes, SHA-256 `6e2edfa4bd2ddf98e17a683a9cb2ce3a96ef07ae330cce6652a61abab2529be1` | 8605 lines, 3935022 bytes, SHA-256 `6e2edfa4bd2ddf98e17a683a9cb2ce3a96ef07ae330cce6652a61abab2529be1` |
| `/home/mcwiz/.assemblyzero/telemetry-buffer/2026-11-11.jsonl` | 237201 bytes, SHA-256 `1e12cd1f0161ce4886ff39cef335a8dbc5b9a0f46bc07e1b0dec77ff0e8d6104` | 237201 bytes, SHA-256 `1e12cd1f0161ce4886ff39cef335a8dbc5b9a0f46bc07e1b0dec77ff0e8d6104` |
| `/home/mcwiz/.claude/assemblyzero/hourglass/history.json` | 191598 bytes, SHA-256 `7881620a667d40c6e5c053b27d10581f777f5f135163fe637379fee9b693c9ef` | 191598 bytes, SHA-256 `7881620a667d40c6e5c053b27d10581f777f5f135163fe637379fee9b693c9ef` |
| `/home/mcwiz/.assemblyzero/workflow_state/testing-1.json` | 2 bytes, SHA-256 `44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a` | 2 bytes, SHA-256 `44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a` |

Every figure is identical, and the three home files kept their modification times (00:29:17 and 00:29:18 CST): the real alerts log took no new line. The bytes in the three home files are from two earlier runs on this branch, before the mend: the targeted run whose log finished at 00:17:50 (`tests-after-fix-targeted.txt`) and the first full suite (`full-suite.txt`). Each added 3 bytes to each of the first two files, and the targeted run created the third. Whether to remove them is #5091's question for the operator; no agent has changed them.

## Follow-ups

- #5089: Windows pytest runs keep the real home (departure 4).
- #5090: a pytest child whose environment lacks the isolation, built from nothing or under an inherited `ASSEMBLYZERO_TEST_ALERT_DIR` marker.
- #5091: Operator ruling required, whether the bytes two 2026-12-05 test runs added to three home files are to be removed.
- Left open: see #4898 (departure 5).
