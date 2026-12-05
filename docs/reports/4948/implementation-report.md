# Implementation report: #4948, pytest runs send no operator alert and write no real alerts log

## Cause

`tests/conftest.py` patched the alert module only inside the pytest process. A child Python process inherited the real home and AWS setup, so its alerts mailed the operator and appended to the real `alerts.jsonl`; modules that bind `alert_operator` by name (see #4898) wrote the real log in process too. The full list of paths is the R1 list posted on #4948.

## Change

- `tests/alert_isolation.py`, called first in `pytest_sessionstart`, before collection: `HOME` becomes a stand-in home (one symlink per entry of the real home except `.aws`; its `.assemblyzero` mirrors the real one except `alerts.jsonl` and `alert.json`, and holds a stand-in `alert.json` naming `tests@example.invalid`); every `AWS_` variable is removed, the credentials and config files point at missing paths and instance metadata is off; `tests/alert_isolation_site` goes first on `PYTHONPATH`. Restored at the end of `pytest_sessionfinish`.
- `tests/alert_isolation_site/sitecustomize.py`: stdlib only, never raises, runs the sitecustomize it shadows. When a child imports `assemblyzero.core.alert` it replaces `_ses_client` with a stand-in that records each email and sends nothing, and `_state_dir` so it never resolves to the real home's `.assemblyzero`.
- In process: the existing fixtures are unchanged; the stand-in home sends the log append of a name-bound call to the stand-in.
- `-I`, `-E` and `-S` children and the system interpreter skip the sitecustomize; the stand-in home and the AWS variables stop the send and the write.
- git, gh, poetry, ssh and gpg read the same files through the symlinks; the home-state guard's paths are computed after the switch and reach the same real files.
- `assemblyzero/core/alert.py` is unchanged. Not covered: Windows (`Path.home()` reads `USERPROFILE`), and a child given an environment built from nothing, without `HOME` or `PYTHONPATH`.

## Full suite (R2)

SUITE_PENDING
