# Implementation report: issues 3226, 4916 and 3259

Batch D13, branch `3226-drift-bare-names-gpg-timeout`, cut from `origin/main` at `59ef115f`. Each issue was checked against that commit before editing.

## 3226: the drift check never saw a repository named without a Projects prefix

Confirmed on main: `_path_patterns_for` builds only root-prefixed patterns and the bare `Projects/<name>` pattern, so `AssemblyZero/data/...` and a table cell reading `AssemblyZero` match nothing.

One premise of the issue no longer holds on main. It says `extract_repo_names` drops every candidate that is not a real directory, and that this filter can carry a looser extractor. Since #4231 it does the opposite: a path-prefixed name that is not on disk is kept, so `check_repo_drift` reports it missing. A bare-name pass therefore cannot lean on that filter, or every word of a handoff would be reported as a missing repository.

`tools/repo_drift_check.py`:

- `parse_bare_names` proposes every distinct run of repo-name characters (letters, digits, `_`, `-`) in the handoff body, first-seen order, skipping a run followed by `.<alnum>` (a file name such as `CLAUDE.md`) and the existing denylist. It walks the characters; it adds no regular expression.
- `_is_repo_under` keeps a bare name only when `<root>/<name>` is a directory holding a `.git` entry under some Projects root, so a git repository or a worktree. `CLAUDE`, `data`, `docs` and `main` are rejected even where a plain directory of that name exists.
- `_extract` returns the path-prefixed names (kept as before, missing ones included) followed by the bare names that resolved, through the existing worktree normalisation, plus the number of distinct candidate names seen. `extract_repo_names` returns its names, and `build_report` adds `candidates_seen` to the report, so `--json` carries it.
- `format_checked_line` renders one line: `Checked N repositories named in the handoff: <names> (M candidate names seen, N resolved to repositories).`, or `Checked 0 repositories ...` when none resolved. `main` prints it in every text mode, `--quiet` included, so a clean quiet run now says what it looked at.
- The line is not printed when a repository could not be checked. #1566 keeps quiet stdout empty on that run so a failed check can never read as clean, and "Checked" would read as clean; that run's answer stays the stderr report and exit code 2 or 3. The effect is that empty quiet stdout no longer means "clean": a clean run always prints the line.
- The module docstring's extraction and output sections describe the above.

Left as it was: the worktree normalisation strips only a numeric suffix. The issue rates the non-numeric worktree it saw as harmless (a real directory, checked in its own right) and does not include it in its fix. A bare worktree name with a numeric suffix is normalised to its repository, and a test covers it.

Found outside this issue and filed: the module docstring lists exit codes 0, 1 and 2, while `main` returns 0, 1, 2 and 3 (see #4927).

## 4916: the two gpgconf calls had no timeout

Confirmed on main: neither `subprocess.run` in `gpg_homedir` nor in `query_running_agent` passes `timeout=`.

One claim of the issue is out of date. It says a `TimeoutExpired` would end in a traceback and exit 1; on main `_cli_entry` already catches any unhandled exception and returns 2. The live defect was the hang: with no timeout there was nothing to catch.

`tools/verify_gpg_agent_ttl.py`:

- `GPGCONF_TIMEOUT_SECONDS = 30`, one module constant, passed as `timeout=` to both calls.
- Each call catches `subprocess.TimeoutExpired` before the existing handler and routes it through `die`: exit 2, `gpgconf --list-dirs homedir timed out after 30s` (or `--list-options gpg-agent`) on stderr, and the operator alert `die` already sends.
- The exit-1 path is untouched; a timeout ends in `die` before `main` reaches its remediation block.

## 3259: runbook 0938 folded two exit codes into one

Confirmed on main: line 19 of `docs/runbooks/0938-verify-gpg-agent-ttl.md` read `Exit 0 = pass. Exit non-zero = remediation steps printed to stdout.`

The line is replaced with the script's three codes: 0 both layers pass; 1 a non-compliant TTL was found, remediation on stdout; 2 the check could not run, the reason on stderr, no remediation, nothing verified. Exit 2 now names the timeout from 4916 among its causes. The module docstring states the same three codes in the same words and points at the runbook, so the two statements of the contract read alike.
