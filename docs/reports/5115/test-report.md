# Test Report: #5115

## Command

Run in `AssemblyZero-5115`:

```
poetry run pytest tests/unit/test_pat_session_named_prompt.py tests/unit/tools/test_pat_session.py tests/unit/test_pat_session_terminal.py tests/unit/test_gpg_wait_has_no_timeout.py tests/unit/test_verify_encrypted_secret_no_disclosure.py tests/unit/tools/test_verify_encrypted_secret.py tests/unit/test_pat_session_worksheet_labels.py tests/unit/test_verify_encrypted_secret_named_box.py tests/unit/test_new_repo_safety.py tests/unit/test_fail_open_audit.py -k "not TestRealGpg and not test_the_limit_is_where_real_gpg_agent_stops_starting" -q -p no:cacheprovider
```

Result: 225 passed, 7 deselected, 0 failed.

The 7 deselected tests start a real gpg or gpg-agent in a throwaway home: `TestRealGpg` (6) and `TestGpgHomeLength::test_the_limit_is_where_real_gpg_agent_stops_starting` (1). They were left out because this change's work order forbids starting gpg. The full-suite run covers them.

`ruff check` reports nothing on the changed and new files, apart from findings that `main` already has in `tests/unit/test_new_repo_safety.py` and `tests/unit/test_gpg_wait_has_no_timeout.py`.

## What the new tests prove

The new tests are in `tests/unit/test_pat_session_worksheet_labels.py` and `tests/unit/test_verify_encrypted_secret_named_box.py`.

- **(a) A matching entry.** For all four sessions, `#08 <label>` and `Created <date>.` reach the box text, the banner line and the final `Unlocked ... OK.` line. Each check is an exact-text assertion. Further tests cover:
  - the exact box text with a reason;
  - a three-digit number;
  - `Unlocked` only after gpg succeeds, and never after a failed decrypt;
  - one read of the labels file per session;
  - a non-ASCII label, which reaches the box whole and stderr as escapes.
- **Assuan escaping.** A label with `%`, `+` and two spaces appears as `#08+50%25+off+%2B+two++spaces%0A` in a single `GET_PASSPHRASE` line with no control characters.
- **(b) Refusal, then fallback.** 36 refused files each give no entry. Each prints `Worksheet labels not used:` and no text from the file: a planted marker and the label are asserted absent from stdout and stderr. The refused files cover:
  - labels with a line feed, carriage return, tab, ESC, DEL, NUL, U+2028 or U+202E;
  - a label over 80 characters, an empty label, a blank label, and a label that is not text;
  - `num` of 0, 1000, a bool, a float or text;
  - bad dates: the short form, 30 February, the wrong order, full-width digits, and year 0;
  - an extra key, a missing key, an entry that is not an object, and a top-level list;
  - a name with a line feed;
  - one bad entry among good ones, a name given twice, and NaN;
  - text that is not UTF-8, a byte-order mark, text that is not JSON, and text after the object;
  - nesting too deep, and an oversized file.

  The tests also cover:
  - a directory, a FIFO (refused without blocking), a link to `/dev/null`, a dangling link, and an unreadable file;
  - an absent file and a file with no entry for this name, which fall back silently;
  - exactly 64 KiB, which is still read;
  - for each session, a refused file leaving the box text exactly as it was before.
- **(c) No repository name.** `_pat_session.py`, `verify_encrypted_secret.py` and the new test file name no repository except this public one, and hold no GitHub URL. Every fixture label is invented.
- **R2.**
  - The tool's source imports no `subprocess` and holds no `"gpg"` or `"--decrypt"` constant. `_decrypt` calls `gpg_secret_session`.
  - Every `gpg --decrypt` is directly preceded by a `gpg-connect-agent` `GET_PASSPHRASE`, including on a retry.
  - The passphrase stays off gpg's argv and out of its `input` and `env`.
  - The box gives `#03` and `Created`.
  - Cancel exits 2 before gpg. A missing pinentry exits 2 without a retry. When `main` fails it exits 2 with no verdict.
- **t2** (`test_gpg_wait_has_no_timeout.py`). Both the `gpg-connect-agent` call and the `gpg` call run with `timeout=None` on the new path.

No test reads `~/.secrets`. The root conftest fixture points `DEFAULT_LABELS_PATH` at a missing file under the run's temporary directory. The two child-process tests pass a `tmp_path` labels path to the child.
