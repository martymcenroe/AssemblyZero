# Implementation report: #4698

pr-sentinel holds the Cerberus App key as a Worker secret, so whatever code is deployed decides what Cerberus approves. `sentinel/package.json`'s `deploy` script was plain `wrangler deploy`, and `npm run deploy` deployed whatever tree it ran in: a feature branch, a worktree with uncommitted edits, or a `main` behind `origin`.

## What changed

- New `sentinel/scripts/deploy-preflight.mjs`. It finds `sentinel/` from its own location and runs three checks with `git`, reporting every one that fails:
  - R2, the branch: `git symbolic-ref --short HEAD` must be `main`. A detached `HEAD` is refused and its commit named.
  - R2, the commit: `git ls-remote --exit-code origin refs/heads/main` reads the commit `main` points to on `origin` now, and `HEAD` must equal it. The local `origin/main` ref is not consulted, so a checkout that has not fetched, or whose `origin/main` was rewritten with `update-ref`, is refused. The refusal names both commits.
  - R2, the tree: `git status --porcelain=v1 -z --untracked-files=all -- .` from `sentinel/` must be empty. Staged, unstaged and untracked files all count, and each is named with its status code. An untracked file matters on its own: wrangler reads `wrangler.json` and `wrangler.jsonc` ahead of `wrangler.toml` (`findWranglerConfig` in wrangler's bundle), so an untracked config can change what is deployed.
  - R3: any refusal prints `pr-sentinel deploy refused` and its reasons to stderr and exits 1.
  - R4: a `git` call that fails is itself a refusal with git's message; nothing is passed unchecked. `GIT_TERMINAL_PROMPT=0` keeps an unreadable `origin` from waiting on a prompt.
  - The script calls its `main()` unconditionally. A guard comparing `process.argv[1]` to the module path could differ by drive-letter case on Windows and skip the check, which would fail open.
- R1, `sentinel/package.json`: `deploy` is `node scripts/deploy-preflight.mjs && wrangler deploy`. The check is inside the `deploy` script rather than a `predeploy` hook, which `--ignore-scripts` skips. `&&` behaves the same in `cmd.exe`, which npm uses on Windows, and in `sh`.
- `sentinel/README.md`: the Development block and a new "The manual deploy gate" section say what the preflight refuses, that Workers Builds is unaffected, and where the tests are.

## What did not change

Workers Builds deploys with `npx wrangler deploy` (`docs/runbooks/0951-pr-sentinel-ci-deploy.md`) and never runs the npm script, so the automatic deploy on a push to `main` is untouched. No Worker code changed, so nothing needs deploying for the gate to take effect: it applies to the next `npm run deploy` from any checkout that has this commit.

Changes outside `sentinel/` do not block a deploy, as the issue scopes it.

## Noticed, not changed

The gate is in the tree it guards. It stops `npm run deploy` from a wrong tree; it does not stop a direct `wrangler deploy`, or an edit to `package.json` that removes it.
