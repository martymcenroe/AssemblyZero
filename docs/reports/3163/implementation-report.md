# Implementation report: batch D49 (issues 3163, 3164, 3165)

Base: origin/main 15a9e17b, the tip the order was written at; it had not
moved when the worktree was cut. Worktree `../AssemblyZero-3163`, branch
`3163-d49-fix-branch-protections-review-count-branch-once-full-readback`.
Every line range the order gives for `tools/fix_branch_protections.py` (460
lines), the two existing test files, standard 0016 and the governance audit
held at the tip.

Full unit suite: SUITE_PENDING

The tool was never run, in any mode. It is proven by reading its code and by
`tests/unit/test_fix_branch_protections_3163_3164_3165.py`, which drives its
functions against fakes only (see the test report).

## Commits (one per step, in the order's sequence)

1. `60d13ffc` step 1, issue 3164: the branch is resolved once per repo; the
   four existing-test setup edits; the new test file's harness and its 3164
   section; these two reports.
2. Step 2, issue 3163: the payload is the module constant
   `PROTECTION_PAYLOAD` asking for one approving review; the docstring, the
   dry-run preview and the success detail follow it; the 3163 test section.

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
