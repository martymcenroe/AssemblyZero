# Implementation report: batch D55 (issues 3101, 3102, 3103)

Branch `3101-d55-config-path-check-ideas-dry-run`, cut from origin/main
`07910eae` (the merge of PR #5036). Work order `work-order-d55.md`.

## What changed

### #3101 and #3102: `tools/assemblyzero_config.py`

- New module-level `_path_problem(value)`. It parses the value with
  `PureWindowsPath`, which reads both `/` and `\` as separators, so one parser
  serves both formats. A `..` part gives `"holds a '..' part"`; otherwise a value
  that neither starts with `/` nor is absolute to `PureWindowsPath` (drive and
  root, or UNC) gives `"is not an absolute path"`; otherwise `None`. Same order
  and words as `assemblyzero/core/projects_root.py`.
- `_validate_schema` runs it on every string value a path key carries and
  appends `Path '<key>' format '<fmt>' <problem>`. The value is not repeated in
  the message. So a refused path is a validation error like the other four:
  `_load_config` logs the warning, sets `load_error` naming the file, key,
  format and reason, and every getter returns `DEFAULTS`.
- `_sanitize_path` keeps its name with a new contract: it returns the path
  unchanged when `_path_problem` is `None` and raises `ConfigError("configured
  path <problem>")` otherwise. The four `re.sub` calls and their fixed-point
  loop, the `resolve()` against the current directory, the off-Windows
  `PureWindowsPath` respelling, the empty-string branch and both of its warning
  lines are gone. `import re` is removed; the module no longer uses `re`.
- `_get_path` and `projects_roots_file` return the stored value as written,
  without calling `_sanitize_path`: every value there passed the load check or
  is a `DEFAULTS` value.
- The module docstring's "Security Features" line now says a relative path or
  one with a `..` part is refused and never rewritten.

### `tools/set_new_repo_root.py` (text only)

The docstring's step 2 and the `..` refusal no longer say the config loader
blanks such a path. The tool's own check (`".." in str(path)`) is unchanged.

### #3103: `tools/assemblyzero-generate.py`

`setup_ideas_folder(project_path, encrypt=True, dry_run=False)`. With
`dry_run` it writes nothing, prints `DRY RUN - --ideas would write:` and one
line each for `ideas/ (create the folder)` when the folder is absent,
`ideas/README.md (write it, replacing any copy)`,
`ideas/someday/.gitkeep (create it and its folder, or touch it)` and, with
encryption on, `.gitattributes (...)` holding one of `append the git-crypt
rules`, `create it holding the git-crypt rules` or `already holds ideas/**
rules; unchanged`. It returns before the "Next steps" lines. `main()` passes
`dry_run=args.dry_run`. Without `project.json` the run ends there as before;
with one, the template dry run follows unchanged, so both lists print.

## Departures from the order and from the issues

1. Default 1, whole-file fallback: a path the check refuses makes the whole
   config file fail validation, so the file's other keys also fall back to
   their defaults, as for every other validation error.
2. Default 4, values returned as written: the getters no longer respell a
   value. On Windows the old `resolve()`, and off Windows the `PureWindowsPath`
   respelling (#4180), no longer change separators or drop a trailing one.
3. Default 5, no `resolve()` and no allowed root: #3102 asks to resolve and
   check containment against an allowed root. The five keys are roots
   themselves, so there is no enclosing root to check them against, and
   `resolve()` is the current-directory anchoring the issue objects to and
   cannot read a `C:\` value off Windows. "Absolute, with no `..` part", read
   from parsed parts, is the containment the module checks. Reversible by a
   later order if the operator names a root.
4. Default 6, untouched format fallback: a getter still returns the empty
   string for a `new_repo_root` format the file does not carry
   (`paths.get(fmt, paths.get('windows', ''))`). That is not the sanitizer's
   rejection, and its one caller, `new_repo.py`, refuses a non-absolute root.
5. Default 7, setter text: `set_new_repo_root.py` lost the clause saying the
   loader blanks a `..` path; its own stricter text check is kept.
6. Default 8, choice of remedy: `setup_ideas_folder` takes the dry-run state
   (the issue's first remedy). The dry-run check was not moved above the
   `--ideas` call, which would have printed nothing about `ideas/`.
7. Three existing test files were edited because the design changed what they
   pin. `test_assemblyzero_config_derived.py`: the test that pinned the strip
   (`C:\Users\..\..\Windows` became `C:\Users\Windows`) is renamed
   `test_a_windows_traversal_off_windows_is_refused_not_stripped` and asserts
   `ConfigError`. `test_assemblyzero_config.py`: its four strip tests now assert
   `ConfigError` for each input, two renamed from `removes` to `refuses`, and one
   docstring no longer describes the strip loop. `test_assemblyzero_generate.py`:
   `_run_generator` takes extra arguments after `--project <path>` (existing
   callers unchanged) and gains the `TestIdeasDryRun` class.
8. The four Windows-only edits in `test_assemblyzero_config.py` were not run
   here: the file skips off Windows. The new test file runs the same eight
   inputs on every platform.
9. A direct `_sanitize_path` call on a refused path raises `ConfigError` and
   logs nothing; the two old warning lines (the "using empty string" one and
   the "potential traversal attempt" one) are gone. A refused value in the
   file is reported by the loader's existing validation warning.
10. One assertion beyond the order: the parametrised `..` test also checks the
    load error does not repeat the refused value (the module's "Generic error
    messages").
11. `main()`'s comment on the no-`project.json` return still says the ideas
    folder was just created; under `--dry-run` it was only listed. The order
    keeps those lines unchanged.

No version bump (0.1.0). No change to `ConfigError`, `DEFAULTS`, `_spellings`,
`_load_config`, `new_repo.py`, the setters' own checks, or the template dry
run.

## Full unit suite

17861 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed in 970.93s
(0:16:10), exit 0, run by the lander after rebasing the branch onto origin/main
`44c5a4ef`: `PYTHONUNBUFFERED=1 poetry --directory <worktree> run pytest
--rootdir <worktree> <worktree>/tests/unit/`, rootdir the worktree, log
`full-suite.txt` in `data/scratch-2026-12-04-d55/`.
