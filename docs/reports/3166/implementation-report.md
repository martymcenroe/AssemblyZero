# Implementation report: batch D50 (issue 3166)

`tools/fix_branch_protections.py` no longer acts on two repo lists copied by
hand from the GitHub Protection Audit of 2026-03-08. Its Phase 1 repos are the
A01 FAIL lines, and its Phase 2 repos the A10 FAIL lines, of a saved report of
`tools/github_protection_audit.py`: `--from-audit <path>`, or by default the
newest `audit-*.md` in `docs/audits/github-protection/` whose `**Mode(s):**`
line lists `audit`. Before it acts, every run, dry runs included, prints
`Findings from <report file name>, dated <YYYY-MM-DD> (<N> days old)`.

Base: origin/main `2ebc57b0`, which holds batch D49's merge `9627fa6f`
(PR #5027). Worktree `../AssemblyZero-3166`, branch
`3166-d50-fix-branch-protections-targets-from-audit-report`.

Full unit suite: 17806 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed,
exit 0, in 785.79s, run in the worktree after the rebase onto origin/main
`698e7bd7` (`full-suite.txt`).

## Commits

1. `9e5dd677` (`e55197e7` before the rebase onto `698e7bd7`): the new test
   file, the fix, and the setup edits of the two
   existing test files that set the deleted lists.
2. This commit: the two reports.

## What changed in `tools/fix_branch_protections.py`

- `AUDIT_DIR`, beside `GITHUB_USER`: the folder the audit saves its reports
  in. `find_latest_audit_report` reads it and `write_report` now writes its
  `fix-*.md` there through the same constant, so the tests point both at
  `tmp_path`. `AUDIT_COMMAND` holds `tools/github_protection_audit.py --audit`
  for the error that names how a report is made.
- `find_latest_audit_report(audit_dir)`: of the files named `audit-*.md`,
  sorted by name (the name carries the run's timestamp; never the mtime), the
  last whose `**Mode(s):**` line lists `audit` among its comma-separated
  modes. Probe-only and hooks-only reports, and every file not named
  `audit-*.md` (the tool's own `fix-*.md` among them), are skipped. None
  found raises `RuntimeError` naming the folder and the audit command.
- `AuditTargets` (`report`, `date`, `no_protection`, `wiki_content`) and
  `read_audit_targets(report)`: the file read as UTF-8; the first `**Date:**`
  line parsed with `datetime.fromisoformat`; the first `**Mode(s):**` line
  must list `audit`; each line that starts `- **A01** [` gives a Phase 1 repo
  and each that starts `- **A10** [` a Phase 2 repo, the text between that
  `[` and the next `]`, which must start with `GITHUB_USER + "/"`. Report
  order, duplicates dropped. String methods only (`startswith`, `partition`).
  Lines of other checks (the A02 to A09 FAIL lines that follow each A01
  failure), the per-repo tables and the hook section are not read. A report
  with no A01 or A10 FAIL line gives empty lists.
- `RuntimeError` naming the report and the reason when the file cannot be
  read, has no `**Date:**` line, has one that does not parse or carries no UTC
  offset, lists no `audit` mode, or has a FAIL line with no closing `]`, no
  repo name, or a repo under another owner.
- `main`: `--from-audit PATH` (`type=Path`, default `None`). Inside the
  existing `try`, before Phase 1: the report (the flag, else the newest
  audit-mode report in `AUDIT_DIR`), its targets, and the `Findings from`
  line, with N the whole days from the report's date to now in UTC. Phase 1
  iterates `targets.no_protection`, Phase 2 `targets.wiki_content`. A raise
  lands in the existing `except`: one `ERROR:` line, one alert, exit 1, and no
  `gh` call or request has been made.
- `REPOS_NO_PROTECTION`, `REPOS_WIKI_CONTENT` and their provenance comments
  are deleted. The docstring says where the targets come from and that the run
  prints the report's date and age; the usage block gains the `--from-audit`
  line.

No registry or baseline names this tool; nothing under `assemblyzero/`
changed. The version stays 0.1.0.

## What the next run does

The newest audit-mode report in `docs/audits/github-protection/` is still the
2026-03-08 one (`audit-20260308-202639-classic.md`, modes `probe, audit`), the
report the lists were copied from. Its A01 and A10 FAIL lines hold as many
repos as the two lists did (6 and 8), so the next run acts on the same repos
as before and now prints that its findings are from 2026-03-08. A fresh report
needs an operator run of `tools/github_protection_audit.py --audit` with the
classic PAT. How many repos fail A01 today was not measured.

## Requirement (3), the expiry note

Superseded: the lists are gone, so there is nothing to annotate. The date the
note was to carry is now printed on every run.

## Audit tests and ruff

- `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`,
  `tests/unit/test_audit_gate_hygiene_4248.py`: 108 passed
  (`audit-tests-3166.txt`). No baseline changed.
- `ruff check` on the tool, the new test file and the two edited test files:
  all checks passed (`ruff-after.txt`); origin/main's copies of the three
  existing files: all checks passed (`ruff-base.txt`).

Logs are in `data/scratch-2026-12-04-d50/` in the primary checkout.

## Not built

- Importing the audit's scan into the fix tool (it needs the classic PAT and
  live GitHub inside the fix tool; a saved report keeps the input offline,
  dated and testable).
- Any age limit or refusal of an old report: the issue asks for the date to be
  shown.
- The expiry note (superseded, above).
- A fix to the audit's A01 read of the branch named `main` rather than each
  repo's default branch: filed as #5030.
- Any change to Phase 2's wiki policy, which is #3162's.
- Writing the source report's name into the saved `fix-*.md` report.

## Not measured

How many repos fail A01 or A10 today: it needs the audit run with the classic
PAT, which is the operator's.

## Shared files

A fixed-string search of every `work-order-d*.md` in the queue folder for
`fix_branch_protections`, before the first edit, found D49 (merged as
`9627fa6f`) and this order only.

## Departures from the order

1. Test (c) writes its report with the audit tool's own `format_report`, but
   in a child process (`sys.executable` running a script written to
   `tmp_path`, with `ASSEMBLYZERO_TELEMETRY=0` and `HOME` under `tmp_path`),
   not by importing `github_protection_audit` into the pytest process and not
   by hand. Importing the audit registers `atexit.register(flush)`;
   `assemblyzero/telemetry/emitter.py` `flush` (250-320), with telemetry on by
   default, uploads every event buffered under the real
   `~/.assemblyzero/telemetry-buffer` to DynamoDB when a credentials file
   exists, and rewrites or deletes the buffer files: a send and a write
   outside `tmp_path`, at interpreter exit, after every monkeypatch is undone.
   The order's fallback was a hand-written report; the child process keeps the
   tie to the format the audit really writes, with telemetry switched off.
2. Three refusals beyond the order's list: a `**Date:**` that carries no UTC
   offset (its age against the UTC clock cannot be computed; the audit always
   writes `datetime.now(UTC).isoformat()`, which carries one), a FAIL line
   with no closing `]`, and a FAIL line with nothing after `<owner>/`. Each is
   tested through `main`.
3. Tests beyond the order's (a) to (h): the name, not the mtime, decides the
   newest report; `main([])` over an empty `AUDIT_DIR` fails before any `gh`
   call; duplicates are dropped and a report with no FAIL line gives empty
   lists; an unreadable `--from-audit` path and an unparseable date are
   refused. The refusals of (d) run both as the order gives them,
   `main(["--from-audit", path])`, and with `--apply`, where the server's
   empty PUT and PATCH records also prove nothing was sent.
4. The test-first run (`test-first-3166.txt`, 18 failed of 18) was made before
   the two malformed-line refusals and the `--apply` half of (d) were added.
   Those 9 added cases call `main` with `--from-audit`, which on the old code
   exits 2 in argparse before any case-specific line, as the 8 logged `main`
   cases with that flag did.
