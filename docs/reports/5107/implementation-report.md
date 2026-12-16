# Implementation report: #5107, #5108, #5109, the dependabot nightly's daily noise (parent: #4949)

The merge routing of #4949 is not here: `squash_merge` keeps its `gh pr merge` call until the external merge driver's Dependabot landing mode is deployed, and #4949 stays open.

## #5107, duplicate-clone errors

Cause, from the scheduled checkout's run logs (2026-12-04 to 2026-12-16) and the code:

- Every `#duplicate-clone` line names Aletheia or AssemblyZero, each found at `/mnt/c/Users/mcwiz/Projects/<name>` and `/home/mcwiz/Projects/<name>`. `stat` shows all four `.git` paths are directories, so both copies of each are real checkouts and `resolve_target_repo_dir` refuses them by design (#4779 R2). That part ends only when the operator removes one copy of each; no code here removes or prefers one.
- The third entry on four nights was a double count: those are exactly the nights whose log has `PRE-PASS REPO: martymcenroe/Aletheia`. The pre-pass's `process_repo` call refused the repository, then the sweep's call refused it again.

Change: `_repo_level_errors(repo, sub)` names the errored entries that are the repository's own (`<repo>#<reason>`, not `<repo>#<number>`). The pre-pass records them per repository, and the sequential sweep skips such a repository with one `already refused by the pre-pass` line. The worker-pool path never follows a pre-pass (the pre-pass needs a budget; the pool runs only without one), so it is unchanged.

## #5108, one alert email per run

- `assemblyzero/core/alert.py`: `alert_operator` takes `email: bool = True`. `email=False` skips only the email step; the loud line, the Windows toast and the alerts log still happen.
- `tools/dependabot_review.py`: `RunAlerts` (`RUN_ALERTS`) holds the failures one run alerts, under a lock for the worker threads. The module's `alert_operator` wrapper collects the record first, then delivers it with `email=False`, while a run is collecting; outside a run it delivers as before.
- `main` is wrapped by `_one_alert_email`, which starts collecting and, in a `finally`, emails one `dependabot review run ended early` alert with what was collected when the run stopped before its end-of-run alert. A decorator keeps `main`'s body where `tests/unit/test_fleet_outcome_3124.py` reads it.
- At the end of `main`, collecting stops; the existing `dependabot review run` alert carries every collected failure after its unchanged cause (`_with_collected`). A run that collected failures but has no errored item, a dry run included, sends one alert with them. A run with neither sends nothing, as before.

## #5109, body files

`run_gh_with_body` writes the body under `BODY_FILE_ROOT / scratch-<date>-dependabot-bodies/` (`body_file_dir()`), where `BODY_FILE_ROOT` is the checkout's gitignored `data/`: the house convention of `tools/audit_fleet_rulesets.py` and `tools/audit_tracked_log_writers.py`. After `gh` returns or raises, the file is removed, and the folder too once it is empty; a lock keeps one worker from removing the folder while another writes into it.

## Docs

`docs/runbooks/0911-dependabot-pr-audit.md`: three paragraphs after the Summary section.

## Version

`pyproject.toml` stays 0.1.0, following PR #5102: the repository runs its tools from a checkout and publishes no distributable package.
