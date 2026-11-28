# #4698 test report

Run on 2026-11-28 on Ubuntu, in the worktree after merging `origin/main`.

## The issue's tests

`tests/unit/test_sentinel_deploy_preflight.py`: 13 passed. Each test runs the real `npm run deploy` in a fixture repository with a bare `origin` and a stand-in `wrangler` that records whether it ran.

- T1, the refusals: another branch at the same commit, a detached `HEAD`, a modified tracked file, a staged new file, an untracked `wrangler.jsonc`, two changed files named together, a commit `origin` lacks, a `main` behind `origin` whose local `origin/main` still equals `HEAD`, and a locally rewritten `origin/main` ref. Each refused, named its branch, commits or files, and `wrangler` did not run.
- T1, the passes: a clean `main` equal to `origin`'s `main` deployed, and a change outside `sentinel/` did not block it.
- T2: an `origin` pointing at a missing path refused with `could not read main from origin`, and `wrangler` did not run.
- The `deploy` script in the real `sentinel/package.json` is `node scripts/deploy-preflight.mjs && wrangler deploy`.

## Full unit suite

`poetry run python tools/test-gate.py tests/unit/ -q --tb=short`: 15442 passed, 3 failed, 67 skipped, 7 deselected, 7 xfailed.

The three failures are not this branch's. The same three fail on `main` at `5c11b81f` in the primary checkout:

- `tests/unit/test_projects_root.py::test_projects_is_the_checkouts_parent`
- `tests/unit/test_projects_root.py::test_the_default_is_the_projects_root`
- `tests/unit/test_repo_drift_check.py::test_the_root_is_derived_not_spelled`

Each asserts that the Projects root is the checkout's parent. On this machine the root comes from the roots setting named in `/home/mcwiz/.assemblyzero/config.json`, which still gives `/mnt/c/Users/mcwiz/Projects`, while the checkouts now sit under `/home/mcwiz/Projects`. This branch changes no Python code, and none of the three tests reads a file it touches.
