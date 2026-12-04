# Implementation report: issue 2935, batch D25

A file read says which of its outcomes it had, the batch reader records the paths it drops, and the two project-config handlers name the errors they mean.

Base: origin/main `d98db6a3`. One file changed in `assemblyzero/`: `assemblyzero/utils/codebase_reader.py`. One test file added: `tests/unit/test_codebase_reader_outcome_2935.py`.

## What the issue asked, checked against origin/main

The issue's table of nine returns was written against an older file. On `d98db6a3` the failure paths already raise `CodebaseReadError`, so part of the issue was met before this batch:

- Stat, resolve, symlink-escape and read/decode failures raise (`read_file_with_budget`, the `cannot stat`, `cannot resolve`, `symlink escape` and `cannot read ... as` raises). Tests: `tests/unit/test_codebase_reader_loud_failure.py` lines 69-124.
- `read_files_within_budget` stops on a read failure, since the reader raises. Test: `test_codebase_reader_loud_failure.py` line 137.
- `parse_project_metadata` separates "no metadata file" (`{}`, test line 178) from "a file that would not parse" (raises, tests lines 140-156).
- The caller halts when a selected file with content is missing from the results: `analyze_codebase.py` `_unread_selected` (lines 95-140).

Still standing, and fixed here:

### R1: an outcome on every result

`FileReadResult` gains a required key `outcome`, typed as a `Literal` of five values:

| Outcome | Path in `read_file_with_budget` |
|---|---|
| `read` | text returned, truncated or not, an empty file included |
| `skipped_sensitive` | matches `SENSITIVE_PATTERNS` |
| `missing` | nothing exists at the path |
| `not_a_file` | exists but is not a regular file (a directory) |
| `skipped_binary` | suffix in `BINARY_EXTENSIONS` |

The shared `empty_result` is replaced by a helper, `_no_text(path, outcome)`, so each of the four no-text returns names its own outcome. Content, `truncated` and `token_estimate` stay exactly as before for every path. The key name is `outcome`, as the order asked. The type alias `_ReadOutcome` is private, so `assemblyzero/utils/__init__.py` is unchanged.

### R2: dropped paths are recorded

`read_files_within_budget` still returns only results with outcome `read` and non-empty content, so its list type and contents are unchanged and `analyze_codebase.py` is untouched. It now collects each listed path whose outcome is `missing` or `not_a_file` and, after the loop, logs one WARNING naming every such path with its outcome. Policy skips stay at debug: a sensitive path is still skipped before the read, and a binary path is logged at debug by the reader.

Reversible default, named: a WARNING log, not a new return shape. The caller already halts on a selected file that has content and was not returned, so a log is enough to make a shorter list visible without changing the contract every caller relies on.

### R3: named exceptions in `parse_project_metadata`

Both `except Exception as e:` handlers are narrowed, and both still re-raise `CodebaseReadError` naming the file. Each listed type was reached by a real file in `tmp_path` before it was added:

- `pyproject.toml`: `OSError` (the path is a directory), `tomllib.TOMLDecodeError` (not TOML), `UnicodeDecodeError` (not UTF-8), `AttributeError` (`project = "x"`, `tool = "x"`, `[tool] poetry = "x"`), `TypeError` (`[project] dependencies = 5`).
- `package.json`: `OSError` (the path is a directory), `json.JSONDecodeError` (not JSON), `UnicodeDecodeError` (not UTF-8), `TypeError` (a top level of `5`, `null`, `["name"]` or `"name-only"`). No real file reached `AttributeError`, so it is not listed. A non-object `"dependencies": 5` was already guarded by the `isinstance` check and still parses.

Proof that the shape types are needed: with the handlers narrowed to the three parse types alone, the eight shape tests failed with a bare `AttributeError` or `TypeError` traceback (run log `new-tests-narrow-parse-errors-only.log` in the batch's scratch folder). Adding the two types made them pass.

No `except` was added or removed, so the fail-open baseline keys are unchanged; the two narrowed handlers re-raise and are not findings.

## Found while building, filed

- #4967: the three `_empty_*` helpers in `assemblyzero/utils/metrics_aggregator.py` have no caller.
- #4968: a `package.json` whose top level is an array or a string that names none of its keys still returns `{}`, the same answer as no file.

## Not changed

`assemblyzero/workflows/requirements/nodes/analyze_codebase.py`, `assemblyzero/utils/__init__.py`, `assemblyzero/utils/metrics_aggregator.py`, `tests/fixtures/fail_open_baseline.json`. No version bump (0.1.0).
