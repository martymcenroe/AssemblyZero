#!/usr/bin/env python3
"""Land a staged workflow file into .github/workflows/ via the in-process classic PAT.

Issue #1882. Generic replacement for the per-repo one-shot landers. The target
repository, file paths, and issue number are RUN-TIME arguments, so no target
name is written into this repo -- which matters because this repo is public and
some targets are not (universal CLAUDE.md, "Private-Repo Names Stay Off Public
Surfaces").

## Why a lander exists at all

The fine-grained PAT every agent session uses cannot push files under
`.github/workflows/` -- it lacks the `workflow` scope, and that exclusion is
load-bearing (ADR-0216 section 1: without it an agent could edit its own
pr-sentinel workflow to disable governance). So a workflow file is staged
somewhere pushable (conventionally `docs/ci/`) and moved into place here,
through the GitHub Contents API, using the admin-scope classic PAT that this
process gpg-decrypts in-heap per ADR-0216 (#959). The PAT lives only as a local
variable inside the `with classic_pat_session()` block, is consumed by
`requests` directly, and never reaches env, argv, disk, or a log.

## What it does (idempotent -- safe to re-run)

  1. If the destination already exists on main -> report + exit 0, unless
     --replace is given (#3606); with it, exit 0 only when main already holds
     exactly the staged text.
  2. Read the staged file from the target repo over the Contents API. Read from
     GitHub, never from a local working tree: bytes on GitHub are already
     LF-normalized, which sidesteps the CRLF hazard entirely (root CLAUDE.md
     gotcha 3 -- the Contents API stores bytes verbatim, so submitting a
     CRLF-checked-out file flips the whole file's line endings on origin).
  3. Create the branch from main.
  4. PUT the workflow file at its destination on that branch, unless the branch
     already holds exactly the staged text (#4699): a rerun then adds no commit
     and starts no second run.
  5. DELETE the staged copy on the same branch, so the repo does not carry two
     versions that can drift (--keep-staged opts out).
  6. Open a PR ("Closes #<issue>"), WAIT for the workflow run to CONCLUDE, and
     report it.
  7. Squash-merge, delete the remote branch, and bring the local primary
     checkout (`<Projects root>/<repo>`) to `origin/main` via `git fetch origin`
     and `git merge --ff-only origin/main` when it is already on `main` (#4732).

The wait in step 6 has two parts (#4699). A run must APPEAR within forty polls
fifteen seconds apart, about ten minutes; if none does, the run did not start.
Once a run is seen, the wait does not end on a poll count: it lasts until the
run completes, polling less often as it goes, bounded only by a six-hour
ceiling, GitHub's own limit for a job on a hosted runner. A full test run in a
large repository takes ten to twelve minutes, and the first version of this
wait reported such a run, still going, as one that never started. Ctrl-C ends
the wait; a run seen and not finished is then reported as still running, with
its URL, and a rerun of the same command waits on it again.

Step 6 deliberately waits rather than merging as soon as GitHub reports
`unstable`. A PR that *installs* a check is the first real exercise of that
check -- for `pull_request` events GitHub evaluates the workflow from the merge
ref -- so merging without reading the result installs an instrument and never
looks at it. Refuses to merge on red unless --merge-on-red is given.

The run is identified by the WORKFLOW name, parsed from the file's own
top-level `name:`, and polled via /actions/runs. Not by check-run name: those
are keyed by JOB, so waiting for a workflow name against them never matches and
silently reports "never registered" while the run is failing (#1913).

## Usage

RUN THIS YOURSELF in your own Git Bash -- never via an agent's Bash tool, per
the _pat_session operational rule: a Python process spawned by an agent is the
agent's child, and its heap is theoretically readable while the PAT is in scope.

    # from the AssemblyZero checkout
    poetry run python tools/land_staged_workflow.py \
        --repo <REPO> --issue <N> \
        --staged docs/ci/tests.yml \
        --workflow .github/workflows/tests.yml

Add --dry-run to print the plan without credentials or writes.

Requires ~/.secrets/classic-pat.gpg (one-time setup in the _pat_session
docstring) and gpg-agent default-cache-ttl 0, so a sibling's silent decrypt
attempt surfaces pinentry.
"""

from __future__ import annotations

import argparse
import base64
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import requests

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _pat_session import classic_pat_session

from assemblyzero.core import alert

GH_API = "https://api.github.com"
DEFAULT_OWNER = "martymcenroe"
HTTP_TIMEOUT_S = 30
GIT_TIMEOUT_S = 60
MERGE_POLL_ATTEMPTS = 30
MERGE_POLL_SLEEP_S = 10
# The budget for a run to APPEAR, and only that (#4699).
CHECK_POLL_ATTEMPTS = 40
CHECK_POLL_SLEEP_S = 15
# Once a run is seen: the interval grows from 15 s by half again each poll, to
# a cap, and the wait is bounded only by GitHub's six-hour limit on a job on a
# hosted runner. A run that finishes 12 minutes after it is seen costs 14 polls.
RUN_POLL_START_S = 15
RUN_POLL_FACTOR = 1.5
RUN_POLL_CAP_S = 60
RUN_WAIT_CEILING_S = 6 * 60 * 60


class WaitResult(NamedTuple):
    """How the wait for a workflow run ended (#4699).

    `conclusion` is GitHub's conclusion for a completed run, "no_run" when no
    run appeared within the appearance budget, or "in_progress" when a run was
    seen and had not completed when the wait ended (Ctrl-C, or the ceiling).
    `url` is the run's page whenever a run was seen.
    """

    conclusion: str
    url: str | None = None


def _headers(pat: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {pat}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _repo_url(cfg: argparse.Namespace, suffix: str) -> str:
    return f"{GH_API}/repos/{cfg.owner}/{cfg.repo}/{suffix}"


def get_file(pat: str, cfg: argparse.Namespace, path: str, ref: str) -> dict | None:
    """Return the Contents-API record for `path` at `ref`, or None if absent."""
    r = requests.get(
        _repo_url(cfg, f"contents/{path}"),
        params={"ref": ref},
        headers=_headers(pat),
        timeout=HTTP_TIMEOUT_S,
    )
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.json()


def strip_header_comment(text: str) -> str:
    """Drop leading `#` comment lines and any blank lines that follow them.

    A staged workflow typically opens with a comment explaining why it lives in
    the staging directory. That explanation stops being true the moment the file
    lands, so it should not travel with it.
    """
    lines = text.splitlines(keepends=True)
    i = 0
    while i < len(lines) and lines[i].lstrip().startswith("#"):
        i += 1
    while i < len(lines) and not lines[i].strip():
        i += 1
    return "".join(lines[i:])


def read_staged(pat: str, cfg: argparse.Namespace) -> str:
    rec = get_file(pat, cfg, cfg.staged, "main")
    if rec is None:
        msg = (
            f"staged file {cfg.staged} not found on {cfg.owner}/{cfg.repo}@main -- "
            f"nothing to land"
        )
        alert.alert_operator(
            what=f"read staged workflow {cfg.staged} from {cfg.owner}/{cfg.repo}@main",
            where="tools/land_staged_workflow.py read_staged",
            cause=msg,
            consequence="workflow landing aborted with exit code 1",
            repo=cfg.repo,
        )
        raise SystemExit(msg)
    text = base64.b64decode(rec["content"]).decode("utf-8")
    if cfg.strip_header_comment:
        text = strip_header_comment(text)
    return text


def landing_action(live: str | None, staged: str, replace: bool) -> str:
    """What to do given the destination's text on main (None if absent) (#3606).

    Returns "add", "replace", "exists" (present and --replace not given: the
    original behavior, nothing written) or "identical" (--replace, and main
    already carries exactly the staged text: nothing to write, so a re-run is
    idempotent).
    """
    if live is None:
        return "add"
    if not replace:
        return "exists"
    return "identical" if live == staged else "replace"


def _verb(cfg: argparse.Namespace) -> str:
    return "update" if getattr(cfg, "replace", False) else "add"


def _closes(cfg: argparse.Namespace) -> str:
    """What a commit closes: `#<issue>`, unless the caller set `cfg.closes` to a reference
    into another repository (the plan lander's `issue_repo`, #4725)."""
    return getattr(cfg, "closes", None) or f"#{cfg.issue}"


def main_sha(pat: str, cfg: argparse.Namespace) -> str:
    r = requests.get(
        _repo_url(cfg, "git/ref/heads/main"), headers=_headers(pat), timeout=HTTP_TIMEOUT_S
    )
    r.raise_for_status()
    return r.json()["object"]["sha"]


def ensure_branch(pat: str, cfg: argparse.Namespace, sha: str) -> None:
    r = requests.post(
        _repo_url(cfg, "git/refs"),
        headers=_headers(pat),
        json={"ref": f"refs/heads/{cfg.branch}", "sha": sha},
        timeout=HTTP_TIMEOUT_S,
    )
    if r.status_code == 422 and "already exists" in r.text.lower():
        cmp = requests.get(
            _repo_url(cfg, f"compare/{sha}...{cfg.branch}"),
            headers=_headers(pat),
            timeout=HTTP_TIMEOUT_S,
        )
        cmp.raise_for_status()
        status = cmp.json().get("status", "")
        if status not in ("identical", "ahead"):
            cause = (
                f"existing branch {cfg.branch} has compare status {status!r} "
                f"against main {sha[:8]}; refusing to reuse stale/diverged branch"
            )
            alert.alert_operator(
                what=f"verify existing branch {cfg.branch} in {cfg.owner}/{cfg.repo}",
                where="tools/land_staged_workflow.py ensure_branch",
                cause=cause,
                consequence="refusing to reuse stale branch; workflow landing aborted",
                repo=cfg.repo,
            )
            raise RuntimeError(cause)
        print(f"  branch {cfg.branch} already exists (status={status}) -- reusing")
        return
    r.raise_for_status()
    print(f"  created branch {cfg.branch} @ {sha[:8]}")


def put_workflow(pat: str, cfg: argparse.Namespace, content: str) -> bool:
    """Commit `content` at the destination on the branch; False when no commit was needed.

    A rerun after a stopped wait finds the branch already holding the staged
    text. A PUT then would add a commit and start a second run of the workflow
    for nothing, so it is skipped (#4699).
    """
    existing = get_file(pat, cfg, cfg.workflow, cfg.branch)
    if existing and base64.b64decode(existing["content"]).decode("utf-8") == content:
        print(f"  {cfg.workflow} on {cfg.branch} already holds the staged text -- no commit")
        return False
    payload: dict[str, object] = {
        "message": f"ci: {_verb(cfg)} {Path(cfg.workflow).name} (Closes {_closes(cfg)})",
        "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        "branch": cfg.branch,
    }
    if existing:
        payload["sha"] = existing["sha"]  # re-run against a half-finished branch
    r = requests.put(
        _repo_url(cfg, f"contents/{cfg.workflow}"),
        headers=_headers(pat),
        json=payload,
        timeout=HTTP_TIMEOUT_S,
    )
    r.raise_for_status()
    print(f"  committed {cfg.workflow} on {cfg.branch}")
    return True


def delete_staged(pat: str, cfg: argparse.Namespace) -> None:
    staged = get_file(pat, cfg, cfg.staged, cfg.branch)
    if staged is None:
        print(f"  {cfg.staged} already absent on {cfg.branch} -- nothing to remove")
        return
    r = requests.delete(
        _repo_url(cfg, f"contents/{cfg.staged}"),
        headers=_headers(pat),
        json={
            "message": f"chore: drop staged copy now that it is live (Closes #{cfg.issue})",
            "sha": staged["sha"],
            "branch": cfg.branch,
        },
        timeout=HTTP_TIMEOUT_S,
    )
    r.raise_for_status()
    print(f"  removed staged {cfg.staged} on {cfg.branch}")


def open_pr(pat: str, cfg: argparse.Namespace) -> int:
    r = requests.get(
        _repo_url(cfg, "pulls"),
        params={"head": f"{cfg.owner}:{cfg.branch}", "state": "open"},
        headers=_headers(pat),
        timeout=HTTP_TIMEOUT_S,
    )
    r.raise_for_status()
    if r.json():
        num = r.json()[0]["number"]
        print(f"  reusing open PR #{num}")
        return num

    body = (
        f"Closes #{cfg.issue}\n\n"
        f"Moves the workflow staged at `{cfg.staged}` into `{cfg.workflow}`"
        + ("" if cfg.keep_staged else ", and removes the staged copy so the repo "
           "does not carry two versions that can drift")
        + ".\n\n"
        "Landed via the classic-PAT Contents API (ADR-0216) because the "
        "fine-grained PAT every agent session uses cannot push under "
        "`.github/workflows/` -- it lacks the `workflow` scope, and that "
        "exclusion is load-bearing.\n\n"
        "This PR is itself the first exercise of the check it "
        "installs: for `pull_request` events the workflow is evaluated from the "
        "merge ref, so it runs here before the merge.\n"
    )
    r = requests.post(
        _repo_url(cfg, "pulls"),
        headers=_headers(pat),
        json={
            "title": f"ci: {_verb(cfg)} {Path(cfg.workflow).name} (Closes #{cfg.issue})",
            "head": cfg.branch,
            "base": "main",
            "body": body,
        },
        timeout=HTTP_TIMEOUT_S,
    )
    r.raise_for_status()
    num = r.json()["number"]
    print(f"  opened PR #{num}")
    return num


def head_sha(pat: str, cfg: argparse.Namespace, num: int) -> str:
    r = requests.get(_repo_url(cfg, f"pulls/{num}"), headers=_headers(pat), timeout=HTTP_TIMEOUT_S)
    r.raise_for_status()
    return r.json()["head"]["sha"]


def workflow_name(content: str, override: str | None) -> str:
    """The workflow's own top-level `name:` -- derived, not guessed (#1913).

    The first version of this tool asked the caller for a check name and matched
    it against check-RUN names. Those are different namespaces: a check run is
    named after the JOB, while `name:` at the top of the file names the
    WORKFLOW. Polling a workflow name against check-run names never matched, and
    the tool then printed "never registered" while the run was actually failing.

    Since this tool already reads the YAML, the name is right there. Parsed by
    prefix match rather than adding a YAML dependency: only the top-level,
    column-zero `name:` is wanted, which is exactly what this finds.
    """
    if override:
        return override
    for line in content.splitlines():
        if line.startswith("name:"):
            return line.split(":", 1)[1].strip().strip("'\"")
    msg = (
        "no top-level `name:` found in the workflow -- pass --check to name it explicitly"
    )
    alert.alert_operator(
        what="parse top-level workflow name before landing",
        where="tools/land_staged_workflow.py workflow_name",
        cause=msg,
        consequence="workflow landing aborted before writing branch or PR",
    )
    raise SystemExit(msg)


def latest_run(pat: str, cfg: argparse.Namespace, sha: str, name: str) -> dict | None:
    """The newest run of the named WORKFLOW on `sha`, or None if there is none yet."""
    r = requests.get(
        _repo_url(cfg, "actions/runs"),
        params={"head_sha": sha, "per_page": 50},
        headers=_headers(pat),
        timeout=HTTP_TIMEOUT_S,
    )
    r.raise_for_status()
    runs = [w for w in r.json().get("workflow_runs", []) if w.get("name") == name]
    return max(runs, key=lambda w: w["created_at"]) if runs else None


def wait_for_workflow(
    pat: str,
    cfg: argparse.Namespace,
    sha: str,
    name: str,
    *,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
) -> WaitResult:
    """Wait for the named WORKFLOW run on `sha` and return how the wait ended.

    Uses /actions/runs rather than /commits/{sha}/check-runs for two reasons
    (#1913): check runs are keyed by job name, not workflow name; and the
    check-runs endpoint returns 403 for fine-grained PATs on some repos while
    this one does not, which is what forced the original diagnosis onto this
    endpoint anyway.

    Two waits, with different bounds (#4699). Until a run appears, the budget
    is CHECK_POLL_ATTEMPTS polls; exhausting it returns "no_run", which then
    truly means no run started. Once a run is seen, no poll count ends the
    wait: it returns the run's conclusion when it completes, or "in_progress"
    with the run's URL if the ceiling passes or the operator presses Ctrl-C.
    The first version had one budget for both, and reported a run still going
    after ten minutes as "no_run".

    Never raises on a red result -- a failing check is information the caller
    acts on, not an error here. A Ctrl-C before any run appears propagates.
    """
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    seen: dict | None = None
    try:
        for i in range(1, CHECK_POLL_ATTEMPTS + 1):
            run = latest_run(pat, cfg, sha, name)
            if run is None:
                print(f"  [{i}/{CHECK_POLL_ATTEMPTS}] {name}: no run for this commit yet")
                sleep(CHECK_POLL_SLEEP_S)
                continue
            seen = run
            if run["status"] == "completed":
                print(f"  [{i}/{CHECK_POLL_ATTEMPTS}] {name}: {run['conclusion']}")
                return WaitResult(run["conclusion"] or "unknown", run.get("html_url"))
            print(f"  {name}: run seen, {run['status']} -- {run.get('html_url')}")
            break
        else:
            return WaitResult("no_run")

        started = clock()
        deadline = started + RUN_WAIT_CEILING_S
        interval: float = RUN_POLL_START_S
        while (left := deadline - clock()) > 0:
            sleep(min(interval, left))
            interval = min(interval * RUN_POLL_FACTOR, RUN_POLL_CAP_S)
            run = latest_run(pat, cfg, sha, name) or seen
            seen = run
            minutes = int((clock() - started) // 60)
            if run["status"] == "completed":
                print(f"  {name}: {run['conclusion']} after {minutes} min")
                return WaitResult(run["conclusion"] or "unknown", run.get("html_url"))
            print(f"  {name}: {run['status']}, {minutes} min since it was seen")
        return WaitResult("in_progress", seen.get("html_url"))
    except KeyboardInterrupt:
        if seen is None:
            raise
        print(f"\n  stopped by Ctrl-C while `{name}` was still running")
        return WaitResult("in_progress", seen.get("html_url"))


def report_wait(
    result: WaitResult, cfg: argparse.Namespace, name: str, num: int, target: str
) -> bool:
    """Say how the wait ended; True only when the merge may go ahead.

    A run still in progress never merges, --merge-on-red included: there is no
    result yet to override (#4699).
    """
    conclusion = result.conclusion
    if conclusion == "success":
        print("  green on its first run.")
        return True
    if conclusion == "in_progress":
        print(
            f"  Workflow `{name}` is STILL RUNNING: it started and has not finished.\n"
            f"    {result.url}\n"
            f"  Nothing is merged. The branch and PR #{num} are untouched. Rerun this\n"
            f"  same command to wait on it again: the branch already holds the\n"
            f"  workflow, so the rerun adds no commit and starts no second run.",
            file=sys.stderr,
        )
        return False
    if conclusion == "no_run":
        msg = (
            f"  No `{name}` run appeared for this commit within the poll budget.\n"
            f"  This means the run did not START -- it does NOT mean the workflow\n"
            f"  passed or failed. Check that Actions is enabled and the trigger\n"
            f"  matches. The branch and PR #{num} exist and are untouched."
        )
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what=f"wait for workflow `{name}` on {target} PR #{num}",
            where="tools/land_staged_workflow.py report_wait",
            cause=f"no `{name}` workflow run appeared within poll budget",
            consequence=f"PR #{num} left unmerged; exiting 1",
            repo=target,
        )
        return False
    if cfg.merge_on_red:
        print(f"  Workflow `{name}` concluded `{conclusion}`; merging anyway (--merge-on-red).")
        return True
    print(
        f"  Workflow `{name}` concluded `{conclusion}`. NOT merging.\n"
        f"  The workflow landed on the branch and PR #{num} is open, so the\n"
        f"  failure is visible and fixable there. Inspect the failing job with:\n"
        f"    gh run list --repo {target} --branch {cfg.branch}\n"
        f"  Re-run with --merge-on-red to override.",
        file=sys.stderr,
    )
    alert.alert_operator(
        what=f"verify workflow `{name}` on {target} PR #{num}",
        where="tools/land_staged_workflow.py report_wait",
        cause=f"workflow `{name}` concluded {conclusion!r}",
        consequence=f"PR #{num} not merged; exiting 1",
        repo=target,
    )
    return False


def wait_mergeable(pat: str, cfg: argparse.Namespace, num: int) -> bool:
    for i in range(1, MERGE_POLL_ATTEMPTS + 1):
        r = requests.get(
            _repo_url(cfg, f"pulls/{num}"), headers=_headers(pat), timeout=HTTP_TIMEOUT_S
        )
        r.raise_for_status()
        state = r.json().get("mergeable_state")
        print(f"  [{i}/{MERGE_POLL_ATTEMPTS}] mergeable_state={state}")
        if state in ("clean", "unstable"):
            # `unstable` = mergeable, but a NON-required check is pending or
            # failing. A newly installed check is not yet required, so it parks
            # the PR here. Required review and pr-sentinel are already satisfied
            # by this point, and the caller has separately inspected the check's
            # own conclusion.
            return True
        if state == "dirty":
            return False
        time.sleep(MERGE_POLL_SLEEP_S)
    return False


def merge_pr(pat: str, cfg: argparse.Namespace, num: int) -> None:
    r = requests.put(
        _repo_url(cfg, f"pulls/{num}/merge"),
        headers=_headers(pat),
        json={"merge_method": "squash"},
        timeout=HTTP_TIMEOUT_S,
    )
    r.raise_for_status()
    print(f"  merged PR #{num}")


def delete_branch(pat: str, cfg: argparse.Namespace) -> None:
    r = requests.delete(
        _repo_url(cfg, f"git/refs/heads/{cfg.branch}"),
        headers=_headers(pat),
        timeout=HTTP_TIMEOUT_S,
    )
    if r.status_code in (204, 404):
        print(f"  cleaned up remote branch {cfg.branch}")
        return
    print(
        f"ERROR: failed deleting remote branch {cfg.branch} "
        f"(HTTP {r.status_code}): {r.text[:200]}",
        file=sys.stderr,
    )
    alert.alert_operator(
        what=f"delete remote branch {cfg.branch} in {cfg.owner}/{cfg.repo}",
        where="tools/land_staged_workflow.py delete_branch",
        cause=f"HTTP {r.status_code}: {r.text[:200]}",
        consequence="remote branch cleanup failed",
        repo=cfg.repo,
    )
    r.raise_for_status()


class CheckoutResult(NamedTuple):
    """Outcome of bringing a target's local primary checkout to origin/main (#4732).

    `status` is one of:
      - "fast-forwarded": local `main` moved via `--ff-only` (`detail` is `<old7>..<new7>`)
      - "already": local `main` already equalled `origin/main`
      - "skipped": checkout absent, not a git checkout, or on another branch (does not fail exit)
      - "failed": fetch failed, or fast-forward refused / local main ahead (fails exit)
    """

    repo: str
    path: Path
    status: str
    detail: str = ""

    def format_line(self) -> str:
        if self.status == "fast-forwarded":
            return f"checkout {self.path}: fast-forwarded {self.detail}"
        if self.status == "already":
            return f"checkout {self.path}: already at origin/main"
        return f"checkout {self.path}: left behind -- {self.detail}"


def default_projects_root() -> Path:
    """The first configured Projects root (#4732, #4774)."""
    from assemblyzero.core.projects_root import projects_roots

    return projects_roots()[0]


def checkout_path(
    repo: str, projects_root: Path | list[Path] | None = None
) -> Path:
    """Locate `<repo>` across all configured Projects roots when `projects_root` is None (#4774)."""
    from assemblyzero.core.projects_root import locate_repo

    if projects_root is None:
        return locate_repo(repo)
    if isinstance(projects_root, list):
        return locate_repo(repo, roots=projects_root)
    return projects_root / repo


def _first_error_line(stderr: str, stdout: str, rc: int) -> str:
    for stream in (stderr, stdout):
        for line in stream.splitlines():
            stripped = line.strip()
            if stripped:
                return stripped
    return f"git exited {rc}"


def _run_git(checkout: Path, *args: str) -> tuple[int, str, str]:
    try:
        p = subprocess.run(
            ["git", "-C", str(checkout), *args],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=GIT_TIMEOUT_S,
        )
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"git timed out after {GIT_TIMEOUT_S}s"
    except OSError as exc:
        return 126, "", str(exc)


def sync_local_checkout(repo: str, projects_root: Path | None = None) -> CheckoutResult:
    """Bring `<Projects root>/<repo>` to `origin/main` via `--ff-only` when on `main` (#4732).

    Never switches branch, never stashes, never resets, never rebases.
    """
    path = checkout_path(repo, projects_root)
    if not path.is_dir():
        return CheckoutResult(repo, path, "skipped", "checkout absent")
    if not (path / ".git").exists():
        return CheckoutResult(repo, path, "skipped", "not a git checkout")
    rc_wt, out_wt, _ = _run_git(path, "rev-parse", "--is-inside-work-tree")
    if rc_wt != 0 or out_wt != "true":
        return CheckoutResult(repo, path, "skipped", "not a git checkout")
    rc_br, branch, err_br = _run_git(path, "branch", "--show-current")
    if rc_br != 0:
        return CheckoutResult(repo, path, "skipped", _first_error_line(err_br, branch, rc_br))
    if branch != "main":
        reason = f"on branch {branch}, not main" if branch else "detached HEAD, not main"
        return CheckoutResult(repo, path, "skipped", reason)
    rc_old, old_full, err_old = _run_git(path, "rev-parse", "HEAD")
    if rc_old != 0:
        return CheckoutResult(repo, path, "failed", _first_error_line(err_old, old_full, rc_old))
    _, old7, _ = _run_git(path, "rev-parse", "--short=7", "HEAD")
    rc_fetch, out_fetch, err_fetch = _run_git(path, "fetch", "origin")
    if rc_fetch != 0:
        return CheckoutResult(repo, path, "failed", _first_error_line(err_fetch, out_fetch, rc_fetch))
    rc_ff, out_ff, err_ff = _run_git(path, "merge", "--ff-only", "origin/main")
    if rc_ff != 0:
        return CheckoutResult(repo, path, "failed", _first_error_line(err_ff, out_ff, rc_ff))
    rc_new, new_full, err_new = _run_git(path, "rev-parse", "HEAD")
    rc_orig, orig_full, err_orig = _run_git(path, "rev-parse", "origin/main")
    if rc_new != 0 or rc_orig != 0:
        err = err_new if rc_new != 0 else err_orig
        return CheckoutResult(repo, path, "failed", _first_error_line(err, "", rc_new or rc_orig))
    if new_full != orig_full:
        _, ahead, _ = _run_git(path, "rev-list", "--count", "origin/main..HEAD")
        return CheckoutResult(
            repo,
            path,
            "failed",
            f"local main is {ahead or '1+'} commit(s) ahead of origin/main",
        )
    if new_full == old_full:
        return CheckoutResult(repo, path, "already", "")
    _, new7, _ = _run_git(path, "rev-parse", "--short=7", "HEAD")
    return CheckoutResult(repo, path, "fast-forwarded", f"{old7}..{new7}")


def print_checkout_summary(results: list[CheckoutResult]) -> bool:
    """Print summary of checkouts not brought to origin/main; True iff any failed (#4732)."""
    left_behind = [r for r in results if r.status in ("skipped", "failed")]
    if left_behind:
        print("\nCheckouts not brought to origin/main:")
        for r in left_behind:
            print(f"  {r.path}: {r.detail}")
    return any(r.status == "failed" for r in results)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", required=True, help="Target repository name.")
    ap.add_argument("--issue", required=True, type=int, help="Issue the PR closes.")
    ap.add_argument("--staged", required=True, help="Staged path, e.g. docs/ci/tests.yml")
    ap.add_argument("--workflow", required=True, help="Destination under .github/workflows/")
    ap.add_argument("--owner", default=DEFAULT_OWNER)
    ap.add_argument("--branch", default=None, help="Default: ci/staged-workflow-<issue>")
    ap.add_argument(
        "--check",
        default=None,
        help="Override the workflow name to wait for. Default: parsed from the "
             "workflow file's own top-level `name:` (#1913).",
    )
    ap.add_argument(
        "--strip-header-comment",
        action="store_true",
        help="Drop leading # comments (a staging preamble that stops being true once landed).",
    )
    ap.add_argument("--keep-staged", action="store_true", help="Do not remove the staged copy.")
    ap.add_argument(
        "--replace",
        action="store_true",
        help="Update a destination that already exists on main (#3606). "
             "Without it an existing destination ends the run with nothing written.",
    )
    ap.add_argument(
        "--merge-on-red",
        action="store_true",
        help="Merge even if the installed check fails. Default is to stop and report.",
    )
    ap.add_argument("--dry-run", action="store_true", help="Print the plan; no credentials, no writes.")
    cfg = ap.parse_args(argv)
    if cfg.branch is None:
        cfg.branch = f"ci/staged-workflow-{cfg.issue}"
    return cfg


def main(
    argv: list[str] | None = None,
    *,
    projects_root: Path | None = None,
    session: Callable | None = None,
) -> int:
    cfg = parse_args(argv)
    target = f"{cfg.owner}/{cfg.repo}"
    session = session or classic_pat_session

    if cfg.dry_run:
        print("DRY-RUN -- no credentials requested, no writes performed.\n")
        print(f"  target   : {target}")
        print(f"  read     : {cfg.staged} @ main")
        print(f"  write    : {cfg.workflow} on branch {cfg.branch}")
        print(f"  mode     : {'replace an existing workflow' if cfg.replace else 'add (stops if it exists)'}")
        print(f"  staged   : {'kept' if cfg.keep_staged else 'removed in the same PR'}")
        print(f"  header   : {'stripped' if cfg.strip_header_comment else 'preserved'}")
        print(f"  PR       : Closes #{cfg.issue}, waits for workflow `{cfg.check or '<parsed from the file>'}`")
        print(f"  wait     : up to {CHECK_POLL_ATTEMPTS * CHECK_POLL_SLEEP_S // 60} min for the run to appear, "
              f"then until it finishes (Ctrl-C stops the wait; nothing merges)")
        print(f"  on red   : {'merge anyway' if cfg.merge_on_red else 'stop and report'}")
        print(f"  checkout : {checkout_path(cfg.repo, projects_root)} (would fast-forward main)")
        return 0

    def _finish_checkout() -> int:
        co = sync_local_checkout(cfg.repo, projects_root=projects_root)
        print(f"  {co.format_line()}")
        failed = print_checkout_summary([co])
        return 1 if failed else 0

    with session(reason=f"land {cfg.workflow} in {target}") as pat:
        live_rec = get_file(pat, cfg, cfg.workflow, "main")
        if live_rec and not cfg.replace:
            print(f"{cfg.workflow} already exists on {target}@main -- nothing to do. "
                  f"Pass --replace to update it.")
            return _finish_checkout()

        print(f"Landing {cfg.workflow} in {target} ...")
        content = read_staged(pat, cfg)
        print(f"  read {cfg.staged} ({len(content):,} chars)")
        live = base64.b64decode(live_rec["content"]).decode("utf-8") if live_rec else None
        if landing_action(live, content, cfg.replace) == "identical":
            print(f"{cfg.workflow} on {target}@main already matches {cfg.staged} -- nothing to do.")
            return _finish_checkout()
        name = workflow_name(content, cfg.check)
        ensure_branch(pat, cfg, main_sha(pat, cfg))
        put_workflow(pat, cfg, content)
        if not cfg.keep_staged:
            delete_staged(pat, cfg)
        num = open_pr(pat, cfg)

        print(f"Waiting for workflow `{name}` on PR #{num} ...")
        result = wait_for_workflow(pat, cfg, head_sha(pat, cfg, num), name)
        if not report_wait(result, cfg, name, num, target):
            return 1

        if not wait_mergeable(pat, cfg, num):
            print(
                f"ERROR: PR #{num} did not reach a mergeable state. Inspect it on GitHub; "
                f"the branch and file are committed.",
                file=sys.stderr,
            )
            alert.alert_operator(
                what=f"wait for {target} PR #{num} to become mergeable",
                where="tools/land_staged_workflow.py main",
                cause=f"PR #{num} never reached a mergeable state",
                consequence="workflow PR left unmerged; exiting 1",
                repo=target,
            )
            return 1
        merge_pr(pat, cfg, num)
        delete_branch(pat, cfg)
        print(f"Done. CI is live on {target}; #{cfg.issue} closed by the merge.")
    return _finish_checkout()


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in land_staged_workflow: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run land_staged_workflow CLI",
            where="tools/land_staged_workflow.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="workflow landing aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(_cli_entry())
