"""Git operations for requirements workflow.

Encapsulates subprocess calls to git for committing and pushing files.

#1459 (this PR): LLD outputs now flow through a per-issue worktree + PR
rather than being committed directly to the target's current branch. The
new helpers `lld_worktree_path_for`, `setup_lld_worktree`, and
`commit_and_pr` mirror the impl-stage pattern at
`orchestrator/stages.py:493-532`. `commit_and_push` is kept for the
issue-workflow path which still commits to the operator's checkout.
"""

import logging
import os

from assemblyzero.core import merge_driver
from assemblyzero.utils.shell import run_command
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

#: What git writes, under LC_ALL=C, when origin does not carry the branch:
#: "fatal: couldn't find remote ref <branch>". An answer, not a failure: the
#: arc may not be pushed yet, and the local branch is the start point (#2684).
_NO_REMOTE_REF = "couldn't find remote ref"


class GitOperationError(Exception):
    """Raised when a git operation fails."""
    pass


def _head_sha(repo: Path | str) -> str:
    """The commit just made, read with ``git rev-parse --short HEAD`` (#3585).

    It used to be parsed out of ``git commit``'s summary line, which a root
    commit writes as ``[main (root-commit) abc1234]``, and left "" when the
    summary did not parse.
    """
    probe = run_command(
        ["git", "rev-parse", "--short", "HEAD"], cwd=str(repo),
        capture_output=True, text=True,
    )
    sha = (probe.stdout or "").strip()
    if probe.returncode != 0 or not sha:
        raise GitOperationError(
            f"committed in {repo}, and git rev-parse HEAD cannot name the "
            f"commit: rc={probe.returncode}, stderr: "
            f"{(probe.stderr or '').strip() or '(empty)'}"
        )
    return sha


def format_commit_message(workflow_type: str, issue_number: Optional[int] = None, slug: Optional[str] = None) -> str:
    """Format commit message based on workflow type.

    Args:
        workflow_type: Either "lld" or "issue"
        issue_number: Issue number (required for lld workflow)
        slug: Issue slug (required for issue workflow)

    Returns:
        Formatted commit message
    """
    if workflow_type == "lld":
        # Issue #238: LLDs reference, not close. The original issue stays open
        # through the implementation phase; the impl PR closes it. Preserved
        # across the worktree+PR rewire (#1459) — the LLD PR body uses
        # `No-Issue:` for pr-sentinel rather than `Closes #N`.
        return (
            f"docs: add LLD-{issue_number} via requirements workflow\n\n"
            f"Ref #{issue_number}"
        )
    else:  # issue
        return f"docs: add lineage for {slug} via requirements workflow"


def lld_worktree_path_for(target_repo: Path | str, issue_number: int) -> Path:
    """Return the worktree path for an LLD workflow run.

    Mirrors `orchestrator/artifacts.worktree_path_for` (impl stage) but with
    a `-lld` suffix so the LLD worktree is distinct from any later impl
    worktree for the same issue. See #1459.

    Lives under the target repo's gitignored `data/` since #2077; it used to be
    a sibling, which put a second directory per roll into `~/Projects`.

    Args:
        target_repo: Path to the target repository.
        issue_number: GitHub issue number.

    Returns:
        {target_repo}/data/worktrees/{issue_number}-lld
    """
    from assemblyzero.speedrun.worktrees import pipeline_worktree_path

    return pipeline_worktree_path(target_repo, issue_number, lld=True)


def mock_output_root(target_repo: Path | str, issue_number: int) -> Path:
    """Where a ``--mock`` LLD run writes everything it writes (#3510).

    A mock run cuts no worktree (#3512), so it has nowhere of its own to
    write; the checkout is not that place. This is under the target's
    gitignored ``data/``, beside the worktrees and the run records, and it
    mirrors the repo layout: ``docs/lld/active/``, ``docs/lld/lld-status.json``
    and ``docs/lineage/``.

    Returns:
        {target_repo}/data/mock-runs/{issue_number}-lld
    """
    return Path(target_repo) / "data" / "mock-runs" / f"{issue_number}-lld"


def lld_write_root(state: dict) -> Path:
    """The tree N5 writes the LLD and ``lld-status.json`` into (#3510).

    Never the operator's checkout. A mock run writes under
    :func:`mock_output_root`; a real run writes into the LLD worktree, which
    N0b normally cut already (reused here) and whose branch is the one the
    LLD PR is opened from.

    Raises:
        GitOperationError: If a real run's worktree cannot be cut.
    """
    target_repo = Path(state.get("target_repo", "."))
    issue_number = int(state.get("issue_number") or 0)
    if state.get("config_mock_mode"):
        return mock_output_root(target_repo, issue_number)
    base_branch = str(state.get("base_branch", "") or "")
    worktree_path, _branch = setup_lld_worktree(
        target_repo, issue_number, base_branch=base_branch,
    )
    return Path(worktree_path)


def lld_start_point(target_repo: Path | str, base_branch: str) -> str:
    """The ref the LLD worktree is cut from: ``origin/<base>`` when origin has it,
    else the local ``<base>`` (#2684). Fetches the branch first so the cut is
    the arc as it is now, not as the checkout last saw it.

    A repo with no ``origin`` remote has nothing to fetch, and an origin that
    does not carry the branch is answered by the local one (#2684); both are
    answers. A fetch that fails otherwise raises with git's stderr (#3585): it
    used to be ignored, and the worktree was cut from whatever stale
    ``origin/<base>`` was on disk.

    Raises:
        GitOperationError: If neither ref resolves, or the fetch fails.
    """
    target_repo = Path(target_repo)
    remotes = run_command(
        ["git", "-C", str(target_repo), "remote"], capture_output=True, text=True,
    )
    if remotes.returncode != 0:
        raise GitOperationError(
            f"cannot list the remotes of {target_repo}: git remote "
            f"rc={remotes.returncode}, stderr: {(remotes.stderr or '').strip() or '(empty)'}"
        )
    if "origin" in (remotes.stdout or "").split():
        fetched = run_command(
            ["git", "-C", str(target_repo), "fetch", "origin", base_branch],
            capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"},
        )
        stderr = (fetched.stderr or "").strip()
        if fetched.returncode != 0 and _NO_REMOTE_REF not in stderr:
            raise GitOperationError(
                f"cannot fetch the base branch '{base_branch}' from origin in "
                f"{target_repo}: git fetch rc={fetched.returncode}, stderr: "
                f"{stderr or '(empty)'}; the LLD worktree is not cut from a "
                f"stale ref"
            )
    for candidate in (f"origin/{base_branch}", base_branch):
        probe = run_command(
            ["git", "-C", str(target_repo), "rev-parse", "--verify", "--quiet",
             f"{candidate}^{{commit}}"],
            capture_output=True, text=True,
        )
        if probe.returncode == 0:
            return candidate
    raise GitOperationError(
        f"base branch '{base_branch}' resolves neither as origin/{base_branch} nor "
        f"locally in {target_repo}; the LLD worktree cannot be cut from the arc"
    )


def setup_lld_worktree(
    target_repo: Path | str, issue_number: int, base_branch: str = "",
    report: list[str] | None = None,
) -> tuple[Path, str]:
    """Carve (or reuse) a worktree for the LLD workflow.

    Branch name is ``{issue_number}-lld``. If the worktree path already
    exists (e.g. a prior LLD run for the same issue), it is reused; we do
    not re-create (#1459). Since #2972 the reuse is measured first: the
    worktree must hold ``{issue_number}-lld`` (not another branch, not a
    detached HEAD) and, with a base, that branch must still descend from the
    arc. Commits AHEAD of the arc are allowed there: the later nodes reuse
    this worktree and finalize's draft commits ride on it.

    With ``base_branch`` the branch is cut from the arc (``origin/<base>``,
    fetched first — #2684); without it, from the checkout's HEAD as before.
    A leftover branch with no worktree is adopted only when it is
    pointer-identical to the arc; one carrying commits of its own is refused.

    Args:
        target_repo: Path to the target repository.
        issue_number: GitHub issue number.
        base_branch: The attempt/integration branch the run declared, or "".
        report: When given, one short phrase is appended saying what was
            done: ``cut from <start>``, ``adopted leftover branch <b>
            (pointer-identical to <start>)`` or ``adopted existing worktree
            <path> on <b>``.

    Returns:
        (worktree_path, branch_name)

    Raises:
        GitOperationError: If worktree creation fails, the base does not
            resolve, or what would be adopted is not this run's to adopt.
    """
    target_repo = Path(target_repo)
    worktree_path = lld_worktree_path_for(target_repo, issue_number)
    branch_name = f"{issue_number}-lld"

    def _say(phrase: str) -> None:
        logger.info("LLD worktree for #%s: %s", issue_number, phrase)
        if report is not None:
            report.append(phrase)

    if worktree_path.is_dir():
        # #2972: adoption is the unmeasured reuse #2972 removed. Reuse an
        # existing worktree only when it holds this run's branch and, with a
        # base, that branch still carries the arc. Divergence is NOT refused
        # here: the worktree N0b cut legitimately carries the draft commits.
        held = run_command(
            ["git", "-C", str(worktree_path), "symbolic-ref", "-q", "--short", "HEAD"],
            capture_output=True, text=True,
        )
        if held.returncode not in (0, 1):
            raise GitOperationError(
                f"cannot tell which branch the existing LLD worktree {worktree_path} "
                f"holds: git symbolic-ref rc={held.returncode}, stderr: "
                f"{(held.stderr or '').strip() or '(empty)'}"
            )
        holds = (held.stdout or "").strip() if held.returncode == 0 else ""
        if holds != branch_name:
            what = f"branch {holds}" if holds else "a detached HEAD"
            raise GitOperationError(
                f"the existing LLD worktree {worktree_path} holds {what}, not "
                f"{branch_name}; it is not this run's to reuse. Inspect it, then "
                f"remove it or switch it to {branch_name} before relaunching."
            )
        if base_branch:
            # lld_start_point fetches the base first.
            _require_branch_on_arc(
                target_repo, branch_name, lld_start_point(target_repo, base_branch),
                f"the existing worktree {worktree_path} holds it",
            )
        _say(f"adopted existing worktree {worktree_path} on {branch_name}")
        return worktree_path, branch_name

    # #2684: cut from the ARC, never from the checkout's HEAD. The checkout stands
    # on the default branch (#2012); mid-arc that tree can be ahead of the base in
    # code the arc does not have, and a worktree cut from HEAD carries all of it
    # onto the attempt branch through the LLD PR. Empty base_branch keeps the old
    # behaviour exactly (callers that predate the attempt-branch model).
    start_point: list[str] = []
    if base_branch:
        start_point = [lld_start_point(target_repo, base_branch)]

    result = run_command(
        ["git", "-C", str(target_repo), "worktree", "add", "--relative-paths",
         str(worktree_path), "-b", branch_name, *start_point],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        # Branch may already exist from a prior aborted run; try without -b.
        # #3585: the reuse ignores the start point, so a reused branch must
        # already carry the arc, or the worktree would be cut from wherever
        # that branch happens to be.
        # Without a base there is nothing to measure against: today's
        # behaviour, kept exactly.
        adopted = f"adopted leftover branch {branch_name} (no base given, not measured)"
        if start_point:
            first = (result.stderr or "").strip() or "(empty)"
            _require_branch_on_arc(
                target_repo, branch_name, start_point[0], f"worktree add said: {first}",
            )
            # #2972: adoption is the unmeasured reuse #2972 removed. Descending
            # from the arc is not enough; the branch must hold nothing of its
            # own. Reused, never reimplemented: the impl stage's #2310 classifier,
            # imported here, at call time, as stages imports this module.
            from assemblyzero.workflows.orchestrator.stages import (
                _classify_leftover_branch,
            )

            verdict = _classify_leftover_branch(
                str(target_repo), branch_name, start_point[0],
            )
            if verdict.divergent:
                raise GitOperationError(
                    f"the LLD branch '{branch_name}' already exists and carries "
                    f"{verdict.describe_unique()} not on '{start_point[0]}'. It is "
                    f"not this run's to reuse or delete. Archive or inspect "
                    f"'{branch_name}' with tools/speedrun_archive.py and resolve "
                    f"it before relaunching."
                )
            if verdict.reusable:
                adopted = (
                    f"adopted leftover branch {branch_name} "
                    f"(pointer-identical to {start_point[0]})"
                )
            # verdict.absent cannot happen here (_require_branch_on_arc just
            # read the branch); if it does, the retry below runs as before and
            # git answers for it.
        result2 = run_command(
            ["git", "-C", str(target_repo), "worktree", "add", "--relative-paths",
             str(worktree_path), branch_name],
            capture_output=True,
            text=True,
        )
        if result2.returncode != 0:
            raise GitOperationError(
                f"Failed to create LLD worktree at {worktree_path}: "
                f"{result.stderr or result2.stderr}"
            )
        _say(adopted)
        return worktree_path, branch_name
    _say(f"cut from {start_point[0] if start_point else 'HEAD'}")
    return worktree_path, branch_name


def _require_branch_on_arc(
    target_repo: Path, branch_name: str, start_point: str, why: str,
) -> None:
    """Refuse to reuse ``branch_name`` unless it descends from ``start_point``.

    ``git merge-base --is-ancestor`` answers 0 (it does) or 1 (it does not);
    anything else, such as a branch that does not exist, is a git failure.
    Either refusal ends with ``why`` a reuse was tried: the first ``worktree
    add`` failure, or the existing worktree that holds the branch (#2972).
    """
    probe = run_command(
        ["git", "-C", str(target_repo), "merge-base", "--is-ancestor",
         start_point, branch_name],
        capture_output=True, text=True,
    )
    if probe.returncode == 0:
        return
    if probe.returncode == 1:
        raise GitOperationError(
            f"the LLD branch {branch_name} already exists and does not descend "
            f"from the arc {start_point}, so a worktree reusing it would not "
            f"carry the arc; remove or rebase that branch ({why})"
        )
    raise GitOperationError(
        f"cannot tell whether {branch_name} descends from {start_point}: git "
        f"merge-base rc={probe.returncode}, stderr: "
        f"{(probe.stderr or '').strip() or '(empty)'} ({why})"
    )


def commit_and_pr(
    created_files: list[str],
    worktree_path: Path | str,
    target_repo: Path | str,
    issue_number: int,
    branch_name: str,
    base_branch: str,
) -> tuple[str, str]:
    """Commit, then land the LLD-workflow outputs through the merge driver.

    Stages files relative to the worktree (the file paths in
    ``created_files`` should be within ``worktree_path``), commits with a
    ``Ref #N`` message, and hands the worktree and branch to the fleet merge
    driver (#3704), which pushes, opens the PR with its ``No-Issue:`` body,
    waits for the checks, merges, removes the worktree and deletes the
    branch. Closes #1459.

    Args:
        created_files: List of absolute file paths inside the worktree.
        worktree_path: Path to the LLD worktree.
        target_repo: Path to the target repository (used for --repo).
        issue_number: GitHub issue number for Closes #N.
        branch_name: Branch checked out in the worktree.
        base_branch: Integration branch the PR targets (#1754
            attempt-branch model — the branch the target repo was
            standing on at invocation, never a hardcoded main).

    Returns:
        (commit_sha, pr_url). Empty strings if there was nothing to do.

    Raises:
        GitOperationError: If git or gh operation fails.
    """
    if not created_files:
        return "", ""

    worktree_path = Path(worktree_path)
    target_repo = Path(target_repo)

    # Stage files.
    for file_path in created_files:
        result = run_command(
            ["git", "add", file_path],
            cwd=str(worktree_path),
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise GitOperationError(
                f"Failed to stage {file_path} in worktree {worktree_path}: "
                f"{result.stderr}"
            )

    # Commit.
    commit_message = format_commit_message(
        workflow_type="lld", issue_number=issue_number
    )
    result = run_command(
        ["git", "commit", "-m", commit_message],
        cwd=str(worktree_path),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise GitOperationError(
            f"Failed to commit in worktree {worktree_path}: {result.stderr}"
        )

    commit_sha = _head_sha(worktree_path)

    # #3704: land through the fleet merge driver. This machine's gh wrapper
    # refuses `gh pr create` from anything that is not the driver, and the
    # driver also pushes, waits for the checks, merges, verifies the squash,
    # removes the worktree and deletes the branch: nothing is pushed before
    # it runs and nothing is left behind after it. Its output is the record.
    #
    # Issue #238 establishes that LLDs reference (not close) the issue; the
    # impl PR is what closes it. pr-sentinel demands Closes #N OR a No-Issue:
    # exemption; we use the latter with a specific reason so the issue stays
    # open through the implementation phase. Closes #1459.
    pr_title = (
        f"docs: add LLD-{issue_number} via requirements workflow "
        f"(Ref #{issue_number})"
    )
    pr_body = (
        f"No-Issue: LLD design artifact for issue #{issue_number}; the "
        f"issue remains open through the implementation phase, which is "
        f"what closes it. Ref #{issue_number}.\n\n"
        "LLD generated by the requirements workflow, landed on "
        f"`{base_branch}` by the merge driver; the LLD is under "
        "`docs/lld/active/`."
    )
    body_file = pr_body_path(target_repo, issue_number)
    body_file.parent.mkdir(parents=True, exist_ok=True)
    body_file.write_text(pr_body, encoding="utf-8")
    # #1754: the PR base is the integration branch captured at invocation
    # (attempt-branch model) — never a hardcoded main.
    try:
        landing = merge_driver.land(
            worktree=worktree_path, branch=branch_name, title=pr_title,
            body_file=body_file, no_issue=True, base=base_branch,
        )
    except merge_driver.MergeDriverError as e:
        raise GitOperationError(f"Failed to land {branch_name}: {e}") from e

    repo_arg = _resolve_repo_arg(target_repo)
    if landing.pr_number and repo_arg:
        pr_url = f"https://github.com/{repo_arg}/pull/{landing.pr_number}"
    else:
        pr_url = landing.pr_url
    return commit_sha, pr_url


def pr_body_path(target_repo: Path | str, issue_number: int) -> Path:
    """Where the LLD PR's body is written for the driver's --body-file: under
    the target's gitignored data/, never in the worktree the driver removes."""
    return Path(target_repo) / "data" / "assemblyzero" / "pr-bodies" / f"lld-{issue_number}.md"


def _resolve_repo_arg(target_repo: Path) -> str:
    """Best-effort extract `{owner}/{repo}` from the target's origin remote.

    Returns an empty string if the remote cannot be parsed; gh CLI will then
    fall back to its own auto-detection. Closes #1459.
    """
    result = run_command(
        ["git", "-C", str(target_repo), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return ""
    url = result.stdout.strip()
    # Handle https://github.com/owner/repo(.git) and git@github.com:owner/repo.git
    for prefix in ("https://github.com/", "git@github.com:"):
        if url.startswith(prefix):
            tail = url[len(prefix):]
            if tail.endswith(".git"):
                tail = tail[:-4]
            return tail
    return ""


def commit_and_push(
    created_files: list[str],
    workflow_type: str,
    target_repo: Path | str,
    issue_number: Optional[int] = None,
    slug: Optional[str] = None,
) -> str:
    """Commit and push created files.
    
    Args:
        created_files: List of file paths to commit (relative to repo root)
        workflow_type: Either "lld" or "issue"
        target_repo: Path to target repository
        issue_number: Issue number (required for lld workflow)
        slug: Issue slug (required for issue workflow)
        
    Returns:
        Commit SHA (short form) if commit was created, empty string if no files
        
    Raises:
        GitOperationError: If git operation fails
    """
    if not created_files:
        return ""
    
    target_repo = Path(target_repo)
    
    # Stage each file individually
    for file_path in created_files:
        result = run_command(
            ["git", "add", file_path],
            cwd=str(target_repo),
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise GitOperationError(f"Failed to stage {file_path}: {result.stderr}")
    
    # Commit with formatted message
    commit_message = format_commit_message(workflow_type, issue_number=issue_number, slug=slug)
    result = run_command(
        ["git", "commit", "-m", commit_message],
        cwd=str(target_repo),
        capture_output=True,
        text=True,
    )
    
    if result.returncode != 0:
        raise GitOperationError(f"Failed to commit: {result.stderr}")
    
    commit_sha = _head_sha(target_repo)

    # Push to remote
    result = run_command(
        ["git", "push"],
        cwd=str(target_repo),
        capture_output=True,
        text=True,
    )
    
    if result.returncode != 0:
        raise GitOperationError(f"Failed to push commit {commit_sha}: {result.stderr}")
    
    return commit_sha
