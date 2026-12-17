# Implementation report: #5105, private repositories behind a 2,500-minute monthly Actions ceiling

The operator ruled on 2026-12-16 that the nightly Dependabot review may act on private repositories again, lifting #4750's November pause, but only while the calendar month's private Actions Linux minutes stay below 2,500 of the 3,000-minute allowance.

## What changed

All in `tools/dependabot_review.py`:

- `INCLUDE_PRIVATE_REPOS`, the #4750 switch, now defaults to `True` (R3). Its meaning is narrowed to fleet sweeps: on, a fleet sweep acts on private repositories behind the ceiling; off, every fleet sweep is public-only.
- `PRIVATE_MINUTES_CEILING = 2500`, the operator's ruling. `BILLING_SKU = "Actions Linux"` and `BILLING_UNIT = "Minutes"` name the entries that count.
- `read_private_minutes(user, year, month)` (R1) calls `gh api users/<user>/settings/billing/usage?year=<YYYY>&month=<MM>`, keeps the entries whose `sku` is `Actions Linux`, resolves each entry's repository visibility (from this run's fleet listing, or `gh repo view` for a repository the listing did not cover), and sums the minutes of every repository that is not public.
- R2: the reader returns `private_budget_failure(reason)` instead of a sum when the call fails or cannot start, the body is not JSON, the JSON has no `usageItems` list, an entry is not an object, an `Actions Linux` entry lacks a bare repository name, a finite non-negative numeric quantity or the `Minutes` unit, or a billed repository's visibility cannot be resolved. A failure never yields a partial sum.
- `merge_driver_unready()` asks `assemblyzero/core/merge_driver.py` whether the external merge driver is configured, readable and has its Dependabot mode, and returns `dependabot_failure(...)` with a reason that never names the driver's path.
- `decide_private_repos(...)` is the one decision. A fleet sweep reads the billing first and prints `Private Actions minutes this month (#5105): <minutes> / <ceiling> (<YYYY-MM>, Actions Linux, private repositories only)`, with `unknown` when the read failed (R3). It then acts on private repositories only when `--public-only` is absent, the switch or `--include-private` is on, the minutes were read and are strictly below the ceiling, and the merge driver can merge. Otherwise `main()` prints `Private repositories skipped this run (#5105): <reason>.` once, and each private repository gets its own `[SKIP]` line from `select_public_repos`, as under #4750.
- New flags: `--public-only` (public repositories only for this run, even under the ceiling) and `--private-minutes-ceiling MINUTES` (overrides 2,500 for one run; 0 skips private repositories; a negative value stops the run). `--public-only` with `--include-private` stops the run before anything is read.
- The billing month is the current UTC calendar month, the month GitHub bills in.

`docs/runbooks/0911-dependabot-pr-audit.md` describes the ceiling, the startup line, the two flags and the rollback.

## Picks where the issue is silent

- The ceiling gates fleet sweeps, as the issue says. A sweep of one named repository (`--repo`) reads no billing and behaves as it did before: it acts on a private repository only with `--include-private`, and `--public-only` also skips it. `INCLUDE_PRIVATE_REPOS` no longer affects `--repo`, so turning the switch on by default did not also turn on ungated single-repository sweeps.
- Private repositories are also skipped, with the reason logged once, when the external merge driver is not configured, cannot be read or lacks its Dependabot mode: a night that cannot merge would spend private minutes for nothing.
- Every fleet sweep reads the billing and prints the startup line, `--public-only` and a switched-off night included, so every nightly log records the month's private minutes.
- A billed repository counts as private unless GitHub reports it `PUBLIC`; `INTERNAL` counts as private.
- The startup line prints totals only. No repository's minutes are printed, so the line names no repository.
- Only `Actions Linux` counts, as the issue says; `Actions storage` and any other SKU are left out.

## Probe of the real API

One read-only call, `gh api "users/<owner>/settings/billing/usage?year=2026&month=12"` on 2026-12-16, returned HTTP 200 to the current gh login. The body is `{"usageItems": [...]}`; each entry carries `date`, `discountAmount`, `grossAmount`, `netAmount`, `pricePerUnit`, `product`, `quantity`, `repositoryName`, `sku` and `unitType`. `repositoryName` is the bare repository name (no owner), `quantity` is a number, and entries are per repository per day. The SKUs seen were `Actions Linux` (unit `Minutes`) and `Actions storage` (unit `GigabyteHours`). The output file was removed after the field names were recorded here.

## Not changed

- The fail-open audit, its tests and its list of known sites. The four new `except` handlers each return a call whose name holds "fail" (`private_budget_failure`, `dependabot_failure`).
- The package version.
