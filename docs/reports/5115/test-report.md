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

## Full suite on the final head

`poetry run pytest` in `AssemblyZero-5115` at head `642f6be4` exited 0: 18404 passed, 0 failed, 66 skipped, 107 deselected by the project's default options, 6 xfailed, in 11 minutes 45 seconds.

`poetry run ruff check .` reports no finding on a changed file that `main` does not already have. `tests/unit/test_new_repo_safety.py` has 11 findings and `tests/unit/test_gpg_wait_has_no_timeout.py` has 2, the same counts as on `main`.

## Independent review

A second agent read `git diff origin/main` cold, file by file, at head `9a27af93`, and answered these questions from the code.

- **a. Did `_ask_passphrase` or `_run_gpg` change beyond the box text?** Not in the builder's commits: no hunk touched `_assuan`, `_ask_passphrase` or `_run_gpg`. The passphrase still comes back as hex in this process and goes to gpg on its own pipe (`--passphrase-fd`), never argv, the environment or a file. The review made one change to `_ask_passphrase`: the `gpg-connect-agent` call now uses `encoding="utf-8", errors="replace"` instead of `text=True` (see b).
- **b. Can a labels file break the Assuan line?** No line break and no second command: `_is_label_text` admits only `str.isprintable()` text, which excludes every control character, U+2028, U+2029, NEL and format characters (`tools/_pat_session.py`, `_is_label_text`). `num` must be `type(...) is int` in 1 to 999, so a JSON `true` is refused, and `created` is ten ASCII characters naming a real day. Names never reach the line. `_assuan` then escapes `%`, `+`, spaces and control characters. One finding: printable non-ASCII text went out in the locale's encoding (`text=True`), so under a Windows code page a label was sent as bytes pinentry misreads, or raised `UnicodeEncodeError`. **Fixed**: the call pins UTF-8. The test is in `test_a_non_ascii_label_reaches_the_box_whole_and_stderr_as_escapes`, and the refused-file list gains U+2029, NEL, U+200B, U+FEFF and non-ASCII hyphens in a date. With the caps, the number, label and date add at most about 350 bytes to the line, under Assuan's 1000-byte limit.
- **c. Is the file read safely?** Yes. `_read_labels_bytes` opens with `O_NONBLOCK`, checks `S_ISREG` and the size on the open descriptor before reading, and reads at most 64 KiB + 1 bytes. A FIFO, a device or a directory is turned away unread. Every refusal names a fixed phrase, never the file's text.
- **d. Can a test read the real labels file?** No. The autouse fixture `_secret_labels_never_from_home` in `tests/conftest.py` points `DEFAULT_LABELS_PATH` at a missing file in one session-wide empty directory. The two child-process tests set the path in the child. Its cost to every other test is one `monkeypatch.setattr` and its undo, plus one import of `_pat_session` per run. Three tests call `monkeypatch.undo()` mid-test, and none of them opens a session.
- **e. Did stripping change a verdict in `verify_encrypted_secret.py`?** Yes. `check_pem`'s size range and `check_text`'s non-empty check measured the raw text: a 1500-character PEM with its newline fell to 1499 and failed, and a one-newline text secret became empty. `check_pat` already strips, so it was unaffected. **Fixed**: `gpg_secret_session` gains a keyword-only `strip` flag, `True` by default, and the script passes `strip=False`. The tests are `test_decrypt_hands_the_checks_the_text_as_gpg_wrote_it` and `test_main_gives_the_verdict_it_gave_on_the_raw_text`.
- **f. Was an existing test weakened?** No. No test was deleted, skipped or deselected. `test_t2` now asserts `timeout=None` on both calls instead of one. The unused `_fake_gpg` helper went with the old path.
- **g. Can a real-gpg test raise a pinentry box?** No. `TestRealGpg` replaces `_ask_passphrase` with the `_Box` stand-in, so no `GET_PASSPHRASE` is sent, and gpg runs with `--batch --pinentry-mode loopback`. The `pinentry_marker` fixture also gives gpg-agent a stand-in pinentry in a throwaway home. `TestGpgHomeLength` only starts and stops gpg-agent.
- **h. Does every new failure path pass the fail-open audit honestly?** Not quite. The four refusal handlers in `_worksheet_entry` returned through `_labels_failed`, which the audit counts as an error return only because its name holds "fail". It printed a line and returned the same `None` as "no entry". **Fixed**: `_labels_failed` now calls `alert_operator` with the path and the fixed reason, never the file's text. The test is in `test_a_refused_file_gives_no_entry_and_prints_none_of_it`, and `test_an_absent_file_or_a_missing_entry_alerts_nobody` covers the quiet cases. The audit, its tests and its baseline are untouched, and `audit_loud_failure.py --check` passes.

Also fixed: standard 0017 said "Times out after `GPG_TIMEOUT_S=180`". It now says the wait has no limit, and `test_t3_standard_0017_states_no_time_limit` holds it.
