#!/usr/bin/env python
"""Wait for a pull request to be mergeable, and stop when it cannot be (#2702).

The shell loop the merge sequence documents cannot end once its PR has merged,
because a merged PR reports `mergeable_state` as `unknown` and never as
`clean`. Two of them polled the API every thirty seconds for twelve hours after
their PRs landed.

    poetry run python tools/wait_for_pr.py --repo martymcenroe/AssemblyZero --pr 2691

Exit codes are the verdict, so this drops into a `&&` chain where the loop used
to sit:

    0  ready      -- merge it
    2  gone       -- already merged or closed; do not merge, do not wait
    3  stuck      -- a conflict or a rebase is needed
    4  timed out  -- the bound was reached with no verdict

Bounded by `--timeout`, so a poll that is wrong for a reason nobody predicted
still ends. That is the backstop, not the fix: the fix is that the terminal
states are checked at all.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from assemblyzero.core import alert
from assemblyzero.core.pr_poll import (
    POLL_FIELDS,
    VERDICT_GONE,
    VERDICT_READY,
    VERDICT_STUCK,
    VERDICT_WAIT,
    describe,
    poll_verdict,
)

EXIT_READY = 0
EXIT_GONE = 2
EXIT_STUCK = 3
EXIT_TIMEOUT = 4

_EXIT_FOR = {
    VERDICT_READY: EXIT_READY,
    VERDICT_GONE: EXIT_GONE,
    VERDICT_STUCK: EXIT_STUCK,
}


#: The shortest bound one `gh` call is given, so a call is still made when the
#: deadline is a moment away (#3257).
MIN_CALL_SECONDS = 1.0


def fetch(repo: str, pr: int, timeout: float | None = None) -> dict | None:
    """The three fields the verdict reads, in one call.

    Logs ERROR with return code/stderr or raw payload and alerts on failure,
    returning {} so callers (`poll_verdict`) fail fast on an empty payload.

    ``timeout`` bounds the `gh` call (#3257). A call that does not answer in
    time is killed, logged and alerted, and returns None: no answer before
    the bound, which `wait` reports as the timeout it is.
    """
    try:
        result = subprocess.run(
            ["gh", "api", f"repos/{repo}/pulls/{pr}",
             "--jq", "{" + ",".join(f"{f}:.{f}" for f in POLL_FIELDS) + "}"],
            check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        cause = f"gh api repos/{repo}/pulls/{pr} did not answer within {timeout:.1f}s"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="gh api did not answer while polling PR state",
            where="tools/wait_for_pr.py:fetch",
            cause=cause,
            consequence="killed the gh call; wait_for_pr reports the --timeout bound as reached",
            repo=repo,
        )
        return None
    if result.returncode != 0:
        stderr = (getattr(result, "stderr", "") or "").strip()
        cause = f"gh api repos/{repo}/pulls/{pr} failed (rc={result.returncode}): {stderr or 'no stderr'}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="gh api failed while polling PR state",
            where="tools/wait_for_pr.py:fetch",
            cause=cause,
            consequence="returned empty payload so poll_verdict fails fast",
            repo=repo,
        )
        return {}
    raw = result.stdout or ""
    try:
        payload = json.loads(raw or "{}")
    except ValueError as exc:
        cause = f"gh api repos/{repo}/pulls/{pr} returned invalid JSON ({exc}): {raw[:200]!r}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="gh api returned unparseable JSON while polling PR state",
            where="tools/wait_for_pr.py:fetch",
            cause=cause,
            consequence="returned empty payload so poll_verdict fails fast",
            repo=repo,
        )
        return {}
    if not isinstance(payload, dict):
        cause = f"gh api repos/{repo}/pulls/{pr} returned non-object JSON: {raw[:200]!r}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="gh api returned non-object JSON while polling PR state",
            where="tools/wait_for_pr.py:fetch",
            cause=cause,
            consequence="returned empty payload so poll_verdict fails fast",
            repo=repo,
        )
        return {}
    return payload


def wait(
    repo: str, pr: int, *, timeout: float, interval: float,
    accept_unstable: bool = False, now=time.time, sleep=time.sleep,
    log=print,
) -> tuple[str, dict]:
    """Poll until a terminal verdict or the bound. Returns (verdict, payload).

    Each `gh` call is given the time left before the deadline (at least
    MIN_CALL_SECONDS), so a call that hangs ends at the bound (#3257).
    """
    deadline = now() + timeout
    payload: dict = {}
    while True:
        fetched = fetch(repo, pr, timeout=max(deadline - now(), MIN_CALL_SECONDS))
        if fetched is None:
            # The call had every second left before the deadline: the bound is reached.
            return VERDICT_WAIT, payload
        payload = fetched
        verdict = poll_verdict(payload, accept_unstable=accept_unstable)
        log(f"  {describe(verdict, payload)}")
        if verdict != VERDICT_WAIT:
            return verdict, payload
        if now() >= deadline:
            return VERDICT_WAIT, payload
        sleep(interval)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--interval", type=float, default=15.0)
    parser.add_argument(
        "--accept-unstable", action="store_true",
        help=(
            "treat 'unstable' as ready. For a PR that removes the very check "
            "making it unstable, which can never reach 'clean'"
        ),
    )
    args = parser.parse_args(argv)

    print(f"Waiting for {args.repo}#{args.pr} (bound {args.timeout:.0f}s):")
    try:
        verdict, _ = wait(
            args.repo, args.pr, timeout=args.timeout, interval=args.interval,
            accept_unstable=args.accept_unstable,
        )
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: wait_for_pr failed for {args.repo}#{args.pr}: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="wait_for_pr aborted due to error",
            where="tools/wait_for_pr.py:main",
            cause=cause,
            consequence="wait_for_pr exited 1",
            repo=args.repo,
        )
        return 1
    if verdict == VERDICT_WAIT:
        msg = (
            f"  gave up after {args.timeout:.0f}s with no verdict. The PR is "
            f"neither ready nor finished; look at its checks."
        )
        print(msg)
        err = f"ERROR: wait_for_pr timed out after {args.timeout:.0f}s for {args.repo}#{args.pr} with no verdict"
        print(err, file=sys.stderr)
        alert.alert_operator(
            what="wait_for_pr timed out with no verdict",
            where="tools/wait_for_pr.py:main",
            cause=err,
            consequence=f"wait_for_pr exited {EXIT_TIMEOUT}",
            repo=args.repo,
        )
        return EXIT_TIMEOUT
    return _EXIT_FOR[verdict]


if __name__ == "__main__":
    raise SystemExit(main())
