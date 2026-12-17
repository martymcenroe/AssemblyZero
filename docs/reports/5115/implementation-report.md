# Implementation Report: #5115

Issue: martymcenroe/AssemblyZero#5115. The passphrase box gives the master worksheet number from `labels.json`, and `verify_encrypted_secret.py` decrypts through the same helper.

## R1: `tools/_pat_session.py`

- `DEFAULT_LABELS_PATH = Path.home() / ".secrets" / "labels.json"`, looked up at call time.
- `_read_labels_bytes`: opens with `O_NONBLOCK | O_NOCTTY` (and `O_BINARY` on Windows), then `fstat`s the open descriptor. It refuses anything that is not a regular file, and anything over `LABELS_MAX_BYTES` (64 KiB), both by size and by reading at most one byte past the limit.
- `_read_labels`: strict UTF-8 and JSON. A name given twice and NaN or Infinity are refused through the `json` hooks. The top level must be an object. Each name is printable text of 1 to 255 characters. Each entry has exactly `num`, `label` and `created`, where `num` is an `int` (not a `bool`) from 1 to 999, `label` is `str.isprintable()` text of 1 to 80 characters that is not blank, and `created` is a real `YYYY-MM-DD` date in ASCII digits. One bad entry refuses the whole file.
- `_worksheet_entry(path)`: matches on `path.name`. An absent file, or one with no entry for this name, gives None silently. Every other refusal gives None through `_labels_failed`, which prints one stderr line naming a fixed reason and none of the file's text.
- Output with an entry:
  - The box text starts with `#NN <label>`, and `Created <YYYY-MM-DD>.` follows the file line.
  - The banner gets the line `  worksheet: #NN <label>. Created <date>.`
  - After a decrypt succeeds, `_announce_unlocked` prints `Unlocked #NN <label>: <secret name>. Created <date>. OK.` to stderr in all four sessions, before the value is yielded.
  - The stderr lines stay ASCII: a non-ASCII label is printed there with `\x`/`\u` escapes. The box gets the label unchanged.
- The labels file is read once per session, not on every try.
- The passphrase path is unchanged. `_ask_passphrase` and `_run_gpg` keep their argument lists, their pipe and their outputs. The label reaches gpg-agent only inside the box text, which still goes through `_assuan`.

### How the fallback passes the fail-open audit

Every new `except` in `_worksheet_entry` returns `_labels_failed(...)`. The audit accepts a call whose name contains "fail", and here the name is accurate: the function prints a stderr line naming the reason before the box falls back. None of the handlers is broad (`_LabelsRejected`, `UnicodeDecodeError`, `ValueError`/`RecursionError`, `OSError`). The new `except` in `verify_encrypted_secret._decrypt` calls `sys.exit(2)`.

## R2: `tools/verify_encrypted_secret.py`

- `_decrypt(path)` stays the seam its tests replace. It opens `_pat_session.gpg_secret_session(path, secret_name(path), VERIFY_REASON)`. On `OSError` or `RuntimeError`, which includes Cancel, a missing pinentry, a gpg-agent timeout and five failed tries, it prints `ERROR: gpg decrypt failed: <helper message>` and exits 2.
- The `subprocess` import and the bare `gpg --quiet --decrypt` are gone. `GPG_TIMEOUT_S` now refers to `_pat_session.GPG_TIMEOUT_S`, which is None.
- `secret_name` uses the three known file names, and `encrypted secret <file name>` for any other file.
- Change in behaviour: the reported counts are of the value as the sessions yield it, with surrounding whitespace stripped. A wrong passphrase now retries up to five times, as in every session.

## Tests

- New: `tests/unit/test_pat_session_worksheet_labels.py` and `tests/unit/test_verify_encrypted_secret_named_box.py`.
- `tests/conftest.py` gained the autouse fixture `_secret_labels_never_from_home`, which points `DEFAULT_LABELS_PATH` at a missing file under the run's temporary directory.
- The child-process scripts in `tests/unit/test_pat_session_terminal.py` and `tests/unit/test_new_repo_safety.py` set the path from `argv[2]`, a path under `tmp_path`.
- `test_gpg_wait_has_no_timeout.py` t2 was rewritten for the new path.

## Surfaces a secret or the label text touches after this change

| Surface | Passphrase / plaintext | Label text (`#NN`, label, created) |
|---|---|---|
| File on disk | Unchanged: the passphrase is never written and plaintext never written. | Read from `~/.secrets/labels.json` and never written. |
| argv | Unchanged: never. gpg's argv holds only flags and the path. | Never in argv. |
| Environment | Unchanged: never. | Never. |
| Clipboard | Never touched. | Never touched. |
| Shell history | Nothing is typed into a shell. | Nothing is typed into a shell. |
| gpg-agent cache | Cache id `X`, so nothing is cached (unchanged). | Sent to gpg-agent on `gpg-connect-agent`'s stdin as part of the `GET_PASSPHRASE` description, Assuan-escaped, and shown by pinentry. |
| Process memory | Unchanged: the hex answer and passphrase bytes stay in this process, and the value lives in the `with` scope. | Held in the session's `entry` for the life of the session. |
| Terminal output | Never printed. The new `Unlocked` line names only the paper and the secret. | Printed to stderr in the banner and the `Unlocked` line, as ASCII. A refused file prints a fixed reason and the labels path only. |

## Places that start gpg or a pinentry without the helper ("check all")

The search used fixed strings over `tools/` and `assemblyzero/`, and each hit was then read. None of these was changed.

- `tools/store_pr_sentinel_app_key.py` `_encrypt` (around line 297): `gpg --batch --pinentry-mode ask --symmetric`. This is gpg's own pinentry for a new passphrase. It is an encrypt, not a decrypt, so it gets no named box and no worksheet number. Its check-decrypt goes through `pr_sentinel_app_session`.
- `tools/verify_gpg_agent_ttl.py`: runs only `gpgconf` (`--list-dirs`, `--list-options`). It neither decrypts nor opens a pinentry.
- No other subprocess start of `gpg`, `gpg-connect-agent` or a pinentry exists under `tools/` or `assemblyzero/`. Every other mention of gpg is in docstrings, or goes through the `_pat_session` sessions.
