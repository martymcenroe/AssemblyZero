# Test report: batch D55 (issues 3101, 3102, 3103)

Every config test points `assemblyzero_config.CONFIG_PATH` at a real JSON file
(or an absent one) under `tmp_path`, read by the real loader, and sets
`_detected_os` to `"unix"`; none reads the real `~/.assemblyzero/config.json`
and none reloads the module. Every `--ideas` test runs the real generator's
`main()` with `sys.argv` patched and an absolute project path under
`tmp_path`; nothing runs against a real repository. A snapshot of every file
and directory under `tmp_path` (relative path and bytes) is taken before and
after each dry run. Paths are invented (`/home/dev/...`, `C:\Users\dev\...`,
`someone/...`). Logs are in `data/scratch-2026-12-04-d55/` in the primary
checkout.

Full unit suite: 17861 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed
in 970.93s (0:16:10), exit 0, run by the lander after rebasing the branch onto
origin/main `44c5a4ef`, rootdir the worktree, log `full-suite.txt`.

## New test file

`tests/unit/test_assemblyzero_config_path_check_3101_3102.py`, 21 tests.

| Order item | Tests | Before the fix | After (passed) |
|------------|------:|----------------|---------------:|
| (a) `x..y` and `""` in `unix`: load error names key, format, reason; getter returns the default | 2 | 2 failed (`load_error` None) | 2 |
| (b) `/srv/a..b` and `C:\srv\a..b` load and come back as written | 1 | 1 failed (`''`) | 1 |
| (c) a `..` part in four keys and both formats: load error, getter returns the default or `None` | 4 | 4 failed (`load_error` None) | 4 |
| (d) relative `foo/bar` and `foo\bar` refused; no getter result under the current directory | 1 | 1 failed | 1 |
| (e) `_sanitize_path` raises `ConfigError` with the reason for the eight Windows-only-file inputs | 8 | 8 failed (did not raise) | 8 |
| (e) `_sanitize_path` returns four clean absolute paths unchanged, no log record | 4 | 4 passed (guard) | 4 |
| (f) clean absolute values in both formats load and come back as written | 1 | 1 passed (guard) | 1 |

## Existing test files edited

| File | Change | Before the fix | After |
|------|--------|----------------|-------|
| `tests/unit/test_assemblyzero_config_derived.py` | (g) `C:\Users\..\..\Windows` off Windows raises `ConfigError` | 1 failed (returned the stripped path) | passed |
| `tests/unit/test_assemblyzero_generate.py` | (h) `--ideas --dry-run`, no `project.json`: nothing written, `DRY RUN`, `ideas/README.md`, `.gitkeep`, `.gitattributes` named | 1 failed (`ideas/` written, `.gitattributes` gained the rules) | passed |
| same | (i) with `--no-encrypt`: nothing written, `.gitattributes` not named | 1 failed | passed |
| same | (j) with a `project.json`: nothing written, both lists printed | 1 failed | passed |
| same | (k) `--ideas` without `--dry-run` still writes the folder, README, `.gitkeep` and rules (guard) | passed | passed |
| `tests/unit/test_assemblyzero_config.py` | four strip tests now assert `ConfigError` | skipped (Windows only) | skipped, not run here |

## Runs

| Log | Files | Result |
|-----|-------|--------|
| `tests-before-fix.txt` | the new file, derived, Windows-only config file, generator | 20 failed, 66 passed, 21 skipped |
| `tests-after-config-fix.txt` | the new file, derived, Windows-only config file, `test_projects_roots.py`, `test_set_new_repo_root.py`, `test_set_projects_roots_file.py`, `test_new_repo.py`, `test_new_repo_4810_4806_4802.py`, `test_new_repo_ubuntu_run.py`, `test_projects_roots_conversion_4774.py` | 366 passed, 21 skipped |
| `tests-after-fix.txt` | the new file, derived, Windows-only config file, generator | 86 passed, 21 skipped |
| `audit-tests.txt` | `test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`, `test_az_tools_loud_failure_4643.py` | 148 passed |
| `tests-new-file-after-ruff.txt` | the new file after removing two unused `noqa` markers | 21 passed |

The 21 skipped are `test_assemblyzero_config.py`, which skips off Windows.

## Ruff

`ruff check` on the seven touched files: 23 findings, the same rules and
counts as origin/main's copies of the six existing files (`ruff-main.txt`,
`ruff-branch.txt`): 18 I001 in `test_assemblyzero_config.py`, 2 RUF100 in
`test_assemblyzero_config_derived.py`, and PIE790, UP024 and UP045 in
`assemblyzero_config.py`. The new file has none. The change adds no finding.
