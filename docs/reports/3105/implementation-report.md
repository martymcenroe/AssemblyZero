# Implementation Report: batch D53, the harvest tool (#3105, #3106, #3107)

Issues: #3105, #3106, #3107. Lead issue: #3105.
Branch: `3105-d53-harvest-generic-commit-exit-status`, cut from origin/main `698e7bd7`.
Files changed: `tools/assemblyzero-harvest.py`; new test file `tests/unit/test_harvest_report_3105_3106_3107.py`.

## #3105: a tool that names its project is ranked project-specific

`scan_project_tools` ranked a child project's tool `high` (generic) when the file named the project, provided it also held the phrase `for <project>`. The second clause compared `f"for {project_name}"`, not lowered, with lowered content, so it fired only when the registry name was all lower case.

The clause is gone. The test now reads:

```python
is_generic = project_name.lower() not in content.lower()
```

and the comment above it says what the test is: the file names the project nowhere, and a mention in a comment or docstring still marks a project-specific tool. The priority and reason lines are unchanged, so the `(contains <project>-specific references)` qualifier is added exactly when the file names the project.

## #3106: the report stamps the AssemblyZero commit

The report carried `assemblyzero_version="2.2"`, a typed literal whose comment cited `index.md`. That file is `docs/index.md`; its revision table holds the 2.2 row (line 290), and its own `**Version:** 3.0` (line 3) is also kept by hand and is behind its own file.

A new helper `read_assemblyzero_commit(root)` runs `git -C <root> rev-parse HEAD` through `assemblyzero.utils.shell.run_command` and returns the sha; on a non-zero return code it raises `RuntimeError` naming the root, the code and git's stderr. The `HarvestReport` field is renamed `assemblyzero_commit`, the markdown line reads `**AssemblyZero Commit:** <sha>`, and `main` fills it from `read_assemblyzero_commit(ASSEMBLYZERO_ROOT)`. A checkout where the commit cannot be read raises into `main`'s existing catch-all, which prints the ERROR line, alerts and exits 1; no new `except` was added.

## #3107: a completed scan exits 0

`main` exited 1 whenever the scan found candidates, the same code as every could-not-run path. It now exits 0 for a completed scan, with or without candidates; the could-not-run exits stay 1. The module docstring and the `--help` epilog (with `RawDescriptionHelpFormatter`) both carry:

```
Exit status:
    0  the scan completed, whether or not it found candidates
    1  the scan could not run; the ERROR line on stderr says why
```

## Departures from the order

1. #3105: the clause was dropped; the AST remedy (reading only comments and docstrings) was not built. `.claude/tools` holds shell, Python and JavaScript files alike, so an AST reads only some of them, and a project named in a docstring is still a project-specific tool (the issue's own example).
2. #3106: the report stamps the AssemblyZero commit (`git rev-parse HEAD` of the checkout the tool runs from) in place of a version number, and the JSON key `assemblyzero_version` was renamed `assemblyzero_commit`. A fixed-string search of `tools/`, `assemblyzero/`, `tests/` and `docs/` found no reader of the key. `docs/index.md`'s hand-kept version and `pyproject.toml`'s `0.1.0` were not used, and the field was not dropped.
3. #3107: the issue's second remedy was chosen: exit 0 for a completed scan and keep 1 for a scan that could not run, documented in the docstring and `--help`, rather than documenting the old convention.
4. #3107: the one programmatic caller, the janitor harvest probe (`assemblyzero/workflows/janitor/probes/harvest.py`), was not edited. It treats any non-zero exit as a failure and builds findings only from `DRIFT:` lines, which the tool never prints; with this change a completed scan that finds candidates gives the probe exit 0 and no `DRIFT:` line, so the probe would report `status="ok"`. No real scan completes from this repository today, so nothing the probe reports changes until that is repaired.
5. The `main()` tests run the tool in-process, not as child processes: the conftest `operator_alerts` fixture replaces `alert_operator` for in-process code only, so a child process that reached an error path would send the operator a real alert. The one child process is `--help`, which argparse answers before `main`'s `try`.

## Not built

The AST reading (#3105's alternative); any change to `detect_convergent_evolution`, which still raises a name found in two projects to high; a dirty-tree marker on the commit; any change to the janitor probe or to the missing `.claude/` baselines; reading `docs/index.md`'s version. No version bump (0.1.0).

## Follow-ups for the lander to file

- The janitor harvest probe builds findings only from `DRIFT:` lines, which the harvest tool never prints; after #3107 a completed scan with candidates exits 0 and the probe would report `status="ok"`.
- The harvest tool cannot complete a scan from this repository: `.claude/commands` and `.claude/tools` are missing at the tip and the registry names active children, so every real run raises in `harvest_project`, alerts and exits 1.
