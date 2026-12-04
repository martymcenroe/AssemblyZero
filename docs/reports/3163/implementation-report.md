# Implementation report: batch D49 (issues 3163, 3164, 3165)

Base: origin/main 15a9e17b, the tip the order was written at; it had not
moved when the worktree was cut. Worktree `../AssemblyZero-3163`, branch
`3163-d49-fix-branch-protections-review-count-branch-once-full-readback`.
Every line range the order gives for `tools/fix_branch_protections.py` (460
lines), the two existing test files, standard 0016 and the governance audit
held at the tip.

Full unit suite: 17756 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 14m 54s (`full-suite.txt`), run by the lander in this worktree after rebasing the branch onto origin/main 3af69954; the commit hashes below are the builder's, from before that rebase.

The tool was never run, in any mode. It is proven by reading its code and by
`tests/unit/test_fix_branch_protections_3163_3164_3165.py`, which drives its
functions against fakes only (see the test report).

## Commits (one per step, in the order's sequence)

1. `60d13ffc` step 1, issue 3164: the branch is resolved once per repo; the
   four existing-test setup edits; the new test file's harness and its 3164
   section; these two reports.
2. `e7b9b2c8` step 2, issue 3163: the payload is the module constant
   `PROTECTION_PAYLOAD` asking for one approving review; the docstring, the
   dry-run preview and the success detail follow it; the 3163 test section.
3. `425a2913` step 3, issue 3165: `protection_mismatches` and the read-back
   that compares every field of `PROTECTION_PAYLOAD`; the 3165 test section.
4. Step 4: these two reports with the audit and ruff figures.

## Audit tests and ruff

The three audit tests (`tests/unit/test_fail_open_audit.py`,
`tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py`)
pass, 108, with no baseline changed. `ruff check` finds nothing in the four
touched files, and nothing in origin/main's copies of the three existing ones.
No new `except` was added; the mismatch branch prints `ERROR:` and alerts.

## What the next apply run changes

The next `--apply` run of the tool will set the default branch of each
repository in `REPOS_NO_PROTECTION` to require one approving review before a
pull request merges, where the tool used to send zero; every other protection
field it sends is unchanged.

Not measured: whether each of those repositories has the auto-reviewer
installed, which decides whether that approval can arrive without a person.

## Issue 3163: one approving review, held once

Before building it, the two sources the order names were read at the tip and
agree with each other and with the order: standard 0016 section 3, line 188,
`required_pull_request_reviews.required_approving_review_count` is `1` under
"Every repo MUST have these branch protection settings on `main`" (184); the
governance audit's `CANONICAL["required_approving_review_count"]`
(`tools/test_governance_system.py` 65) is `1`.

The payload moved out of `set_branch_protection` to the module constant
`PROTECTION_PAYLOAD: dict[str, Any]`, beside the two repo lists as the sibling
tool's `TARGET_CONFIG` is, with `required_approving_review_count` `1` and a
comment citing standard 0016 section 3. `"strict": REQUIRED_STATUS_CHECKS_STRICT`
is spelled as before, so the 3222 AST walk still finds it.
`set_branch_protection` sends the constant. The dry-run preview prints
`json.dumps(PROTECTION_PAYLOAD, sort_keys=True)` in place of the hand-written
string, so the preview and the PUT cannot differ. The docstring's list now
names the standard and ends "and require one approving review". The success
detail names the review count, read from the constant.

The issue's alternative (keep 0 and say in the docstring that these repos have
no auto-reviewer) was not built: the standard makes no exception. The count is
held in this tool, not moved into `tools/_branch_protection.py` (the order's
Decisions 1).

## Issue 3165: the read-back compares every field it sent

`protection_mismatches(sent, read) -> list[str]` walks the payload and returns
one line per field that differs, `"<path>: sent <x>, read <y>"`, by one rule
per value type: a top-level bool is compared with `read[key]["enabled"]`;
`None` requires the key absent or null; a dict compares each of its keys with
the same key of `read[key]`, a list there requiring every sent element in the
read list and any other value the same type and value (so `True` does not pass
for `1`); any other type is `"<path>: no read-back rule"`. A read-back that is
not a dict, or a key missing at any level, is a mismatch and never an
exception; keys GitHub returns that were not sent are ignored. The walk is one
helper, `_field_checks`, which also gives the compared paths for the success
detail.

`verify_branch_protection` compares `PROTECTION_PAYLOAD` with the read-back:
success is `not mismatches`; the detail is `"matches the sent payload: "`
followed by the compared field paths, or the mismatch lines joined by `"; "`.
On a mismatch it prints `ERROR:` to stderr and calls `alert.alert_operator`,
as its two read-failure sites do. The old three-field reads are gone; the
JSON-error site is unchanged, its `try` now holding only `json.loads`. So the
`pr-sentinel / issue-reference` context, `strict`, the review count and
`restrictions` are now compared, and a field added to the payload is compared
without a code change.

## Issue 3164: the default branch is resolved once per repo

Requirement 1 (no guessed `"main"`) was already met at the tip:
`get_default_branch` alerts the operator and raises `RuntimeError` on a failed
lookup, and `main`'s outer `except` aborts the run with exit 1. It is unchanged
and pinned again by the new test of a failed lookup.

Requirement 2 is built. `set_branch_protection(repo, branch, pat)` and
`verify_branch_protection(repo, branch)` take the branch as a required
argument, in the sibling tool's `apply_protection(repo, default_branch, pat)`
order, and neither calls `get_default_branch`. The apply loop of `main`
resolves `branch = get_default_branch(repo)` once per repo, prints it in the
repo's header line (`[repo] default branch: <name>`), and passes it to both
calls. The dry-run loop already resolved once and is unchanged.

The issue's suggested `None` return and per-repo failed `FixResult` were not
built (the order's Decisions 3): a failed lookup stays a raise that aborts the
batch, as landed for issue 4050 and pinned by its test.

Existing tests changed in setup only, as the order names them:
`test_branch_protection_strict_3222.py` 164 passes `"main"`;
`test_utility_tools_loud_failure_4085.py` 585 and 602 pass `"main"`, and the
with-blocks of sites 4 and 6 patch `get_default_branch` to return `"main"`.
No assertion changed.

## Not built

The issue's `None`-returning `get_default_branch` and a per-repo
lookup-failure `FixResult`; a shared review-count constant in
`tools/_branch_protection.py`; any change to `tools/new_repo.py`,
`tools/remediate_fleet_branch_protection.py` or the governance audit; the two
repo lists and their source (work order D50); the wiki phase; a remediation
pass over repos already protected with 0 reviews.

## Not measured

Each needs the classic PAT or live GitHub, which this batch does not use:
whether 0 reviews was ever applied to any repo; whether any target repo has
both `main` and `master`; whether a PUT ever landed without the context (past
`fix-*.md` reports were not read for `checks=[]` rows); whether each target
repo has the auto-reviewer installed; GitHub's live protection response.

## Shared files

Before the first edit, a fixed-string search of the queue's `work-order-d*.md`
files for `fix_branch_protections` found only work orders D49 and D50.

## Departures from the order

1. The autouse fixture also points `HOME` at an empty folder in `tmp_path`.
   Reason: the brief for this batch says no test reaches the real home
   folder; nothing in the tool reads it once the fakes are in place, and this
   makes that hold by construction.
2. The autouse fixture sets `REPOS_NO_PROTECTION` to `["repo-a"]` and
   `REPOS_WIKI_CONTENT` to `[]` for every test, rather than each test setting
   them. Reason: no test can then reach the tool's real repo lists, even one
   that forgets to set them, the same reasoning the order gives for installing
   every fake in one fixture.
3. The new file has one test the order does not list,
   `test_harness_path_holds_only_the_fake_gh`, which asserts `PATH` is the
   fake's folder and that folder holds only `gh`. Reason: it pins the harness
   property every other test relies on.
4. Test 3164 (a) also asserts that `main(["--apply"])` returns 0. Reason: the
   run writes and verifies one repo against a read-back that matches, so a
   non-zero exit would be a defect the three listed assertions would miss.
5. The 3165 section has two cases the order does not list: a read-back whose
   review count is `True` (`true-does-not-pass-for-1`), and
   `test_3165_a_matching_read_back_names_the_compared_fields`, which checks
   the success detail starts `matches the sent payload` and names each
   compared path. Reason: the order states both rules (same type, not only
   equal value; the success detail lists the compared paths) and lists no
   test that fails without them.
6. A read-back that is not a dict yields the line
   `"(read-back): read <type>, not an object"`. Reason: the order requires a
   mismatch there but gives no path for it, since no field was reached.
