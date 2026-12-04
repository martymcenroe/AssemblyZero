# Implementation report: batch D28 (issues 2945, 2946, 2989, 2992)

Built from origin/main `4f8ca334`. The work order was written at `44189374`; the three PRs landed since then touched none of this batch's files, so every site it names was re-read at the tip and is unchanged.

## 2946: one stdlib module list

`validate_completeness.py` held a hand-typed 66-name `_KNOWN_STDLIB_TOPS` beside the derived `_STDLIB_MODULE_NAMES` (`frozenset(sys.stdlib_module_names)`). The literal is deleted, and its one use in `check_import_targets_exist` now skips a module only when `top_level in _STDLIB_MODULE_NAMES and top_level not in first_party_tops`.

The first-party guard is the order's default, and it is reversible. `sys.stdlib_module_names` is far larger than the old 66 names and holds `test`, `types`, `email` and `queue`, so the plain form would make a repo's own package of such a name invisible to the check. The file's other uses of the derived set subtract `first_party_tops` for the same reason, and `first_party_tops` is already computed above the use. The orphaned comment `# Common stdlib top-level module names (subset for fast rejection)`, which sat above `_pyproject_declared_package`, is removed.

What changes: a stdlib module the hand list missed (`ctypes`, `tkinter`, `ssl`, `zoneinfo` and the rest) no longer goes to the subprocess probe of the target environment. The check's verdict on such an import does not change; the probe found it before. One thing that is stricter: a repo package named like a stdlib module that the old list held (`queue`, for example) is now judged against the checkout instead of being skipped.

## 2945: the API-symbol allowlist is derived

The hand-typed `_API_SYMBOL_ALLOWLIST` literal (186 names, with the #2876 `is_alive` entry) is deleted. The name and its two call sites in `_flag_calls` are kept, so callers do not change. It is now built after `_BUILTIN_TYPE_METHODS` as:

- `_BUILTIN_TYPE_METHODS`, folded in, so the constant alone holds every name the old literal held; and
- `_STDLIB_API_METHODS`: the public names and dunders that `dir()` gives over `_STDLIB_API_SOURCES`, a tuple of the stdlib classes, modules and one enum member that the old literal's headings named: `pathlib.Path`; `logging` and `logging.Logger`; `subprocess` and `subprocess.Popen`; `datetime` with `datetime`, `date`, `time` and `timedelta`; `re` with `re.Pattern` and `re.Match`; `hashlib` and the type of `hashlib.sha256()`; `asyncio` and `asyncio.AbstractEventLoop`; `threading` with `Thread`, the type of `threading.Lock()` and `Event`; `json`, `os`, `collections`, `itertools`, `functools`, `contextlib`, `uuid`, `dataclasses`; `enum`, `enum.Enum` and the member `uuid.SafeUUID.safe`; `io`, `io.TextIOWrapper` and `io.IOBase`; `unittest.mock.Mock`.

Two filters keep the derivation to API names: a single-underscore private name (`subprocess._cleanup`) is left out, and so is a module attribute that is itself a module (`subprocess.os`). Neither filter drops a name of the old literal; the no-regression test proves it.

The typed remainder the order expected is empty, so no remainder constant is kept. Computed on Python 3.14: the old literal minus the derived names and the builtin-type methods left one name, `value`, because `dir(enum.Enum)` hides the member surface; a real stdlib enum member, `uuid.SafeUUID.safe`, supplies it. The mock family (`assert_called*`, `call_count`, `called`) comes from `dir(unittest.mock.Mock)`, which is stdlib. No hand-typed method name is left in the file.

Weighed: the derived set is wider than the old one. Every public method of these classes and modules is now allowed, so a call to a real stdlib method name on a project object can pass where it was flagged before. That only turns a flag into a pass for a name that is a real stdlib method, which is the direction #2526 took for the builtin types and the direction the issue asks for. #1527's founding true positive (`win.model_dump()`) is still flagged, and a test pins it. The counts are in the test report.

## 2992: one directory key and the live draft number

A new helper pair in `assemblyzero/workflows/requirements/state.py`, beside `create_initial_state`: `lineage_dir(state)` returns `state.get("lineage_path") or state.get("audit_dir") or ""`, and `lineage_draft_number(state)` returns `state.get("draft_count") or state.get("draft_number") or 1`. `state.py` imports only `enum`, `typing` and `assemblyzero.core.seats`, so both nodes import it without a cycle.

- `validate_mechanical._save_errors_to_lineage` and `ponder.ponder_stibbons_node` read the directory through `lineage_dir`. `load_input` sets `audit_dir` on every real run, so the validation-error files and Ponder's fix record are now written there.
- The draft number in the validation-error file name, in the telemetry call's `draft_number=`, and in Ponder's `Draft number:` line comes from `lineage_draft_number`. Before, it was `draft_number`, which `create_initial_state` sets to 1 and nothing updates. The telemetry figure is moved deliberately: it recorded `1` (or `None` on the orchestrated path) for every draft.
- No directory key is now one `logger.warning` in each node naming the issue number and both keys, not silence. It is not an `error_message` and not a raise: the answer-key replay calls the validator with no lineage on purpose, and the docstring now says the absence is logged. No `except` block and no halt site are added. The write-failure handling (#3585) is unchanged.

Left out: deleting `lineage_path` from the schema (the issue's stronger repair). `create_initial_state` and existing tests pass it, and removing it is a ruling on the audit trail's layout.

## 2989: the mitigation filter compares against the function list

`trace_mitigations_to_functions` now passes `normalized_functions` (the lowercased Section 2.4 list) to `should_warn_missing_function`, not the `matched_functions` list that is always empty inside `if not matched_functions:`. This is the docstring's intent, the issue's first option. The discarded `is_approach` computation in `should_warn_missing_function` is removed; the caller recomputes it for its log line.

What this does and does not do: the filter now warns only when an explicit reference is absent from the functions of Section 2.4. A reference that is also an ordinary keyword of the text was already matched by the keyword loop, so the change reaches only references the keyword loop drops: names of two letters or fewer, stopwords, and case. The noise the issue describes, ordinary prose matched by the `in` and `via` patterns ("validated in the parser"), is not removed by this change. Tightening those patterns is the issue's second option; it changes `contains_explicit_function_reference`, whose tests pin the backtick, parentheses and plain-text cases, and the issue does not say how tight. It is filed as its own follow-up issue, named in the closing comment of 2989.
