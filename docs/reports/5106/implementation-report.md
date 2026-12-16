# Implementation report: #5106, two-lane Dependabot grouping by visibility

## R1: no REST endpoint sets "Grouped security updates" for a repository

R1 asks `tools/enable_dependabot.py` to turn the repository setting "Grouped security updates" on for private repositories and off for public ones. No endpoint for that setting could be found in GitHub's own documentation, so R1 is not built here. What was checked, on 2026-12-16:

- GitHub's REST description, `github/rest-api-description` at commit `76c08e16301ac89683775fa478bd3ce75b15fb96`: `descriptions/api.github.com/api.github.com.2022-11-28.yaml` holds 7 lines containing "grouped", none about Dependabot or security updates (they concern project fields, stargazer and commit-activity statistics and the merge queue). The `security-and-analysis` schema that `GET /repos/{owner}/{repo}` returns has the properties `advanced_security`, `code_security`, `dependabot_security_updates`, `secret_scanning`, `secret_scanning_push_protection`, `secret_scanning_non_provider_patterns`, `secret_scanning_ai_detection`, `secret_scanning_delegated_alert_dismissal`, `secret_scanning_delegated_bypass` and `secret_scanning_delegated_bypass_options`; the `security_and_analysis` body of `PATCH /repos/{owner}/{repo}` (`repos/update`) lists the same set less `dependabot_security_updates`. Neither has a grouping property. `api.github.com.2026-03-10.yaml` has no line matching `grouped.security`, `grouped_security` or `security_updates_group`.
- GitHub's documentation source, `github/docs`, page `content/code-security/how-tos/secure-your-supply-chain/secure-your-dependencies/configure-security-updates.md`: the section "Enabling or disabling grouped Dependabot security updates for an individual repository" gives only the Settings route ("to the right of 'Grouped security updates,' click Enable ... or Disable"). The same page says a `dependabot.yml` `groups` entry with `applies-to: security-updates` can group security updates and override the default.

This is recorded on the issue (comment of 2026-12-16).

### The pick that replaces R1

The coordinating session picked the file route: grouping of security updates is set through `dependabot.yml`, and no tool sets the Settings-page switch.

- The syntax was confirmed in GitHub's documentation source before it was written: `configure-security-updates.md` gives a group with `applies-to: security-updates` and `patterns`, and `content/code-security/reference/supply-chain-security/dependabot-options-reference.md` lists `applies-to` with the values `version-updates` (the default) and `security-updates`, and says a group identifier starts and ends with a letter.
- `tools/new_repo.py`: the private lane's block adds a second group per ecosystem, `<label>-security`, with `applies-to: security-updates` and `patterns: ["*"]`, and no `update-types`, so a major security fix is grouped too. The public lane still has no `groups:` key.
- `tools/enable_dependabot.py` now holds the lane constants and `dependabot_lane()`, which `new_repo.py` imports with `enable_dependabot_for_repo`. `new_repo.py` already imported this module at load time, so the import runs one way and the enable tool's line and the rendered file read the same source. `dependabot_lane()` now ends with "one security-updates group per ecosystem" (private) or "no security-updates group" (public).
- `tools/enable_dependabot.py` reads `private` from its first `GET /repos` and records a `LANE` action: `visibility=<private|public>; <lane>; security-update grouping comes from the <visibility> lane's dependabot.yml, and the Settings-page switch "Grouped security updates" is not set by this tool`, prefixed `DRY-RUN ` in a dry run. A response whose `private` is not a boolean fails the repository with `FAILED: GET /repos gave no boolean 'private'` before any write.
- `tools/generate_dependabot_yml.py`: with `--security-only`, a private repository's line says `grouping of security updates stays a manual Settings-page step ("Grouped security updates"); this tool does not set it`. The `--security-only` help says the same.

## R2: the dependabot.yml lane follows visibility

`tools/new_repo.py`:

- `_dependabot_block`, `render_dependabot_yml` and `create_dependabot_config` take a required keyword `private`. Leaving it out raises `TypeError`, so no caller gets a lane it did not name.
- Private lane: `interval: "monthly"` (no `day`, which Dependabot reads only on a weekly schedule), `open-pull-requests-limit: 2`, and one group per ecosystem, `<label>-minor`, batching every minor and patch update.
- Public lane: `interval: "weekly"`, `day: "monday"`, `open-pull-requests-limit: 5`, and no `groups:` key, so each update is its own PR.
- Both lanes keep 09:00 America/Chicago, the `chore(deps)` prefix and the `dependencies` plus per-ecosystem labels. The header gains one line naming the lane.
- `dependabot_lane(private)` gives the one-line lane description used in the header, the scaffolder's step 11c2 output, the backfill's dry-run line and PR body, and the enable tool's `LANE` line. It and the lane constants now live in `tools/enable_dependabot.py` (see the R1 pick below).
- Step 11c2 of `_create_repo` passes `private=not args.public`.

`tools/generate_dependabot_yml.py`:

- `get_default_branch` is replaced by `get_repo_info`, which reads the default branch and the `private` field from the same `GET /repos/{owner}/{repo}`. A response whose `private` is not a boolean raises `TypeError`, so a repository of unknown visibility gets neither lane.
- `process_repo` renders the lane for the repository's visibility, records it on `BackfillResult.visibility`, and names the lane in its dry-run line and PR body. `main` prints `visibility:` for each repository.
- `--security-only`, off by default: a private repository with no `dependabot.yml` is left without one and reported as skipped (Dependabot security updates only). The flag does not change the public lane.
- The `--repo` help example now uses an invented repository name.

## R3: dry-run default and read-back

Both tools already defaulted to a dry run and mutate only with `--apply`.

- `tools/enable_dependabot.py`: after the PATCH and two PUTs succeed, `read_back_state` GETs `/repos/{owner}/{repo}` (`security_and_analysis.dependabot_security_updates.status`), `/vulnerability-alerts` (204 enabled, 404 disabled) and `/automated-security-fixes` (`enabled` in the JSON). Any setting not reading `enabled` fails the repository with a `READ-BACK` action starting `FAILED READ-BACK:` that names each setting, the expected state and the observed one, and alerts the operator. The `FAILED` prefix is what `new_repo.py` step 20 already collects into its error line. A request error during the read-back fails the repository the same way. A dry run records `READ-BACK: DRY-RUN ...` and makes no read-back GETs.
- `tools/generate_dependabot_yml.py`: after the merge, `read_file_on_branch` reads `.github/dependabot.yml` from the default branch and compares it with the rendered file. An absent or different file fails the repository with a status starting `READ-BACK MISMATCH:`, an `ERROR:` line on stderr and an operator alert.

`tools/audit_fail_open.py --check`: PASS, no new fail-open site.

## Picks

- Private schedule: monthly. Private PR limit: 2. Public: weekly, limit 5, as today.
- The security-only lane sits behind `--security-only` on the backfill tool only, off by default. The scaffolder always writes a file: a new repository has no churn history to call it low-churn.
- The private group batches minor and patch only; major updates stay one PR each, as before.
- A repository that already has a `dependabot.yml` is still skipped by the backfill, so existing files are not rewritten into their lane. Follow-up issue filed for that.
- R1: the file groups security updates (private lane only); the Settings-page switch is left to the operator, and both tools say so.

## Version

PR #5102, the last functional change, left `pyproject.toml` at 0.1.0. The repository runs its tools from a checkout and publishes no distributable package, so the version stays 0.1.0.
