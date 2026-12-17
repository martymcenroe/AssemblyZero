"""Land a pull request through the fleet merge driver (#3704).

On the operator's machines `gh pr create`, `gh pr new` and `gh pr merge` are
refused to every process that is not the merge driver (`tracked_pr_land.py`):
the driver pushes the branch, opens the PR, waits for the checks, merges,
verifies the squash on the base branch, fast-forwards the primary checkout,
removes the worktree and deletes the branch. The LLD workflow used to push
and then call `gh pr create` itself, so every real run ended with a pushed
branch and no PR.

The driver's path is the machine's, not this repository's: it is read from
``AZ_MERGE_DRIVER``. A run that will need the driver checks for it at start
(`check_configured`) and refuses before any model call, so a missing setting
costs nothing.

The driver's Dependabot mode (`land_dependabot`, #4949) lands a Dependabot PR
already open on GitHub; the nightly Dependabot review merges through it and
never through `gh pr merge`.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

#: The environment variable naming the driver's path.
DRIVER_ENV = "AZ_MERGE_DRIVER"

#: What the driver prints, line by line, that a caller reads back. These are
#: the driver's own fixed lines, a closed set; no pattern matching is needed.
#: The PR is named on whichever of the first three lines the run took (a
#: rerun reuses its open PR), or on the already-merged line of a rerun after
#: the merge (#3781).
_CREATED = "created PR #"
_REUSED = "reusing open PR #"
_MERGED = "merged PR #"
_ALREADY_PREFIX = "PR #"
_ALREADY_MARK = " already merged with this tip"
_SQUASH = "squash SHA "
_LANDED = "[OK] stage=landed"


class MergeDriverError(Exception):
    """The driver is not configured, could not start, or did not land."""


@dataclass
class Landing:
    """What the driver reported."""

    pr_number: int | None
    squash_sha: str
    output: str
    argv: list[str] = field(default_factory=list)

    @property
    def pr_url(self) -> str:
        return f"#{self.pr_number}" if self.pr_number else ""


def check_configured(environ: dict[str, str] | None = None) -> str | None:
    """Why the driver cannot be used, or None when it can.

    The answer a preflight prints before a run spends anything.
    """
    env = os.environ if environ is None else environ
    value = (env.get(DRIVER_ENV) or "").strip()
    if not value:
        return (
            f"{DRIVER_ENV} is not set. A real LLD, implementation or orchestrated "
            "run lands its PR through the fleet merge driver (tracked_pr_land.py), "
            "because this machine's gh "
            "wrapper refuses `gh pr create` from anything else. Set it to the "
            "driver's absolute path and run again."
        )
    if not Path(value).is_file():
        return f"{DRIVER_ENV}={value!r} names no file."
    return None


def driver_path(environ: dict[str, str] | None = None) -> Path:
    """The driver's path, or MergeDriverError with the reason."""
    reason = check_configured(environ)
    if reason:
        raise MergeDriverError(reason)
    env = os.environ if environ is None else environ
    return Path(env[DRIVER_ENV].strip())


def build_argv(
    driver: Path,
    *,
    worktree: Path | str,
    branch: str,
    title: str,
    body_file: Path | str,
    issue: int | None = None,
    no_issue: bool = False,
    base: str | None = None,
    python: str | None = None,
) -> list[str]:
    """The driver's command line, started under `-I` (isolated mode: no script or
    working directory on sys.path, no PYTHON* variables). One of `issue` and `no_issue` is required:
    the driver checks the title and body for the closing directive, or for the
    `No-Issue:` exemption line."""
    if (issue is None) == (not no_issue):
        raise ValueError("give exactly one of issue=N and no_issue=True")
    argv = [
        python or sys.executable, "-I", str(driver),
        "--repo", str(Path(worktree).resolve()),
        "--branch", branch,
        "--title", title,
        "--body-file", str(Path(body_file).resolve()),
    ]
    if no_issue:
        argv.append("--no-issue")
    else:
        argv += ["--issue", str(issue)]
    if base:
        argv += ["--base", base]
    return argv


def parse_output(output: str) -> tuple[int | None, str, bool]:
    """(PR number, squash SHA, landed) from the driver's stdout."""
    pr_number: int | None = None
    squash = ""
    landed = False
    for raw in output.splitlines():
        line = raw.strip()
        prefix = next((p for p in (_CREATED, _REUSED, _MERGED) if line.startswith(p)), "")
        if not prefix and line.startswith(_ALREADY_PREFIX) and _ALREADY_MARK in line:
            prefix = _ALREADY_PREFIX
        if prefix:
            rest = line[len(prefix):].split()
            if rest and rest[0].isdigit():
                pr_number = int(rest[0])
        elif line.startswith(_SQUASH):
            rest = line[len(_SQUASH):].split()
            if rest:
                squash = rest[0]
        elif line.startswith(_LANDED):
            landed = True
    return pr_number, squash, landed


def land(
    *,
    worktree: Path | str,
    branch: str,
    title: str,
    body_file: Path | str,
    issue: int | None = None,
    no_issue: bool = False,
    base: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    environ: dict[str, str] | None = None,
) -> Landing:
    """Run the driver and return what it reported.

    The driver pushes, opens, waits, merges and cleans up; nothing here
    touches git or gh. Any failure is MergeDriverError carrying the driver's
    own output, and nothing is retried: the driver's refusals are decisions.

    A landing whose output names no PR number or no squash SHA raises too
    (#3781): it used to be returned as a success with an empty PR URL, and the
    caller recorded a landing it could not point at. The driver may well have
    merged, so the error says to read its output, not to run it again.
    """
    driver = driver_path(environ)
    argv = build_argv(
        driver, worktree=worktree, branch=branch, title=title, body_file=body_file,
        issue=issue, no_issue=no_issue, base=base,
    )
    try:
        proc = runner(argv, capture_output=True, text=True, check=False)
    except OSError as e:
        raise MergeDriverError(f"the merge driver could not start: {e}") from e
    output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
    pr_number, squash, landed = parse_output(proc.stdout or "")
    if proc.returncode != 0 or not landed:
        raise MergeDriverError(
            f"the merge driver did not land {branch} (exit {proc.returncode}):\n{output.strip()}"
        )
    missing = [
        what for what, value in (("no PR number", pr_number), ("no squash SHA", squash))
        if not value
    ]
    if missing:
        raise MergeDriverError(
            f"the merge driver reported {branch} landed, but its output names "
            f"{' and '.join(missing)}, so the landing cannot be recorded or checked; "
            f"it may have merged: read its output, and do not run it again:\n"
            f"{output.strip()}"
        )
    return Landing(pr_number=pr_number, squash_sha=squash, output=output, argv=argv)


# ---------------------------------------------------------------------------
# The driver's Dependabot mode (#4949): a Dependabot PR already open on GitHub,
# landed with no checkout. The interface below is the driver's own, read from
# its argument definitions and verdicts: `--merge-dependabot-pr N --repo-slug
# OWNER/NAME` and nothing else, from an isolated start only; it prints a
# verdict line `[OK] stage=landed`, `[FAIL] stage=<stage>` or
# `[HELD] stage=held_for_operator`, then that run's detail, and exits 0 when
# landed, 1 when not, 2 on a bad start and 3 when held.
# ---------------------------------------------------------------------------

#: The flag that selects the mode; a driver whose text lacks it lacks the mode.
DEPENDABOT_FLAG = "--merge-dependabot-pr"
#: The interpreter the mode is started under, as the operator's ruling names it.
DEPENDABOT_PYTHON = "/usr/bin/python3"
#: How long one Dependabot landing may run before it is stopped and reported.
DEPENDABOT_TIMEOUT_S = 900

#: The four outcomes a Dependabot landing is reported as.
DEPENDABOT_MERGED = "merged"
DEPENDABOT_HELD = "held"
DEPENDABOT_REFUSED = "refused"
DEPENDABOT_ERROR = "error"

#: The driver's exit codes for the mode.
_EXIT_LANDED = 0
_EXIT_NOT_LANDED = 1
_EXIT_BAD_START = 2
_EXIT_HELD = 3

#: The stages at which the mode's gates refuse a PR before any merge call is
#: sent. Every other stage that is not `landed` is an error: the bad start, a
#: merge that did not go through, or one that merged and was not confirmed on
#: the base. A stage not named here is an error too, never a refusal.
DEPENDABOT_REFUSAL_STAGES = frozenset({
    "dependabot_not_open",
    "dependabot_not_dependabot",
    "dependabot_not_approved",
    "dependabot_unreadable",
    "dependabot_read_timed_out",
    "dependabot_checks_failed",
    "dependabot_checks_pending",
    "dependabot_workflow_file",
    "dependabot_protected_path",
})

_STAGE_MARK = "] stage="


@dataclass
class DependabotLanding:
    """What one run of the Dependabot mode came to, as one of four outcomes."""

    outcome: str
    stage: str
    detail: str
    exit_code: int | None = None
    output: str = ""
    argv: list[str] = field(default_factory=list)

    @property
    def merged(self) -> bool:
        return self.outcome == DEPENDABOT_MERGED


def has_dependabot_mode(driver: Path) -> bool:
    """Whether the driver at ``driver`` carries the Dependabot mode's flag.

    A driver that cannot be read raises ``OSError``: an unreadable driver is not
    one without the mode, and `land_dependabot` reports it as its own failure.
    """
    return DEPENDABOT_FLAG in driver.read_text(encoding="utf-8", errors="replace")


def dependabot_failure(stage: str, detail: str,
                       argv: list[str] | None = None) -> DependabotLanding:
    """The errored outcome for a failure before the driver gave a verdict.

    Every such failure in `land_dependabot` is built here, so each one is the
    same thing: outcome `error`, never merged, the stage it failed at and why.
    """
    return DependabotLanding(DEPENDABOT_ERROR, stage, detail, argv=list(argv or []))


def build_dependabot_argv(driver: Path, *, repo_slug: str, pr_number: int) -> list[str]:
    """The mode's command line: the system interpreter, isolated, and the only two
    arguments the mode takes."""
    if pr_number < 1:
        raise ValueError(f"{pr_number!r} is not a positive PR number")
    return [
        DEPENDABOT_PYTHON, "-I", str(driver),
        DEPENDABOT_FLAG, str(pr_number),
        "--repo-slug", repo_slug,
    ]


def parse_verdict(output: str) -> tuple[str, str, str]:
    """(verdict, stage, detail) from the driver's stdout: the last verdict line,
    `[<VERDICT>] stage=<stage>`, and the first non-empty line after it. Each is
    "" when the output has none."""
    verdict = stage = detail = ""
    lines = output.splitlines()
    for i, raw in enumerate(lines):
        line = raw.strip()
        if not line.startswith("[") or _STAGE_MARK not in line:
            continue
        head, _, rest = line.partition(_STAGE_MARK)
        words = rest.split()
        verdict = head[1:]
        stage = words[0] if words else ""
        detail = next((nxt.strip() for nxt in lines[i + 1:] if nxt.strip()), "")
    return verdict, stage, detail


def classify_dependabot(returncode: int, output: str) -> tuple[str, str, str]:
    """(outcome, stage, detail) for a finished run of the mode."""
    verdict, stage, detail = parse_verdict(output)
    if returncode == _EXIT_LANDED:
        if verdict == "OK" and stage == "landed":
            return DEPENDABOT_MERGED, stage, detail
        return DEPENDABOT_ERROR, stage, (
            "the merge driver exited 0 but printed no `[OK] stage=landed` line, so "
            "the PR is not counted as merged; read its output"
        )
    if returncode == _EXIT_HELD:
        return DEPENDABOT_HELD, stage, detail or "the merge driver held the PR"
    if returncode == _EXIT_NOT_LANDED and stage in DEPENDABOT_REFUSAL_STAGES:
        return DEPENDABOT_REFUSED, stage, detail
    if returncode == _EXIT_BAD_START:
        return DEPENDABOT_ERROR, stage or "bad_start", detail or (
            "the merge driver refused its start or its arguments (exit 2)"
        )
    return DEPENDABOT_ERROR, stage, detail or f"the merge driver exited {returncode}"


def land_dependabot(
    *,
    repo_slug: str,
    pr_number: int,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    environ: dict[str, str] | None = None,
    timeout: float = DEPENDABOT_TIMEOUT_S,
) -> DependabotLanding:
    """Run the driver's Dependabot mode once for PR ``pr_number`` of ``repo_slug``.

    Nothing is retried and nothing falls back: a driver that is not configured,
    cannot be read, lacks the mode, cannot start, runs past ``timeout`` or does
    not land is an outcome other than merged, carrying why. Only exit 0 with the
    driver's own `[OK] stage=landed` line is merged.
    """
    reason = check_configured(environ)
    if reason:
        return dependabot_failure("not_configured", reason)
    driver = driver_path(environ)
    try:
        has_mode = has_dependabot_mode(driver)
    except OSError as e:
        return dependabot_failure("driver_unreadable", (
            f"the merge driver at {DRIVER_ENV} could not be read ({e}), so nothing "
            "was merged"
        ))
    if not has_mode:
        return dependabot_failure("no_dependabot_mode", (
            f"the merge driver at {DRIVER_ENV} has no {DEPENDABOT_FLAG} mode, so "
            "nothing was merged"
        ))
    argv = build_dependabot_argv(driver, repo_slug=repo_slug, pr_number=pr_number)
    try:
        proc = runner(argv, capture_output=True, text=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        return dependabot_failure("timed_out", (
            f"the merge driver ran past {timeout:g}s and was stopped; it may have "
            f"merged {repo_slug}#{pr_number}: check the PR by hand"
        ), argv)
    except OSError as e:
        return dependabot_failure("could_not_start",
                                  f"the merge driver could not start: {e}", argv)
    output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
    outcome, stage, detail = classify_dependabot(proc.returncode, proc.stdout or "")
    return DependabotLanding(outcome, stage, detail, exit_code=proc.returncode,
                             output=output, argv=argv)
