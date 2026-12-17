#!/usr/bin/env python3
"""Deterministic dependabot PR review + merge.

Hard gates (no LLM in the loop):

1. Author gate: every PR must be authored by `dependabot[bot]`. Any other
   author is a hard refusal — the script will not approve or merge it.
2. Test gate, per ecosystem the PR touches (#1839): Python-relevant
   changes run `poetry install` + `poetry run pytest` (exit 0, or 5 for
   test-less repos per #1397); npm-relevant changes run `npm ci` /
   `npm install` + `npm test` (exit 0) in each touched manifest
   directory. Non-zero exit means the PR is commented on and left for
   human review; no approval, no merge. PRs touching neither ecosystem
   (docker, github-actions) skip the gate (#1400).

For each open dependabot-authored PR:

- Create an audit worktree from current main
- `gh pr checkout <N>` into the worktree (brings the dep bump in)
- Evict any poetry-cached venv (Fix 5 / #944) so Windows file locks release
- `poetry install` (fresh)
- `poetry run pytest` — capture exit code
- On green (exit 0):
    - Edit PR body to append `No-Issue: automated dependency update (...)`
      so pr-sentinel's No-Issue exemption passes
    - `gh pr review --approve` via the invoking user's credentials (creates a
      PullRequestReview event attributed to that user)
    - Poll `mergeable_state` until clean
    - Squash-merge through the external merge driver's Dependabot mode,
      whose path is AZ_MERGE_DRIVER (#4949); never `gh pr merge`
    - Clean up worktree + audit branch
- On red (non-zero):
    - Comment on PR with exit code (PR + Actions output is the forensic
      record -- no local artifact retained, #1116)
    - If multi-package PR: request `@dependabot recreate` to split into
      per-package PRs
    - Clean up worktree + audit branch
    - Move to next PR (one failure does not block the queue)

Cleanup contract (#1116, hardened in #1133): zero persistent disk
artifacts on ANY exit path -- normal return, deferred, errored, OR
exception. Exit paths through `return` are covered by the try/finally
wrapper in process_pr; exception paths are covered by the same finally
block. If `git worktree remove` itself fails (e.g., the working tree
went dirty mid-run), cleanup_worktree prints a CLEANUP FAILURE warning
to stderr with the captured exit code and stderr -- the operator MUST
investigate that path before the next run, because a leaked worktree
breaks subsequent `git worktree add` for the same PR number.

#1360: each fleet repo's PRs are processed in worktrees against THAT
repo's local clone -- not against AssemblyZero's git (which pre-#1360
hosted every fleet PR's content and accumulated foreign refs). Repos
without a local clone at `~/Projects/<name>` are skipped with a clear
diagnostic; no on-the-fly clone is created.

Per-repo orphan canary (also #1360): before processing a repo, scan
that repo's worktrees for leaked `dependabot-audit-N` pairs from prior
crashed runs. If any are found the repo is skipped this run (or
proceeds anyway with --ignore-orphans). Pre-#1360 a single global
canary aborted the whole fleet on AssemblyZero's state alone.

Usage:
    poetry run python tools/dependabot_review.py [--repo OWNER/REPO] [--dry-run]

Issue: #949 | Related: #692, #1116 | Runbook: 0911 v2.0
"""

import argparse
import datetime
import functools
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Self

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# #4737: installed before anything can spawn, as tools/orchestrate.py does.
# It adds CREATE_NO_WINDOW to every child, which composes with
# _CREATION_FLAGS' CREATE_NEW_PROCESS_GROUP: the child gets a console of its
# own instead of sharing this one. A console Ctrl-C broadcast from inside the
# audited suite (the source is tracked in #4740) then reaches only that
# child's console. Before this, it reached the nightly itself, which raised
# KeyboardInterrupt in the middle of every PR #4315 run from 2026-11-01 on.
from assemblyzero.core.no_console import install as _install_no_console

_install_no_console()

# #2673: a tool that installs no_console runs headless and echoes child
# output, so it widens its streams at import too; main() repeats it through
# _force_utf8_streams (#1876).
from assemblyzero.core.utf8_console import install as _install_utf8_console

_install_utf8_console()

from assemblyzero.core import alert as _alert
from assemblyzero.core import merge_driver as _merge_driver
from assemblyzero.core import projects_root
from assemblyzero.core.pr_poll import (
    VERDICT_GONE,
    VERDICT_READY,
    VERDICT_STUCK,
    poll_verdict,
)
from assemblyzero.utils.process import (
    ProcessTreeKillError,
    kill_process_tree,
)
from tools._fleet_outcome import FleetOutcome


class RunAlerts:
    """The failures one run alerted, held for its single summary email (#5108).

    While ``main`` runs, every failure this module alerts is still written
    loud to stderr and appended to the alerts log as it happens, but it sends
    no email: it is collected here, and the end-of-run alert carries them all
    in one email. A PR the external merge driver did not merge is held here
    too, with no alert of its own (#4949). Outside a run (a function called
    on its own), an alert is delivered whole, as before. Worker threads alert concurrently, so the
    list is guarded by a lock.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: list[dict] | None = None

    def start(self) -> None:
        with self._lock:
            self._records = []

    def collect(self, record: dict) -> bool:
        """Hold ``record`` when a run is collecting; False when none is."""
        with self._lock:
            if self._records is None:
                return False
            self._records.append(dict(record))
            return True

    def stop(self) -> list[dict]:
        """End collecting and return what was held (empty when none was)."""
        with self._lock:
            records, self._records = self._records or [], None
        return records


RUN_ALERTS = RunAlerts()


def alert_operator(*args, **kwargs):
    # #5108: inside a run the failure is collected before delivery is tried,
    # so the summary carries it even when the stderr or log step raises.
    if RUN_ALERTS.collect(kwargs):
        return _alert.alert_operator(*args, email=False, **kwargs)
    return _alert.alert_operator(*args, **kwargs)


def _with_collected(cause: str, collected: list[dict]) -> str:
    """``cause`` followed by every failure the run alerted (#5108)."""
    if not collected:
        return cause
    lines = [
        cause,
        "",
        (
            f"Failures and unmerged PRs held for this summary ({len(collected)}); "
            "each was written to the run log as it happened, and each alert to "
            "the alerts log too (#5108, #4949):"
        ),
    ]
    for n, record in enumerate(collected, 1):
        repo = f" [{record['repo']}]" if record.get("repo") else ""
        lines.append(
            f"  {n}. {record.get('what')}{repo} -- {record.get('where')}: "
            f"{record.get('cause')} => {record.get('consequence')}"
        )
    return "\n".join(lines)

GITHUB_USER = "martymcenroe"
DEFAULT_REPO = f"{GITHUB_USER}/AssemblyZero"

# #1403: per-run log directory, anchored to the AssemblyZero repo the tool
# lives in — NOT the cwd, and NOT a hidden home directory. The issue's
# original sketch said ~/.assemblyzero/, but the 2026-07-26 hidden-spaces
# rule bans agent artifacts in invisible locations; data/ is the house
# convention (speedrun run-log, hallucination telemetry) — operator-visible
# in the Projects tree, machine-local, gitignored.
RUN_LOG_DIR = Path(__file__).resolve().parent.parent / "data" / "dependabot-runs"
# #4737 R3: the PRs a run began and has not yet recorded an outcome for. Only
# main() hands this path to process_repo, so a test that drives process_repo
# never writes into the repo.
IN_FLIGHT_LEDGER = RUN_LOG_DIR / "in-flight.json"


class _Tee:
    """Mirror a stream to a log file. Terminal output stays unchanged.

    #1403: manual drains had no record — the operator's terminal
    scrollback was the only log, and days were spent reconstructing runs
    from partial pastes. Every failure here degrades silently to
    terminal-only; logging must never break the drain.
    """

    def __init__(self, stream, logfile):
        self._stream = stream
        self._logfile = logfile
        self._log_write_failed = False
        self._log_flush_failed = False
        self._stream_flush_failed = False

    def write(self, text: str) -> int:
        try:
            self._logfile.write(text)
        except (OSError, ValueError) as exc:
            if not self._log_write_failed:
                self._log_write_failed = True
                try:
                    self._stream.write(
                        f"ERROR: run log write failed ({exc}); log recording stopped\n"
                    )
                except (OSError, ValueError):
                    pass
                alert_operator(
                    what="write dependabot run log",
                    where="tools/dependabot_review.py, _Tee.write",
                    cause=f"{type(exc).__name__}: {exc}",
                    consequence="run log stopped recording; terminal output continues",
                )
        try:
            written = self._stream.write(text)
        except UnicodeEncodeError:
            # #1876: the terminal's encoding cannot represent this text
            # (cp1252 console + vitest/jest box-drawing or check marks).
            # Degrade to a lossy render rather than let a *print* abort
            # the drain -- the log copy written above is UTF-8 and keeps
            # the faithful text. Belt-and-suspenders behind
            # _force_utf8_streams(), which normally prevents this.
            enc = getattr(self._stream, "encoding", None) or "ascii"
            written = self._stream.write(
                text.encode(enc, "replace").decode(enc, "replace")
            )
        # #1961: flush once a line is complete, so the log is readable
        # WHILE the run is in progress. Both sinks were block-buffered:
        # the 2026-07-30 06:00 harvest sat at 0 bytes for 78 minutes
        # while doing real work, and the redirected wrapper log likewise
        # never grew. With no observable progress a slow run and a dead
        # run are indistinguishable from outside, and that ambiguity
        # produced a false "permanent deadlock" diagnosis for a run that
        # in fact completed normally with exit 0.
        #
        # Flushing HERE rather than only line-buffering the log file is
        # what covers the second sink: self.flush() also flushes the
        # wrapped stream, which is block-buffered whenever stdout is
        # redirected to a file (every scheduled run).
        #
        # Gated on a newline so partial-line writes (print emits text and
        # its terminator separately) don't each pay a syscall; a drain's
        # output is line-oriented, so per-line cost is negligible.
        if "\n" in text:
            self.flush()
        return written

    def flush(self) -> None:
        try:
            self._logfile.flush()
        except (OSError, ValueError) as exc:
            if not self._log_flush_failed:
                self._log_flush_failed = True
                try:
                    self._stream.write(
                        f"ERROR: run log flush failed ({exc})\n"
                    )
                except (OSError, ValueError):
                    pass
                alert_operator(
                    what="flush dependabot run log",
                    where="tools/dependabot_review.py, _Tee.flush",
                    cause=f"{type(exc).__name__}: {exc}",
                    consequence="run log may lag behind terminal output",
                )
        try:
            self._stream.flush()
        except (OSError, ValueError) as exc:
            # #1961: flush now runs on the write path, so a stream that
            # fails to flush would break output that previously worked.
            # Surface once to the log file and alert the operator (#4038).
            if not self._stream_flush_failed:
                self._stream_flush_failed = True
                try:
                    self._logfile.write(
                        f"ERROR: terminal stream flush failed ({exc})\n"
                    )
                except (OSError, ValueError):
                    pass
                alert_operator(
                    what="flush dependabot terminal stream",
                    where="tools/dependabot_review.py, _Tee.flush",
                    cause=f"{type(exc).__name__}: {exc}",
                    consequence="wrapped terminal stream could not be flushed",
                )

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _force_utf8_streams(streams=None) -> None:
    """#1876: make stdout/stderr UTF-8 regardless of how the tool was
    launched.

    `run()` captures subprocess output with errors="replace", so the
    captured str is always valid -- but ECHOING it crashed with
    UnicodeEncodeError when the console encoding was the Windows locale
    default (cp1252) and the subprocess emitted non-ASCII (vitest/jest
    box-drawing, pytest benchmark tables). The exception escaped
    process_repo's sequential path and killed the whole drain, printing
    an all-zero Summary that hid the PR's real outcome.

    The scheduled-run wrapper (private orchestration repo, #2156) sets
    PYTHONIOENCODING/PYTHONUTF8, so
    the scheduled task never hit this -- correctness depended on the
    launcher, leaving every manual run (including the /dependabot skill)
    unprotected. #1839 widened the exposure: before it the tool never
    ran npm, so JS output never reached the echo path.
    """
    for stream in (streams if streams is not None
                   else (sys.stdout, sys.stderr)):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            # Not a reconfigurable TextIOWrapper (already wrapped, or a
            # test double). _Tee.write's fallback covers this case.
            pass


def setup_run_log(log_dir: Path = RUN_LOG_DIR):
    """Open a timestamped per-run log and tee stdout/stderr into it.

    Returns the log path, or None when the log could not be created (the
    run proceeds terminal-only — a warning says so).

    #1961: the handle is line-buffered so the file is readable during the
    run even if the `_Tee.write` flush is ever lost to a later edit. The
    flush in `_Tee.write` is the load-bearing half (it reaches the
    redirected stdout too); this is the cheap second layer.
    """
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        log_path = log_dir / f"{stamp}.log"
        logfile = open(log_path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 — lives for the process
    except OSError as e:
        print(f"ERROR: run log unavailable ({e}); continuing terminal-only",
              file=sys.stderr)
        alert_operator(
            what="open dependabot per-run log",
            where="tools/dependabot_review.py, setup_run_log",
            cause=f"{type(e).__name__}: {e}",
            consequence="run continues terminal-only without a per-run log file",
        )
        return None
    sys.stdout = _Tee(sys.stdout, logfile)
    sys.stderr = _Tee(sys.stderr, logfile)
    return log_path
# Windows-only creationflag that isolates each child subprocess in its
# own process group. Without this, parent + child share a console
# group, so a child-side console event (e.g. pytest dying during
# config init when an import-time error fires, or `gh` shutting down
# after an HTTP error) can propagate as a CTRL_C_EVENT to the parent
# Python process and be received as SIGINT -- which the main thread
# raises as `KeyboardInterrupt`. This was tonight's "phantom Ctrl-C"
# (#1172): the user wasn't pressing anything, but pytest's collection
# crash on AZ #1097 (langchain-core 1.3.3 breaks test_auth_middleware
# import) propagated a console signal up. On non-Windows platforms
# the flag value is 0 (no-op); subprocess.CREATE_NEW_PROCESS_GROUP is
# only defined on Windows so the conditional protects portability.
_CREATION_FLAGS = (
    subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
)
# Issue #1091: --fleet mode uses gh repo list to enumerate user-owned repos.
# Cap at 200 — well above current ~60-repo count without paginating.
FLEET_REPO_LIMIT = 200
# #4750: on a private repository every approval and merge, and every
# @dependabot rebase or recreate, runs workflows that spend GitHub Actions
# minutes; public repositories run them free. The operator paused private
# repositories on 2026-11-13 until December.
# #5105: this constant is the standing switch for private repositories in a
# fleet sweep. On (the default since #5105), a fleet sweep acts on private
# repositories only while this calendar month's private Actions Linux minutes
# stay strictly below PRIVATE_MINUTES_CEILING, and fails closed to public-only
# when the billing usage cannot be read. Off, every fleet sweep is
# public-only. A sweep of one named repository (--repo) reads no billing and
# acts on a private repository only with --include-private, as before #5105.
INCLUDE_PRIVATE_REPOS = True
# #5105: the operator's ruling of 2026-12-16: 2,500 private Linux minutes per
# calendar month, leaving 500 of the 3,000-minute allowance spare.
# --private-minutes-ceiling overrides it for one run.
PRIVATE_MINUTES_CEILING = 2500
# #5105: the billing usage entries that count against the ceiling.
BILLING_SKU = "Actions Linux"
BILLING_UNIT = "Minutes"
BILLING_TIMEOUT_S = 60
VISIBILITY_TIMEOUT_S = 60
# #4750: each repository's visibility as GitHub reported it in this run,
# keyed by owner/name. main() empties it at the start of every run, and
# list_fleet_repos fills it from the fleet listing; repo_is_public asks GitHub
# for any repository the listing did not cover.
_REPO_VISIBILITY: dict[str, str] = {}
# GitHub returns different strings for the same bot depending on API surface:
#   - REST API / web UI:              "dependabot[bot]"
#   - gh CLI GraphQL .author.login:   "app/dependabot"
# Accept both forms at the hard gate — still refuses anything else.
ACCEPTED_AUTHORS: tuple[str, ...] = ("dependabot[bot]", "app/dependabot")
POLL_INTERVAL_S = 10
# Issue #971: 300s default was too tight; ~10% of fleet runs missed the
# Cerberus-AZ approval window. 900s covers the observed tail. The
# fleet_delete_pr_sentinel.py companion also uses 900s after #981.
MERGEABLE_TIMEOUT_S = 900
PYTEST_TIMEOUT_S = 1800
POETRY_INSTALL_TIMEOUT_S = 600
# #1839: npm install can be slow on first run (puppeteer-class postinstall
# downloads); test budget mirrors pytest's.
NPM_INSTALL_TIMEOUT_S = 900
NPM_TEST_TIMEOUT_S = 1800
# Pytest exit codes since pytest 5.0 (2019):
#   0 = all tests passed
#   1 = a test failed
#   2 = interrupted (Ctrl-C, etc.)
#   3 = internal error
#   4 = usage error
#   5 = no tests collected
# Exit 5 means the repo has no test suite (decorative-deps honeypot,
# scaffold-only repos). A dependency bump cannot turn N>0 tests into 0,
# so exit 5 reliably means "nothing to break" -- safe to treat as a
# pass for the dep-bump gate. Pre-#1397 the gate was `if exit_code != 0`
# which deferred every clean PR in any test-less repo (the honeypot
# never merged a single dependabot PR in 7 months for this reason).
# ADR 00001 sec 6 + the honeypot CLAUDE.md previously claimed
# "pytest returns 0 when no tests collected" -- that was true on
# pytest <5.0; doc fix tracked separately.
PYTEST_EXIT_NO_TESTS_COLLECTED = 5
# #1838: shared prefix for every review body this tool posts. Both the
# posting sites (approve + deferral reviews) and the skip-detection in
# already_deferred_at_head key on this string -- if it drifts, the skip
# silently disarms and standing deferrals go back to daily re-audits.
REVIEW_BODY_PREFIX = "Automated review via tools/dependabot_review.py"
# #1947: how many deferrals at the SAME head SHA before the skip engages.
# 1 (the original #1838 behaviour) made a nondeterministic failure
# permanently sticky: re-running the test is the only thing that can clear
# a flake, and skipping on the first deferral prevented exactly that. 3
# keeps the anti-spam benefit for genuinely-red repos -- they cost a
# bounded number of audits rather than one per day forever -- while giving
# a flake two more chances to come up green. `--reaudit-all` sets this to
# 0, disabling the skip entirely for a run (audits everything; strictly
# more verification, never less).
SKIP_AFTER_DEFERRALS = 3
# #2155: how many never-audited PRs the pre-pass may take before the normal
# alphabetical sweep runs. Repos process in sorted-name order, so under a
# --limit budget the alphabetically-early repos spend it and the tail is
# skipped "(queue untouched)" EVERY day -- deterministically the same tail,
# so a PR there can go unaudited forever rather than merely late. Two repos'
# PRs had never received a single automated review.
#
# 5 is a floor on tail progress, not a redistribution: it guarantees the
# starved end of the fleet gets some budget every run while leaving the
# majority to the normal sweep. It does NOT raise the total (--limit is
# unchanged, #1339 stands) and it does not reorder anything else.
ZERO_REVIEW_PREPASS_MAX = 5
# #4736: files whose presence on the base branch means the suite guards its
# fake absolute roots (#4706). A closed set, checked for every repo the
# nightly tests. On Windows an unguarded suite turns each fake root its tests
# hand the code (/tmp/repo, /nonexistent, ...) into a real folder at the top
# of the C: drive, so a head that predates the guard is never tested as is.
FAKE_ROOT_GUARD_PATHS: tuple[str, ...] = ("tests/fake_root_guard.py",)
# The branch the guard is read from. The rest of this tool assumes `main`
# too: create_audit_worktree cuts from it and is_pr_branch_stale compares
# against it.
BASE_BRANCH = "main"
# #4737: the exit code run() reports for a command that hit its timeout.
TIMEOUT_EXIT = 124
# #4737: how long the pipes may stay open once the tree is killed before the
# kill is reported as failed.
KILL_DRAIN_TIMEOUT_S = 60
# #4737 R3: after this many runs began a PR at one head and recorded no
# outcome, the next run defers it without running it.
IN_FLIGHT_STRIKES = 2
# #4737 R1: the only outcomes a tested PR can end with.
OUTCOME_STATUSES: tuple[str, ...] = ("merged", "deferred", "errored")
# Every list a run's summary prints, in process_repo's result dict.
RESULT_KEYS: tuple[str, ...] = (
    "merged", "deferred", "errored", "limit_skipped", "skipped_unchanged",
)
# #4746: the review kinds the tool posts, as GitHub names their states.
REVIEW_APPROVED = "APPROVED"
REVIEW_COMMENTED = "COMMENTED"
REVIEW_KINDS: tuple[str, ...] = (REVIEW_APPROVED, REVIEW_COMMENTED)


class Outcome(str):
    """A tested PR's status, carrying the reason it was reached (#4737).

    It is a str, so every caller that compares the status with "merged",
    "deferred" or "errored", or indexes a result dict by it, keeps working;
    process_repo reads `.reason` for the one OUTCOME line it prints.
    """

    reason: str

    def __new__(cls, status: str, reason: str) -> Self:
        if status not in OUTCOME_STATUSES:
            raise ValueError(f"unknown PR outcome {status!r}")
        obj = super().__new__(cls, status)
        obj.reason = reason
        return obj


@dataclass
class PRInfo:
    number: int
    title: str
    author_login: str
    body: str
    head_ref: str
    # #1838: current head SHA (headRefOid). "" when the listing did not
    # provide one; every consumer must treat "" as "unknown, re-audit".
    head_oid: str = ""
    # #2155: ISO-8601 creation time, used to order the zero-review pre-pass
    # oldest-first ACROSS repos. PR numbers are per-repo and say nothing
    # about relative age between them, so they cannot order a fleet queue.
    # "" sorts last -- an unknown age must not jump the queue.
    created_at: str = ""


class PRBudget:
    """Thread-safe cap on PRs processed per run (#1339).

    The honeypot produces 30-50+ open PRs at once; an uncapped sweep is a
    ~60-contribution single-day spike that rescales the operator's entire
    contribution graph. ``--limit N`` turns the drain into a calibrated
    daily harvest.

    A PR consumes budget when processing STARTS, regardless of outcome —
    merged and deferred PRs each generate a review event (the unit the
    operator is budgeting), and an errored attempt already spent the
    attempt. Thread-safe by construction even though the limit path runs
    sequentially today, so a future parallel+limit combination cannot
    silently overshoot.
    """

    def __init__(self, limit: int):
        self._limit = limit
        self._lock = threading.Lock()
        self._used = 0

    def try_acquire(self) -> bool:
        """Reserve one PR slot; False when the budget is spent."""
        with self._lock:
            if self._used < self._limit:
                self._used += 1
                return True
            return False

    @property
    def exhausted(self) -> bool:
        with self._lock:
            return self._used >= self._limit

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    @property
    def limit(self) -> int:
        return self._limit


class ReviewTally:
    """Thread-safe count of the reviews a run posted, by kind (#4746).

    approve_pr and review_comment_on_pr each record their kind once
    GitHub accepts the review, so main()'s Summary counts what was posted.
    Before #4746 the Summary inferred the counts from the outcome lists,
    and a PR approved and then deferred or errored was miscounted.
    process_repo runs in ThreadPoolExecutor workers in --fleet mode, so
    every access holds the lock.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._counts = dict.fromkeys(REVIEW_KINDS, 0)

    def record(self, kind: str) -> None:
        """Count one posted review of ``kind``; an unknown kind raises."""
        if kind not in REVIEW_KINDS:
            raise ValueError(f"unknown review kind {kind!r}; expected one "
                             f"of {REVIEW_KINDS}")
        with self._lock:
            self._counts[kind] += 1

    def count(self, kind: str) -> int:
        with self._lock:
            return self._counts[kind]

    def reset(self) -> None:
        with self._lock:
            self._counts = dict.fromkeys(REVIEW_KINDS, 0)


# #4746: the reviews this process has posted. main() resets it at the start
# of a run and prints its counts in the Summary.
REVIEW_TALLY = ReviewTally()


class InFlightLedgerError(RuntimeError):
    """The in-flight ledger file cannot be read as a ledger (#4737 R3).

    Raised instead of resetting the file: a reset would forget the runs that
    began a PR and recorded no outcome, which is the record R3 keeps.
    """


class InFlightLedger:
    """The PRs a run began and has not yet recorded an outcome for (#4737 R3).

    The file is JSON keyed by ``"<repo>#<pr>"``; each entry is
    ``{"head": sha, "runs": [run_label, ...]}``. ``begin`` is called just
    before a PR is tested and ``clear`` once its outcome is recorded, so an
    entry that survives names every run that started the PR at that head and
    never finished it. A missing file is an empty ledger. Every read goes to
    disk under one lock, so repo workers on threads share it safely, and every
    write replaces the file atomically.
    """

    def __init__(self, path: Path, run_label: str):
        self.path = Path(path)
        self.run_label = run_label
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise InFlightLedgerError(
                f"in-flight ledger {self.path} is not valid JSON ({exc}); "
                f"it was left as it is"
            ) from exc
        if not isinstance(data, dict):
            raise InFlightLedgerError(
                f"in-flight ledger {self.path} holds a JSON "
                f"{type(data).__name__}, not an object; it was left as it is"
            )
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
        os.replace(tmp, self.path)

    def entry(self, key: str) -> dict | None:
        """The entry for ``key``, or None when no run left one."""
        with self._lock:
            return self._load().get(key)

    def begin(self, key: str, head: str) -> None:
        """Record that this run began ``key`` at ``head``.

        The run is appended when the entry's head is ``head``; a new head
        starts the count again from this run.
        """
        with self._lock:
            data = self._load()
            current = data.get(key)
            if isinstance(current, dict) and current.get("head") == head:
                runs = list(current.get("runs") or []) + [self.run_label]
            else:
                runs = [self.run_label]
            data[key] = {"head": head, "runs": runs}
            self._save(data)

    def clear(self, key: str) -> None:
        """Remove ``key``'s entry; its outcome has been recorded."""
        with self._lock:
            data = self._load()
            if key in data:
                del data[key]
                self._save(data)


# ---------------------------------------------------------------------------
# Subprocess wrapper — every command is visible
# ---------------------------------------------------------------------------

def run(cmd: list[str], cwd: str | None = None,
        timeout: int | None = None,
        quiet_on_failure: bool = False,
        env: dict[str, str] | None = None,
        kill_tree: bool = False) -> subprocess.CompletedProcess:
    """Run a subprocess and echo the command to stdout.

    `kill_tree=True` (#4737) makes the timeout real for a command whose
    child spawns children of its own, as `poetry run pytest` does: see
    `_run_killing_tree`. Only the pytest gate passes it; the other unbounded
    call sites are #1966's.

    `encoding="utf-8", errors="replace"` is mandatory on Windows.
    Default `text=True` decodes with the system locale (cp1252 on most
    Windows installs), which crashes in `_readerthread` if any
    subprocess emits a non-cp1252 byte (e.g. `git worktree list` output,
    `gh pr` body containing an em-dash, pytest output with a non-ASCII
    test name). The reader thread crash leaves stdout silently empty,
    so the caller sees CompletedProcess with no output and proceeds as
    if the command succeeded -- which is catastrophic on the merge path.
    UTF-8 + replace tolerates any byte stream without crashing.

    On non-zero exit, prints stderr (or stdout if stderr is empty) so
    the operator sees WHY a command failed. Without this, every "ERROR:
    X failed" line in the per-PR trace was uninformative -- and worse,
    sometimes gh CLI returns non-zero on success (e.g. emits a warning
    but the operation completed), so the caller can't trust the exit
    code alone. Truncated to 500 chars to bound the noise.

    `quiet_on_failure=True` suppresses the error print for calls where
    non-zero is the expected filter signal (e.g. probing for the
    existence of a file in the fleet enumeration -- a 404 just means
    "this repo doesn't have pyproject.toml", not "something broke").
    """
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    print(f"  [{ts}] $ {' '.join(cmd)}")
    if kill_tree:
        result, timed_out = _run_killing_tree(cmd, cwd, timeout, env)
        if timed_out:
            return result
    else:
        try:
            result = subprocess.run(
                cmd, cwd=cwd, capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=timeout, check=False,
                creationflags=_CREATION_FLAGS,
                env=env,
            )
        except subprocess.TimeoutExpired:
            ts2 = datetime.datetime.now().strftime("%H:%M:%S")
            cmd_str = " ".join(cmd)
            print(f"  [{ts2}] TIMEOUT after {timeout}s")
            print(f"  ERROR: [{ts2}] TIMEOUT after {timeout}s running: {cmd_str}",
                  file=sys.stderr)
            alert_operator(
                what=f"run subprocess ({cmd[0] if cmd else '?'})",
                where="tools/dependabot_review.py, run",
                cause=f"command timed out after {timeout}s: {cmd_str[:200]}",
                consequence=f"returning exit {TIMEOUT_EXIT} to caller",
            )
            return subprocess.CompletedProcess(
                cmd, returncode=TIMEOUT_EXIT, stdout="", stderr="TIMEOUT")
    if result.returncode != 0 and not quiet_on_failure:
        _print_output_tail(result)
    return result


def _print_output_tail(result: subprocess.CompletedProcess) -> None:
    """Print the tail of a failed command's stderr, or of its stdout."""
    stderr = (result.stderr or "").strip()
    stdout = (result.stdout or "").strip()
    ts3 = datetime.datetime.now().strftime("%H:%M:%S")
    # Show the TAIL of the output (last 2000 chars), not the head.
    # Pytest's failure summary, mypy's error counts, gh's last
    # response, git's actual error line -- all live at the END of
    # subprocess output. The original 500-char head capture was
    # consistently showing only the boring lead-in (e.g. pytest
    # progress dots) and missing the actual failure details that
    # make diagnosis possible.
    if stderr:
        tail = stderr[-2000:] if len(stderr) > 2000 else stderr
        prefix = "tail" if len(stderr) > 2000 else "all"
        print(f"  [{ts3}] [exit {result.returncode}] stderr ({prefix}, {len(stderr)} chars):")
        for line in tail.splitlines():
            print(f"  | {line}")
    elif stdout:
        tail = stdout[-2000:] if len(stdout) > 2000 else stdout
        prefix = "tail" if len(stdout) > 2000 else "all"
        print(f"  [{ts3}] [exit {result.returncode}] stdout ({prefix}, {len(stdout)} chars):")
        for line in tail.splitlines():
            print(f"  | {line}")
    else:
        print(f"  [{ts3}] [exit {result.returncode}] (no output)")


def _run_killing_tree(
    cmd: list[str], cwd: str | None, timeout: int | None,
    env: dict[str, str] | None,
) -> tuple[subprocess.CompletedProcess, bool]:
    """Run `cmd` and, on timeout or interruption, kill its whole tree (#4737).

    `subprocess.run`'s timeout kills only the process it started. On
    Windows that is `poetry`; the pytest grandchild keeps the inherited
    pipes open, and the `communicate()` that follows the kill waits for it.
    That is how ten of twelve November runs of PR #4315 lasted past
    PYTEST_TIMEOUT_S with no TIMEOUT line. `kill_process_tree` kills the
    descendants too (`taskkill /T` on Windows, the process group elsewhere).

    Off Windows the child starts a session of its own, so its process group
    is not ours and the group kill cannot reach this process.

    Returns (result, timed_out). On a timeout the result's exit code is
    TIMEOUT_EXIT and its stdout is what the command wrote before the kill.
    Raises ProcessTreeKillError when the tree could not be killed, or its
    pipes are still open KILL_DRAIN_TIMEOUT_S after the kill. Any exception
    raised while waiting, KeyboardInterrupt included, kills the tree first
    and then propagates unchanged.
    """
    extra: dict = {} if sys.platform == "win32" else {"start_new_session": True}
    proc = subprocess.Popen(
        cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        creationflags=_CREATION_FLAGS, env=env, **extra,
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        ts = datetime.datetime.now(datetime.UTC).astimezone().strftime("%H:%M:%S")
        print(f"  [{ts}] TIMEOUT after {timeout}s -- killing the process "
              f"tree of pid {proc.pid} (#4737)")
        kill_process_tree(proc.pid)
        try:
            partial, _ = proc.communicate(timeout=KILL_DRAIN_TIMEOUT_S)
        except subprocess.TimeoutExpired as exc:
            raise ProcessTreeKillError(
                f"the pipes of pid {proc.pid} are still open "
                f"{KILL_DRAIN_TIMEOUT_S}s after its tree was killed; a "
                f"descendant survived (#4737)") from exc
        result = subprocess.CompletedProcess(
            cmd, returncode=TIMEOUT_EXIT, stdout=partial or "",
            stderr="TIMEOUT")
        if (partial or "").strip():
            print("  output before the kill:")
            _print_output_tail(subprocess.CompletedProcess(
                cmd, returncode=TIMEOUT_EXIT, stdout=partial, stderr=""))
        return result, True
    except BaseException:
        # The tree must not outlive the wait: a KeyboardInterrupt here used
        # to leave pytest running on while cleanup removed its worktree.
        try:
            kill_process_tree(proc.pid)
        except ProcessTreeKillError:
            pass  # kill_process_tree printed ERROR [KILL]; the original propagates
        raise
    return subprocess.CompletedProcess(
        cmd, returncode=proc.returncode, stdout=stdout, stderr=stderr), False


def run_gh_with_body(args_pre: list[str], body: str) -> subprocess.CompletedProcess:
    """Run a gh command, passing `body` via --body-file to avoid argv size limits.

    Windows CreateProcess rejects command lines over ~32K chars (WinError 206).
    Dependabot multi-package PR bodies regularly exceed this with embedded
    release notes. --body-file makes gh read the body from disk instead of
    argv, sidestepping the limit on every platform.
    """
    # #5109: under the checkout's gitignored data/scratch-<date>-<topic>/,
    # the house convention, never the system temp folder. The lock keeps a
    # worker from removing the folder while another writes into it.
    folder = body_file_dir()
    with _BODY_DIR_LOCK:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".md", delete=False, encoding="utf-8", dir=folder,
        ) as tf:
            tf.write(body)
            tmp_path = tf.name
    try:
        return run(args_pre + ["--body-file", tmp_path])
    finally:
        with _BODY_DIR_LOCK:
            Path(tmp_path).unlink(missing_ok=True)
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()


#: #5109: the checkout's gitignored data/, which holds its scratch folders.
BODY_FILE_ROOT = Path(__file__).resolve().parent.parent / "data"
_BODY_DIR_LOCK = threading.Lock()


def body_file_dir() -> Path:
    """Today's folder for --body-file bodies: data/scratch-<date>-dependabot-bodies/ (#5109)."""
    day = datetime.datetime.now(datetime.UTC).astimezone().date().isoformat()
    return BODY_FILE_ROOT / f"scratch-{day}-dependabot-bodies"


# ---------------------------------------------------------------------------
# PR enumeration
# ---------------------------------------------------------------------------

class PRListError(Exception):
    """#1370: raised by list_dependabot_prs when `gh pr list` fails.

    Replaces a former sys.exit. list_dependabot_prs runs inside
    ThreadPoolExecutor workers (process_repo) in --fleet mode; sys.exit
    raised SystemExit (BaseException), which escaped main()'s
    worker-aggregation `except Exception` and truncated the fleet
    summary. A plain Exception is caught by process_repo, recorded as an
    errored entry for that repo, and the sweep continues."""


def list_dependabot_prs(repo: str) -> list[PRInfo]:
    result = run([
        "gh", "pr", "list", "--repo", repo,
        "--author", "app/dependabot",
        "--state", "open",
        "--json", "number,title,author,body,headRefName,headRefOid,createdAt",
    ])
    if result.returncode != 0:
        raise PRListError(
            f"Failed to list PRs for {repo}: {(result.stderr or '').strip()[:200]}"
        )
    raw = json.loads(result.stdout or "[]")
    return [
        PRInfo(
            number=r["number"],
            title=r["title"],
            author_login=r["author"]["login"],
            body=r["body"] or "",
            head_ref=r["headRefName"],
            head_oid=r.get("headRefOid") or "",
            created_at=r.get("createdAt") or "",
        )
        for r in raw
    ]


def count_packages(body: str) -> int:
    """Count 'Updates `pkg`' blocks in the PR body — one per package bumped."""
    return len(re.findall(r"Updates `[^`]+`", body))


# ---------------------------------------------------------------------------
# Hard gates
# ---------------------------------------------------------------------------

def verify_author(pr: PRInfo) -> bool:
    if pr.author_login not in ACCEPTED_AUTHORS:
        print(f"  REFUSE: PR #{pr.number} author is '{pr.author_login}', "
              f"expected one of {ACCEPTED_AUTHORS} — this script operates only "
              f"on dependabot PRs")
        return False
    return True


# ---------------------------------------------------------------------------
# Worktree + env setup
# ---------------------------------------------------------------------------

def create_audit_worktree(
    target_repo: Path, pr_number: int
) -> tuple[Path, str] | tuple[None, None]:
    """#1360: operate on `target_repo`'s git, not the script's invocation
    directory. Worktree path is `{target_repo.parent}/{target_repo.name}-
    dependabot-{N}`, hosted by `target_repo.git/worktrees/`. Pre-#1360
    this used a single main_repo (AssemblyZero) for every fleet repo's
    PRs, polluting AZ's git objects.

    #1370: returns (None, None) on worktree-add failure instead of
    sys.exit. This function runs inside ThreadPoolExecutor workers in
    --fleet mode; sys.exit raises SystemExit (a BaseException, not
    Exception), which escaped the worker-aggregation `except Exception`
    in main() and silently truncated the fleet summary -- every PR
    processed AFTER the failing one was dropped from the merged/deferred/
    errored counts even though the work had completed. Returning a
    sentinel lets process_pr record this PR as 'errored' and the sweep
    continue to the next PR / repo, so the summary stays truthful."""
    worktree = target_repo.parent / f"{target_repo.name}-dependabot-{pr_number}"
    branch = f"dependabot-audit-{pr_number}"
    result = run(["git", "-C", str(target_repo), "worktree", "add",
                  "--relative-paths", str(worktree), "-b", branch, "main"])
    if result.returncode != 0:
        err_text = (result.stderr or "").strip()
        if is_git_access_refusal(err_text):
            msg = diagnose_git_refusal(err_text, target_repo)
            print(f"  ERROR: {msg}", file=sys.stderr)
        else:
            msg = f"could not create worktree at {worktree}: {err_text[:200]}"
            print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"create audit worktree for PR #{pr_number}",
            where="tools/dependabot_review.py, create_audit_worktree",
            cause=msg,
            consequence=f"PR #{pr_number} cannot be audited and will be recorded errored",
            repo=target_repo.name,
        )
        return None, None
    return worktree, branch


def checkout_pr_into_worktree(worktree: Path, pr_number: int, repo: str) -> bool:
    # --detach: do NOT create a local branch named after the PR's headRefName
    # (e.g., "dependabot/pip/pip-foo"). cleanup_worktree only deletes the audit
    # branch we created in create_audit_worktree; without --detach, the dep
    # branch survives every "successful" cleanup and accumulates as orphan
    # local refs. (#1107)
    result = run(["gh", "pr", "checkout", str(pr_number), "--repo", repo, "--detach"],
                 cwd=str(worktree))
    return result.returncode == 0


def fake_root_guard_gap(worktree: Path, rev: str = "HEAD",
                        fetch: bool = True) -> tuple[list[str], str]:
    """#4736: the fake-root guard files the base branch has and `rev` lacks.

    Returns (missing, error). `missing` names each FAKE_ROOT_GUARD_PATHS
    entry present at origin/BASE_BRANCH and absent at `rev`; empty means
    `rev` may be tested. `error` is set when either could not be read, and
    then nothing may be tested.

    The base is read from origin, fetched first, and never from the local
    `main`: the audit worktree is cut from the primary checkout's local
    `main`, which can lag origin, and a stale local `main` must not hide
    the guard. `fetch=False` reuses a fetch already made in this worktree.
    """
    base = f"origin/{BASE_BRANCH}"
    try:
        if fetch:
            fetched = run(["git", "fetch", "origin", BASE_BRANCH],
                          cwd=str(worktree))
            if fetched.returncode != 0:
                return [], (f"could not fetch {BASE_BRANCH} from origin "
                            f"(exit {fetched.returncode})")
        missing: list[str] = []
        for path in FAKE_ROOT_GUARD_PATHS:
            on_base = run(["git", "ls-tree", base, "--", path],
                          cwd=str(worktree))
            at_rev = run(["git", "ls-tree", rev, "--", path],
                         cwd=str(worktree))
            for listing, where in ((on_base, base), (at_rev, rev)):
                if listing.returncode != 0:
                    return [], (f"`git ls-tree {where} -- {path}` failed "
                                f"(exit {listing.returncode})")
            if (on_base.stdout or "").strip() and not (at_rev.stdout or "").strip():
                missing.append(path)
    except OSError as err:
        return [], f"worktree unusable ({err})"
    return missing, ""


# #2126: the audit venv is destroyed and rebuilt from scratch for every PR
# (evict_poetry_venv, below), so every locked binary dependency must have a
# wheel for whichever interpreter poetry resolves. On this machine poetry
# resolves Python 3.14, the lock pins numpy 2.2.6 (which publishes no cp314
# wheel), pip falls back to a source build, and the build fails for want of a
# C compiler -- for EVERY PR, including a no-change baseline checkout of main.
#
# CI never hits this because it restores a cached .venv keyed on poetry.lock
# with a `venv-${{ runner.os }}-` restore-key fallback, so it installs only the
# delta and never rebuilds numpy. That makes CI green and the local gate red
# for the same commit, which is what made this look like a per-PR problem for
# five days.
#
# When set, the audit venv is pinned to this interpreter before install.
# Unset means "whatever poetry picks", i.e. the previous behaviour.
AUDIT_PYTHON: str | None = os.environ.get("DEPENDABOT_AUDIT_PYTHON") or None


def evict_poetry_venv(worktree: Path) -> bool:
    """Fix 5 / #944 — evict poetry-cached venv to release Windows file locks.

    Returns True on success (or when not a poetry project), False on error (#4038).
    """
    if not (worktree / "pyproject.toml").exists():
        return True
    result = run(["poetry", "env", "remove", "--all"], cwd=str(worktree))
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:300]
        print(
            f"  ERROR: `poetry env remove --all` failed in {worktree} "
            f"(exit {result.returncode}): {detail}",
            file=sys.stderr,
        )
        alert_operator(
            what=f"evict poetry venv in {worktree}",
            where="tools/dependabot_review.py, evict_poetry_venv",
            cause=f"poetry env remove --all exited {result.returncode}: {detail}",
            consequence="audit venv eviction failed; refusing to ignore",
        )
        return False
    return True


def _clean_subprocess_env() -> dict[str, str]:
    """Return os.environ minus poetry-activation hints.

    The tool is invoked via `poetry run python tools/dependabot_review.py`,
    which sets VIRTUAL_ENV (and sometimes POETRY_ACTIVE) in this process'
    environment pointing at AssemblyZero's own venv. If those leak into the
    subprocess env when we shell out to `poetry install` / `poetry run
    pytest` against a TARGET repo's worktree, poetry treats the venv as
    already-activated and skips per-cwd resolution -- every audit then runs
    in AZ's venv instead of the target's own.

    Symptom that surfaced this: sqlalchemy/sqlite tracebacks in pytest
    output for dispatch/Talos/patent-general (none of which depend on
    sqlalchemy), all routed through `assemblyzero-tools-{hash}` venv paths.
    """
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    return env


def _has_dev_group(pyproject: Path) -> bool:
    """Return True iff pyproject.toml declares a `dev` poetry group.

    Recognizes [tool.poetry.group.dev] (Poetry-native) and
    [dependency-groups] dev = [...] (PEP 735).
    """
    with pyproject.open("rb") as f:
        data = tomllib.load(f)
    poetry_groups = data.get("tool", {}).get("poetry", {}).get("group", {})
    if "dev" in poetry_groups:
        return True
    return "dev" in data.get("dependency-groups", {})


def install_deps(worktree: Path) -> bool:
    """Install project dependencies, plus the `dev` group when present.

    AssemblyZero declares pytest under PEP 735 `[dependency-groups]
    dev = [...]`, which `poetry install` (no flags) does NOT include by
    default -- the audit venv ends up without pytest and every test run
    fails with `ModuleNotFoundError: No module named 'pytest'` regardless
    of whether the dep upgrade actually broke anything. The fleet CI
    workflow already passes `--with dev` for the same reason; mirroring
    that here makes the audit venv match production.

    `--with dev` is only added when pyproject.toml actually declares the
    group. Poetry errors out (does NOT warn) on `--with dev` when the
    group is absent, so passing it unconditionally defers any repo that
    has no dev group for a tool-level reason unrelated to the dep upgrade.

    `--no-root` skips installing the project itself, only its dependencies.
    Required for decorative-deps fixture repos that have
    no src/ directory -- without --no-root, every fleet sweep on such a
    PR errors with "No file/folder found for package <name>". The fleet
    sweep tests dep upgrades, not the project's own code, so installing
    the root is unnecessary in every case.
    """
    pyproject = worktree / "pyproject.toml"
    if not pyproject.exists():
        return True  # Not a poetry project
    # #2126: pin the interpreter before poetry creates the venv, so a locked
    # binary dependency without a wheel for the default interpreter cannot
    # turn every audit into a source build. Failure here is reported as an
    # install failure, which it is -- there is no venv to install into.
    if AUDIT_PYTHON:
        env_result = run(["poetry", "env", "use", AUDIT_PYTHON],
                         cwd=str(worktree), env=_clean_subprocess_env())
        if env_result.returncode != 0:
            return False
    cmd = ["poetry", "install", "--no-root"]
    if _has_dev_group(pyproject):
        cmd.extend(["--with", "dev"])
    result = run(cmd, cwd=str(worktree), timeout=POETRY_INSTALL_TIMEOUT_S,
                 env=_clean_subprocess_env())
    return result.returncode == 0


# ---------------------------------------------------------------------------
# Test gate
# ---------------------------------------------------------------------------

def run_tests(worktree: Path) -> int:
    # #1371: PYTHONDONTWRITEBYTECODE=1 stops Python from writing
    # __pycache__/*.pyc next to the target repo's test files during the audit
    # run. Without it, any target repo whose .gitignore lacks __pycache__/
    # ends up with untracked .pyc files that dirty the audit worktree, making
    # `git worktree remove` (no --force) refuse and leak the worktree.
    return run_tests_detailed(worktree)[0]


def run_tests_detailed(worktree: Path) -> tuple[int, str]:
    """#1992: as run_tests, but also returns captured output so the caller
    can compare WHICH tests failed against a baseline run of the base.

    #4737: the run kills pytest's whole process tree at PYTEST_TIMEOUT_S and
    then returns TIMEOUT_EXIT, which the caller records as a deferral."""
    pytest_env = _clean_subprocess_env()
    pytest_env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = run(["poetry", "run", "pytest", "-q", "--tb=short"],
                 cwd=str(worktree), timeout=PYTEST_TIMEOUT_S, env=pytest_env,
                 kill_tree=True)
    print(f"  pytest exit code: {result.returncode}")
    return result.returncode, (result.stdout or "") + (result.stderr or "")


# #1992: strip ANSI before matching -- vitest and jest colour their failure
# lines, so escape codes sit between the marker and the test name and
# defeat a naive pattern.
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# Failure-identifier patterns for the frameworks this fleet uses. Each must
# capture something stable enough to compare across two runs of one suite.
_FAILURE_PATTERNS = (
    re.compile(r"^FAILED\s+(\S+)", re.MULTILINE),                        # pytest
    # #2060: pytest COLLECTION errors (exit 2/3) print `ERROR <path>`, not
    # `FAILED`. Without this, a suite that dies at import parses to an
    # empty set on BOTH the PR and the baseline run, so the comparison is
    # impossible and every such PR defers as "baseline could not be
    # established" -- even when the base is equally broken and the bump
    # changes nothing. Seen stranding a repo's entire dependabot queue.
    re.compile(r"^ERROR\s+(\S+)", re.MULTILINE),                         # pytest collect
    re.compile(r"^\s*●\s+(.+?)\s*$", re.MULTILINE),                      # jest
    re.compile(r"^\s*[×✕]\s+(.+?)(?:\s+\d+\s*ms)?\s*$", re.MULTILINE),   # vitest
    re.compile(r"^\s*FAIL\s+(\S+)", re.MULTILINE),                       # file-level
)


def extract_failures(output: str) -> set[str]:
    """#1992: the set of failing-test identifiers in a gate's output.

    Used ONLY to decide whether a failing PR fails in exactly the ways its
    base already fails. An empty result means "could not determine", which
    callers MUST treat as non-exonerable -- never as "nothing failed".
    """
    text = _ANSI_RE.sub("", output or "")
    found: set[str] = set()
    for pattern in _FAILURE_PATTERNS:
        for m in pattern.finditer(text):
            ident = m.group(1).strip()
            # Drop trailing duration noise so one test compares equal
            # between runs.
            ident = re.sub(r"\s*\(?\d+(\.\d+)?\s*m?s\)?$", "", ident).strip()
            if ident and not ident.startswith("-"):
                found.add(ident)
    return found


def is_exonerated_by_baseline(pr_failures: set[str],
                              baseline_failures: set[str]) -> bool:
    """#1992: True iff every test failing WITH the bump was already failing
    WITHOUT it.

    Deliberately conservative -- this is the one place a red gate can still
    merge, so it must never fire on uncertainty:

    * either side unparseable (empty) -> False. An empty PR-failure set
      means the parser did not understand the output, NOT that nothing
      failed; treating it as exoneration would merge on ignorance.
    * a single failure absent from the baseline -> False. That is exactly
      the regression the gate exists to catch.
    """
    if not pr_failures or not baseline_failures:
        return False
    return pr_failures <= baseline_failures


def _npm_cmd() -> str:
    """npm on Windows is npm.cmd; CreateProcess does not apply PATHEXT,
    so a bare "npm" argv entry is unresolvable. shutil.which does apply
    it and returns the full shim path."""
    return shutil.which("npm") or "npm"


def _npm_test_script(pkg_dir: Path) -> str | None:
    """The package.json "test" script, or None when nothing is runnable.

    npm init's placeholder ("Error: no test specified" && exit 1) counts
    as no script -- running it can only exit 1 with a message that would
    then be misreported as a test failure instead of the real condition,
    which is "this package declares no tests".

    Raises ValueError on an unreadable or malformed package.json so the
    parse/read cause is never disguised as "no runnable npm test script" (#4038).
    """
    pkg = pkg_dir / "package.json"
    if not pkg.exists():
        return None
    try:
        with pkg.open("rb") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
        msg = f"cannot read {pkg}: {exc}"
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"read {pkg}",
            where="tools/dependabot_review.py, _npm_test_script",
            cause=msg,
            consequence="npm test script check failed loudly instead of treating manifest as test-less",
        )
        raise ValueError(msg) from exc
    script = (data.get("scripts") or {}).get("test")
    if not isinstance(script, str) or not script.strip():
        return None
    if "no test specified" in script:
        return None
    return script


def _remove_node_modules(pkg_dir: Path) -> bool:
    """#1839: the audit must delete what it created. `git worktree
    remove` (no --force; the force flag is banned) refuses on untracked
    files, and node_modules always lands in-tree. Windows needs the
    chmod-and-retry handler for readonly files (esbuild/sharp binaries,
    nested .git objects).

    Returns True when removed (or absent), False on refusal or error (#4038).
    """
    nm = pkg_dir / "node_modules"
    if not nm.exists():
        return True

    # #3518 ownership gate: only inside a LINKED worktree (the audit's own),
    # never a main checkout, whose node_modules is the operator's.
    def _rev(flag: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-C", str(pkg_dir), "rev-parse", "--path-format=absolute", flag],
            capture_output=True, text=True, check=False,
        )

    r_gd, r_common = _rev("--git-dir"), _rev("--git-common-dir")
    git_dir = (r_gd.stdout or "").strip() if r_gd.returncode == 0 else ""
    common = (r_common.stdout or "").strip() if r_common.returncode == 0 else ""
    if (
        r_gd.returncode != 0
        or r_common.returncode != 0
        or not git_dir
        or not common
        or Path(git_dir).resolve() == Path(common).resolve()
    ):
        err_detail = (r_gd.stderr or r_common.stderr or "").strip()[:200]
        rc_detail = (
            f" (git rev-parse rc={r_gd.returncode}/{r_common.returncode}: {err_detail})"
            if (r_gd.returncode != 0 or r_common.returncode != 0)
            else ""
        )
        msg = (
            f"REFUSED: {nm} is not inside a linked worktree{rc_detail}; "
            f"left in place."
        )
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"remove {nm}",
            where="tools/dependabot_review.py, _remove_node_modules",
            cause=msg,
            consequence="node_modules left in place; PR marked errored",
        )
        return False

    def _onexc(func, path, exc):
        os.chmod(path, stat.S_IWRITE)
        func(path)

    try:
        shutil.rmtree(nm, onexc=_onexc)
    except OSError as e:
        msg = (
            f"could not fully remove {nm}: {e} -- worktree "
            f"cleanup will likely refuse; manual cleanup needed."
        )
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"remove {nm}",
            where="tools/dependabot_review.py, _remove_node_modules",
            cause=msg,
            consequence="node_modules removal failed; PR marked errored",
        )
        return False
    return True


def run_js_gate(worktree: Path, js_dirs: list[str],
                output_sink: list[str] | None = None) -> tuple[bool, str]:
    """#1839: install + test gate for npm ecosystems, one pass per
    touched manifest directory.

    Per directory: `npm ci` when an npm lockfile exists (ci never writes
    the lockfile; it errors when manifest and lock are out of sync),
    else `npm install --no-package-lock` (yarn/pnpm repos still gate
    installability from package.json, and no untracked lockfile is
    generated). Then `npm test`, gated on exit code. A directory with no
    runnable test script fails the gate -- do not auto-merge unverified
    (the private fixture repo's issue #171, point 4). node_modules is
    removed on every exit path so worktree cleanup stays force-free.

    Returns (ok, desc); desc goes verbatim into the review body.
    """
    npm = _npm_cmd()
    parts: list[str] = []
    for d in js_dirs:
        pkg_dir = worktree if d == "." else worktree / d
        cleanup_failed = False
        try:
            if not (pkg_dir / "package.json").exists():
                msg = (
                    f"touched npm manifest directory '{d}' has no package.json "
                    f"-- cannot verify npm gate (#4038)"
                )
                print(f"  ERROR: {msg}", file=sys.stderr)
                alert_operator(
                    what=f"run npm gate in {pkg_dir}",
                    where="tools/dependabot_review.py, run_js_gate",
                    cause=msg,
                    consequence="npm gate failed instead of skipping missing manifest",
                )
                return False, msg
            try:
                script = _npm_test_script(pkg_dir)
            except (ValueError, OSError) as exc:
                return False, f"unreadable package.json in '{d}': {exc}"
            if script is None:
                return False, (
                    f"no runnable npm test script in '{d}' -- not "
                    f"auto-merging unverified (#1839)"
                )
            has_npm_lock = any(
                (pkg_dir / lf).exists()
                for lf in ("package-lock.json", "npm-shrinkwrap.json")
            )
            install_cmd = ([npm, "ci"] if has_npm_lock
                           else [npm, "install", "--no-package-lock"])
            result = run(install_cmd, cwd=str(pkg_dir),
                         timeout=NPM_INSTALL_TIMEOUT_S,
                         env=_clean_subprocess_env())
            if result.returncode != 0:
                return False, (f"npm install failed "
                               f"(exit {result.returncode}) in '{d}'")
            result = run([npm, "test"], cwd=str(pkg_dir),
                         timeout=NPM_TEST_TIMEOUT_S,
                         env=_clean_subprocess_env())
            print(f"  npm test exit code ('{d}'): {result.returncode}")
            if output_sink is not None:
                # #1992: hand the raw output back so the caller can compare
                # which tests failed against a baseline run of the base.
                output_sink.append((result.stdout or "")
                                   + (result.stderr or ""))
            if result.returncode != 0:
                return False, (f"npm test FAILED "
                               f"(exit {result.returncode}) in '{d}'")
            parts.append(f"npm test passed (exit 0) in '{d}'")
        finally:
            if _remove_node_modules(pkg_dir) is False:
                cleanup_failed = True
        if cleanup_failed:
            return False, (
                f"ERROR: node_modules cleanup failed in '{d}' -- "
                f"manual cleanup needed (#4038)"
            )
    return True, "; ".join(parts) if parts else "npm gate: nothing to run"


# ---------------------------------------------------------------------------
# PR mutation (only after both gates pass)
# ---------------------------------------------------------------------------

def inject_no_issue(pr: PRInfo, repo: str) -> bool:
    package_count = count_packages(pr.body)
    tag = (
        f"No-Issue: automated dependency update "
        f"({package_count} package{'s' if package_count != 1 else ''}, "
        f"approved after green test run via tools/dependabot_review.py)"
    )
    new_body = pr.body.rstrip() + "\n\n" + tag
    result = run_gh_with_body(
        ["gh", "pr", "edit", str(pr.number), "--repo", repo],
        new_body,
    )
    return result.returncode == 0


def approve_pr(pr_number: int, repo: str, gate_desc: str) -> bool:
    """#1839: the review body states WHICH gate actually ran. The prior
    fixed text claimed "test suite passed (exit 0)" even on the #1400
    skip path where no test ran -- a false audit record for npm/docker/
    actions PRs.

    #4746: a posted approval is recorded in REVIEW_TALLY, whatever the PR's
    outcome turns out to be."""
    result = run([
        "gh", "pr", "review", str(pr_number), "--repo", repo, "--approve",
        "--body",
        (
            f"{REVIEW_BODY_PREFIX} — gate: {gate_desc}. "
            "Deterministic gate; no LLM in loop. "
            "Author and exit-code gates enforced."
        ),
    ])
    if result.returncode != 0:
        return False
    REVIEW_TALLY.record(REVIEW_APPROVED)
    return True


def wait_for_mergeable(pr_number: int, repo: str) -> bool:
    """Poll until the PR is in a mergeable state. Returns True on success.

    Issue #971: accepts both 'clean' (all checks pass) and 'unstable'
    (only non-required checks failing — a squash merge succeeds
    in both cases). Today's pattern: legacy issue-reference checks fail
    on dependabot PRs even though the worker check passes; mergeable_state
    reports `unstable`, not `clean`. Branch protection is the actual gate.

    Issue #1399: 'blocked' is NOT a terminal state. It usually means
    cerberus-az has not approved yet (the body edit in inject_no_issue
    invalidates cerberus's prior approval; cerberus then re-evaluates,
    typically within 30s-300s but with a tail past 5+ minutes). Pre-#1399
    the loop bailed after the SECOND poll of 'blocked' (~10s total), which
    silently failed every PR where cerberus took longer than one
    POLL_INTERVAL_S cycle to arrive — #84 and #47 on 2026-05-29/30 are
    the documented cases. The fix: poll through 'blocked' until the full
    MERGEABLE_TIMEOUT_S budget is exhausted. The caller reclassifies a
    non-'dirty' timeout as deferred (not errored) since the approval
    persists and the next run picks the PR up cleanly.
    """
    start = time.time()
    deadline = start + MERGEABLE_TIMEOUT_S
    while time.time() < deadline:
        # #2702: three fields, not one. A merged PR reports `mergeable_state`
        # as `unknown` and never as `clean`, so a poll reading that field alone
        # cannot tell "not ready yet" from "finished without me", and waits out
        # its whole budget on a PR that landed by another route.
        result = run(["gh", "api", f"repos/{repo}/pulls/{pr_number}",
                      "--jq", ("{mergeable_state:.mergeable_state,"
                               "merged:.merged,state:.state}")])
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()[:300]
            msg = (
                f"mergeable_state query failed for {repo}#{pr_number} "
                f"(exit {result.returncode}): {detail}"
            )
            print(f"  ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what=f"poll mergeable_state for {repo}#{pr_number}",
                where="tools/dependabot_review.py, wait_for_mergeable",
                cause=msg,
                consequence="stopped polling mergeable_state immediately",
                repo=repo,
            )
            raise RuntimeError(msg)
        raw = (result.stdout or "").strip()
        try:
            payload = json.loads(raw or "{}")
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            # Said out loud on the FIRST poll, not discovered after 900
            # seconds. Stop polling immediately and alert (#3785, #4038).
            print(
                f"  ERROR: the mergeable query returned something this poll "
                f"cannot read ({raw[:120]!r}); stopping poll."
            )
            print(
                f"  ERROR: the mergeable query returned something this poll "
                f"cannot read ({raw[:120]!r}); stopping poll.",
                file=sys.stderr,
            )
            alert_operator(
                what=f"parse mergeable_state for {repo}#{pr_number}",
                where="tools/dependabot_review.py, wait_for_mergeable",
                cause=f"unreadable payload: {raw[:120]!r}",
                consequence="stopped polling mergeable_state on first unreadable response",
                repo=repo,
            )
            raise ValueError(  # noqa: TRY004
                f"not a pull request's state: unreadable mergeable payload {raw[:120]!r}"
            )
        state = str(payload.get("mergeable_state") or "")
        elapsed = int(time.time() - start)
        print(f"  mergeable_state: {state} (elapsed {elapsed}s)")
        verdict = poll_verdict(payload, accept_unstable=True)
        if verdict == VERDICT_READY:
            return True
        if verdict == VERDICT_GONE:
            print("  already merged or closed -- nothing left to wait for")
            return False
        if verdict == VERDICT_STUCK:
            # #1975: neither resolves by waiting. 'dirty' is a merge
            # conflict; 'behind' means the head is behind base and clears
            # only when the branch is rebased. Measured on the 2026-07-30
            # fleet run: 328 polls sat in 'behind' (~55 min) and 4 PRs
            # burned the full 900s budget without ever clearing. Bail now
            # and let the caller request a rebase. 'blocked' still polls
            # to timeout -- that one genuinely self-resolves when
            # cerberus-az approves, which is the #1399 finding.
            return False
        time.sleep(POLL_INTERVAL_S)
    elapsed = int(time.time() - start)
    print(f"  mergeable_state: timed out after {elapsed}s "
          f"(MERGEABLE_TIMEOUT_S={MERGEABLE_TIMEOUT_S})")
    return False


def _start_merge_driver(argv: list[str], *, capture_output: bool, text: bool,
                        check: bool, timeout: float) -> subprocess.CompletedProcess:
    """The one process a merge starts: the external merge driver (#4949)."""
    return subprocess.run(argv, capture_output=capture_output, text=text,
                          check=check, timeout=timeout)


# #4949: how each outcome of the external merge driver's Dependabot mode is
# recorded. Only `merged` is a merge; a hold or a refusal of its gates is a
# stated deferral (the approval stays and the next night asks again); any
# error is errored. None falls back to `gh pr merge`.
_DRIVER_STATUS = {
    _merge_driver.DEPENDABOT_MERGED: "merged",
    _merge_driver.DEPENDABOT_HELD: "deferred",
    _merge_driver.DEPENDABOT_REFUSED: "deferred",
    _merge_driver.DEPENDABOT_ERROR: "errored",
}
_DRIVER_SAYS = {
    _merge_driver.DEPENDABOT_MERGED: "merged by the external merge driver",
    _merge_driver.DEPENDABOT_HELD: "held by the external merge driver, not merged",
    _merge_driver.DEPENDABOT_REFUSED: "refused by the external merge driver, not merged",
    _merge_driver.DEPENDABOT_ERROR: "not merged: the external merge driver failed",
}


def squash_merge(pr_number: int, repo: str) -> Outcome:
    """Squash-merge the PR through the external merge driver's Dependabot
    mode (#4949), and return the stated outcome.

    The machine's `gh` wrapper refuses `gh pr merge` to everything but the
    merge driver, so the tool never calls it. The driver's path is
    AZ_MERGE_DRIVER; it runs once, under `/usr/bin/python3 -I`, checks the
    PR's gates itself, merges and confirms the squash on the base. Its four
    outcomes are recorded by `_DRIVER_STATUS`: merged only on its landed
    verdict. A driver that is not configured, lacks the mode, cannot start
    or fails is errored with the reason, never retried and never sent to gh.

    No per-PR alert is sent: an outcome other than merged is held for the
    run's one summary email (#5108), named there once.
    """
    landing = _merge_driver.land_dependabot(
        repo_slug=repo, pr_number=pr_number, runner=_start_merge_driver,
    )
    for line in landing.output.splitlines():
        print(f"    [merge driver] {line}")
    status = _DRIVER_STATUS[landing.outcome]
    stage = f" at stage {landing.stage}" if landing.stage else ""
    exit_note = f", exit {landing.exit_code}" if landing.exit_code is not None else ""
    reason = f"{_DRIVER_SAYS[landing.outcome]}{stage}{exit_note}: {landing.detail}"
    if status != "merged":
        RUN_ALERTS.collect({
            "what": f"merge of {repo}#{pr_number} through the external merge driver",
            "where": "tools/dependabot_review.py, squash_merge",
            "cause": reason,
            "consequence": f"PR is recorded {status}; it was not merged by this run",
            "repo": repo,
        })
    return Outcome(status, reason)


def comment_on_pr(pr_number: int, repo: str, body: str) -> bool:
    """Post a regular issue comment. Use for @dependabot bot commands.

    Issue comments do NOT count toward the user's Code Review profile
    stat. For comments where the user wants attribution credit (e.g.,
    test-failure deferral notes), use `review_comment_on_pr` instead.
    Bot-directed commands like `@dependabot recreate` / `@dependabot
    rebase` should stay as issue comments — that's the form dependabot
    documents and there's no need to risk parsing differences.

    Returns True on exit 0, False after logging ERROR + alerting (#4038).
    """
    result = run_gh_with_body(
        ["gh", "pr", "comment", str(pr_number), "--repo", repo],
        body,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:300]
        print(
            f"  ERROR: gh pr comment failed for {repo}#{pr_number} "
            f"(exit {result.returncode}): {detail}",
            file=sys.stderr,
        )
        alert_operator(
            what=f"post PR comment on {repo}#{pr_number}",
            where="tools/dependabot_review.py, comment_on_pr",
            cause=f"gh pr comment exited {result.returncode}: {detail}",
            consequence="bot command or comment was not posted",
            repo=repo,
        )
        return False
    return True


def review_comment_on_pr(pr_number: int, repo: str, body: str) -> bool:
    """Post a comment AS A FORMAL REVIEW (#1091).

    Creates a `PullRequestReview` event with state=COMMENTED. This
    counts toward the invoking user's Code Review profile stat (the
    GitHub activity overview wedge), unlike `gh pr comment` which
    creates an unattributed issue comment.

    Use for comments on the deferral path (test failure, install
    failure) where the user — having gone through the trouble of
    auditing the PR — should get review credit even though the PR
    isn't being merged.

    Returns True on success, and records the review in REVIEW_TALLY (#4746).
    """
    result = run_gh_with_body(
        [
            "gh", "pr", "review", str(pr_number),
            "--repo", repo, "--comment",
        ],
        body,
    )
    if result.returncode != 0:
        return False
    REVIEW_TALLY.record(REVIEW_COMMENTED)
    return True


def request_dependabot_recreate(pr_number: int, repo: str) -> bool:
    ok1 = comment_on_pr(
        pr_number, repo,
        "Test suite failed on this multi-package PR. Splitting via @dependabot "
        "recreate to isolate the failing package.",
    )
    ok2 = comment_on_pr(pr_number, repo, "@dependabot recreate")
    return (ok1 is not False) and (ok2 is not False)


def request_dependabot_rebase(pr_number: int, repo: str,
                              explanation: str | None = None) -> bool:
    """Issue #994: auto-recover from stale-branch deferrals.

    When a dependabot PR's base SHA is behind current main, test failures
    are often caused by missing fixes that have since landed on main rather
    than by the dependency upgrade itself. Posting `@dependabot rebase`
    triggers dependabot to force-push a rebased branch; the next
    /dependabot run can then re-test against the up-to-date code.

    Non-destructive: if the failure is real (upgrade incompatibility),
    the rebased PR will fail again on next run.

    #4736: `explanation` replaces the first comment when the deferral was not
    a test failure, so the comment never claims a suite failed that never ran.
    """
    ok1 = comment_on_pr(
        pr_number, repo,
        explanation or (
            "Test suite failed AND this PR's base is behind current `main`. "
            "Many failures from this pattern resolve after rebasing onto the "
            "latest baseline (vs. being real upgrade incompatibilities). "
            "Requesting `@dependabot rebase` so the next `/dependabot` run "
            "evaluates against current main."),
    )
    ok2 = comment_on_pr(pr_number, repo, "@dependabot rebase")
    return (ok1 is not False) and (ok2 is not False)


def is_pr_branch_stale(pr_number: int, repo: str) -> bool:
    """Issue #994: True if the PR's base SHA differs from main HEAD.

    Cheap proxy for "the branch is missing recent commits from main."
    Used in the deferral path to decide whether to auto-request a rebase
    before treating the test failure as an upgrade incompatibility.
    """
    base_result = run([
        "gh", "api", f"repos/{repo}/pulls/{pr_number}",
        "--jq", ".base.sha",
    ])
    main_result = run([
        "gh", "api", f"repos/{repo}/branches/main",
        "--jq", ".commit.sha",
    ])
    if base_result.returncode != 0 or main_result.returncode != 0:
        detail = (
            f"base rc={base_result.returncode} ({(base_result.stderr or '').strip()[:150]}), "
            f"main rc={main_result.returncode} ({(main_result.stderr or '').strip()[:150]})"
        )
        print(
            f"  ERROR: is_pr_branch_stale query failed for {repo}#{pr_number}: {detail}",
            file=sys.stderr,
        )
        alert_operator(
            what=f"check staleness of {repo}#{pr_number}",
            where="tools/dependabot_review.py, is_pr_branch_stale",
            cause=detail,
            consequence="returning False conservatively (no rebase triggered)",
            repo=repo,
        )
        return False
    pr_base = (base_result.stdout or "").strip().strip('"')
    main_head = (main_result.stdout or "").strip().strip('"')
    if not pr_base or not main_head:
        print(
            f"  ERROR: is_pr_branch_stale got empty SHA for {repo}#{pr_number} "
            f"(pr_base={pr_base!r}, main_head={main_head!r})",
            file=sys.stderr,
        )
        alert_operator(
            what=f"check staleness of {repo}#{pr_number}",
            where="tools/dependabot_review.py, is_pr_branch_stale",
            cause=f"empty SHA response (pr_base={pr_base!r}, main_head={main_head!r})",
            consequence="returning False conservatively (no rebase triggered)",
            repo=repo,
        )
        return False
    return pr_base != main_head


def already_deferred_at_head(pr: PRInfo, repo: str,
                             max_attempts: int = SKIP_AFTER_DEFERRALS) -> bool:
    """#1838: True iff this tool has deferred this PR at its CURRENT head
    SHA at least `max_attempts` times.

    #1947: the original form returned True on the FIRST matching deferral,
    which made a NONDETERMINISTIC failure permanently sticky -- running
    the test again is the one thing that could clear a flake, and the skip
    prevented exactly that. A PR that lost a coin flip once was never
    retried. Requiring `max_attempts` consecutive deferrals at the same
    SHA keeps nearly all of #1838's benefit (a permanently-red repo costs
    a bounded number of audits instead of one per day forever) while
    letting a flake clear itself.

    The scheduled harvest re-audited every standing deferral daily -- full
    worktree + install + test cycle, a duplicate COMMENTED review, and a
    budget slot (#1339). On 2026-07-28, 30 of 37 processed PRs were
    re-deferrals; under --limit 15 (#1836) the sorted repo order spends
    the entire daily budget on them before reaching fresh PRs.

    A deferral review whose commit_id equals the current head means
    nothing changed since the last audit -- re-running the gate is
    guaranteed to reproduce the same result. Dependabot rebases and
    pushes move the head SHA, so real changes still re-audit (#994
    semantics preserved). #1399 mergeable-timeout deferrals post no
    review, so they correctly keep retrying; errored PRs post no review
    either and also retry.

    per_page=100 covers the worst observed backlog (~60 daily deferral
    reviews on Talos#169); once this skip is active, deferral reviews
    stop accumulating, so the count is self-limiting.

    Conservative on ANY failure: return False (re-audit). A wasted audit
    is recoverable; a wrongly-skipped PR never merges.
    """
    if not pr.head_oid or max_attempts <= 0:
        return False
    result = run(
        ["gh", "api", f"repos/{repo}/pulls/{pr.number}/reviews?per_page=100",
         "--jq",
         ("[.[] | {user: .user.login, state: .state, "
          "commit_id: .commit_id, body: .body}]")],
        quiet_on_failure=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:300]
        print(
            f"  ERROR: already_deferred_at_head reviews query failed for "
            f"{repo}#{pr.number} (exit {result.returncode}): {detail}",
            file=sys.stderr,
        )
        alert_operator(
            what=f"query reviews for {repo}#{pr.number}",
            where="tools/dependabot_review.py, already_deferred_at_head",
            cause=f"gh api reviews exited {result.returncode}: {detail}",
            consequence="returning False conservatively (PR will be re-audited)",
            repo=repo,
        )
        return False
    try:
        reviews = json.loads(result.stdout or "[]")
    except json.JSONDecodeError as exc:
        print(
            f"  ERROR: already_deferred_at_head could not parse reviews JSON for "
            f"{repo}#{pr.number}: {exc}",
            file=sys.stderr,
        )
        alert_operator(
            what=f"parse reviews JSON for {repo}#{pr.number}",
            where="tools/dependabot_review.py, already_deferred_at_head",
            cause=f"JSONDecodeError: {exc}",
            consequence="returning False conservatively (PR will be re-audited)",
            repo=repo,
        )
        return False
    attempts = sum(
        1 for rv in reviews
        if rv.get("user") == GITHUB_USER
        and rv.get("state") == "COMMENTED"
        and (rv.get("body") or "").startswith(REVIEW_BODY_PREFIX)
        and rv.get("commit_id") == pr.head_oid
    )
    return attempts >= max_attempts


def has_automated_review(pr: PRInfo, repo: str) -> bool:
    """#2155: True iff this tool has EVER reviewed this PR, at any SHA.

    Distinct from already_deferred_at_head, which asks "did we defer this
    exact head N times". This asks "has this PR ever been looked at at all",
    which is what identifies the starved tail: a PR the alphabetical sweep
    has never reached carries zero reviews from this tool at any SHA.

    Counts APPROVED and COMMENTED alike -- both are audits that happened.

    Conservative on ANY failure: returns True, i.e. "assume already
    reviewed, do not prioritise". The inverse default would be dangerous in
    exactly the case that matters: a transient GitHub outage would make
    every PR in the fleet look never-audited at once and flood the pre-pass
    with the whole queue. A missed prioritisation costs one day of latency
    and the normal sweep still reaches the PR; the opposite error re-orders
    the entire harvest off bad data.
    """
    result = run(
        ["gh", "api", f"repos/{repo}/pulls/{pr.number}/reviews?per_page=100",
         "--jq", "[.[] | {user: .user.login, body: .body}]"],
        quiet_on_failure=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:300]
        print(
            f"  ERROR: has_automated_review reviews query failed for "
            f"{repo}#{pr.number} (exit {result.returncode}): {detail}",
            file=sys.stderr,
        )
        alert_operator(
            what=f"query review history for {repo}#{pr.number}",
            where="tools/dependabot_review.py, has_automated_review",
            cause=f"gh api reviews exited {result.returncode}: {detail}",
            consequence="returning True conservatively (not prioritized in zero-review pre-pass)",
            repo=repo,
        )
        return True
    try:
        reviews = json.loads(result.stdout or "[]")
    except json.JSONDecodeError as exc:
        print(
            f"  ERROR: has_automated_review could not parse reviews JSON for "
            f"{repo}#{pr.number}: {exc}",
            file=sys.stderr,
        )
        alert_operator(
            what=f"parse review history JSON for {repo}#{pr.number}",
            where="tools/dependabot_review.py, has_automated_review",
            cause=f"JSONDecodeError: {exc}",
            consequence="returning True conservatively (not prioritized in zero-review pre-pass)",
            repo=repo,
        )
        return True
    return any(
        rv.get("user") == GITHUB_USER
        and (rv.get("body") or "").startswith(REVIEW_BODY_PREFIX)
        for rv in reviews
    )


def build_zero_review_queue(
    repos: list[str],
    max_prs: int = ZERO_REVIEW_PREPASS_MAX,
) -> list[tuple[str, PRInfo]]:
    """#2155: up to `max_prs` never-audited PRs, oldest-first across repos.

    Ordering is by PR creation time, not by repo name and not by PR number.
    PR numbers are per-repo counters, so comparing them across repos is
    meaningless -- repo-a#3 may be far older than repo-z#900. Creation time
    is the only fleet-wide ordering that means what it says.

    A PR with no known creation time sorts last: an unknown age must not
    jump a queue whose whole purpose is to serve the oldest starved work.
    Ties break on (repo, number) so the selection is deterministic run to
    run, which matters because a nondeterministic pre-pass would make the
    harvest unreproducible.

    A repo whose PR listing fails is skipped rather than fatal -- the same
    posture process_repo takes. The normal sweep will report the failure.
    Returns [] when max_prs <= 0, which disables the pre-pass entirely.
    """
    if max_prs <= 0:
        return []
    candidates: list[tuple[str, PRInfo]] = []
    for repo in repos:
        try:
            prs = list_dependabot_prs(repo)
        except PRListError as exc:
            print(
                f"  ERROR: zero-review pre-pass could not list PRs for {repo}: {exc}",
                file=sys.stderr,
            )
            alert_operator(
                what=f"list PRs in zero-review pre-pass for {repo}",
                where="tools/dependabot_review.py, build_zero_review_queue",
                cause=str(exc),
                consequence="skipping repo in zero-review pre-pass; normal sweep will report error",
                repo=repo,
            )
            continue
        for pr in prs:
            if not has_automated_review(pr, repo):
                candidates.append((repo, pr))
    candidates.sort(key=lambda rp: (rp[1].created_at or "￿",
                                    rp[0], rp[1].number))
    return candidates[:max_prs]


# #1400: file patterns that mean "this PR could affect the Python test
# environment" -- standard manifests, lockfiles, and any Python source.
# Order matters only for readability; we check every changed file.
_PYTHON_RELEVANT_FILES = frozenset({
    "pyproject.toml",
    "poetry.lock",
    "setup.py",
    "setup.cfg",
    "Pipfile",
    "Pipfile.lock",
})


# #1839: npm lockfiles + manifest. A dependabot npm bump always touches
# package.json and/or one of these lockfiles; their parent directory is
# where the JS gate runs (fleet npm manifests are mostly subdirectories --
# /dashboard, /das, /web -- not repo roots).
_JS_LOCKFILES = frozenset({
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml",
})
_JS_MANIFEST_FILES = _JS_LOCKFILES | frozenset({"package.json"})


def _pr_changed_files(pr_number: int, repo: str) -> list[str] | None:
    """Changed-file paths for the PR, or None when gh cannot list them.

    Single source for both ecosystem predicates -- one `gh pr diff`
    call per PR feeds _touches_python and _js_manifest_dirs.
    """
    result = run(
        ["gh", "pr", "diff", str(pr_number), "--repo", repo, "--name-only"],
        quiet_on_failure=True,
    )
    if result.returncode != 0:
        return None
    return [f.strip() for f in (result.stdout or "").splitlines() if f.strip()]


def _touches_python(files: list[str]) -> bool:
    """#1400 predicate, pure part: any Python source, manifest, or
    lockfile anywhere in the changed-file list."""
    for f in files:
        # Any *.py file anywhere in the repo.
        if f.endswith(".py"):
            return True
        # Any known Python manifest/lockfile at any path depth.
        basename = f.rsplit("/", 1)[-1]
        if basename in _PYTHON_RELEVANT_FILES:
            return True
        # requirements.txt, requirements-dev.txt, requirements/*.txt, etc.
        if basename.startswith("requirements") and basename.endswith(".txt"):
            return True
    return False


def _js_manifest_dirs(files: list[str]) -> list[str]:
    """#1839: repo-relative directories ('.' for root) holding a touched
    npm manifest or lockfile. Sorted and deduped. Vendored trees under
    node_modules are ignored -- dependabot never edits them, and a stray
    checked-in vendor dir must not trigger an install there."""
    dirs: set[str] = set()
    for f in files:
        parts = f.split("/")
        if "node_modules" in parts[:-1]:
            continue
        if parts[-1] in _JS_MANIFEST_FILES:
            dirs.add("/".join(parts[:-1]) or ".")
    return sorted(dirs)


def pr_touches_python(pr_number: int, repo: str) -> bool:
    """#1400: True iff the PR's diff includes any Python-relevant file.

    A PR that does not touch any Python file or manifest cannot break
    the Python venv by construction -- running the Python gate on it is
    wasted work AND creates false negatives when the worktree's lockfile
    has any pre-existing issue unrelated to the PR (the bug that bit
    honeypot's docker PRs #52, #53, #55 on 2026-05-29/30).

    Conservative on failure: if `gh pr diff` cannot list the changed
    files, return True so the Python gate still runs (no false-pass).
    """
    files = _pr_changed_files(pr_number, repo)
    if files is None:
        print(f"  WARNING: could not list PR #{pr_number} changed files "
              f"(gh pr diff --name-only failed); running Python gate as "
              f"the safe default (#1400).",
              file=sys.stderr)
        return True
    return _touches_python(files)


# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------

def cleanup_worktree(target_repo: Path, worktree: Path, branch: str) -> bool:
    """Remove the audit worktree and its branch. Returns True iff both
    operations exited with status 0.

    `git branch -d` (lowercase, safe) is sufficient here because the audit
    branch is created from `main` by create_audit_worktree and never moves --
    checkout_pr_into_worktree uses `gh pr checkout --detach` (#1107), so the
    worktree's HEAD detaches without committing on the audit branch. After
    the dep PR is squash-merged, main fast-forwards past the original tip,
    leaving the audit branch fully reachable from main -> safe-delete works.
    `branch -D` is permanently banned per memory feedback_destructive_flag_scrutiny.

    #1133: previously this function discarded subprocess exit codes, so
    a dirty worktree (e.g., cascade detector having appended to a tracked
    file -- pre-#1134) caused `git worktree remove` to fail silently and
    leak the worktree. Now exit codes are inspected; failures are printed
    LOUDLY to stderr with the captured stderr text so the operator can
    diagnose. The bool return lets the caller decide whether to escalate;
    process_pr's try/finally surfaces failures as a WARNING but does not
    flip the PR processing result.
    """
    success = True
    if evict_poetry_venv(worktree) is False:
        success = False

    # #1377: do NOT `git restore .` here. The two historical sources of
    # worktree dirt are both fixed at the source now: the inventory-node
    # cwd-write (#1155, raises instead of scribbling on cwd) and pytest
    # bytecode caching (#1371, PYTHONDONTWRITEBYTECODE=1 in run_tests).
    # `git restore <path>` is a banned working-tree-destroying pattern
    # (Projects/CLAUDE.md) -- it silently discards any uncommitted change.
    # If a worktree is unexpectedly dirty after those fixes, that is a NEW
    # writer we want to SEE, not silently wipe. Surface it loudly and let
    # the non-`--force` `git worktree remove` below refuse (its failure is
    # already reported LOUDLY). The audit run makes no commits -- gh pr
    # checkout uses --detach (#1107) -- so a dirty tree is always a bug to
    # diagnose, never expected state.
    if worktree.exists():
        dirty = run(["git", "-C", str(worktree), "status", "--porcelain"],
                    quiet_on_failure=True)
        if dirty.returncode != 0:
            success = False
            detail = (dirty.stderr or dirty.stdout or "").strip()[:300]
            print(
                f"  ERROR: `git status --porcelain` failed in {worktree} "
                f"(exit {dirty.returncode}): {detail}",
                file=sys.stderr,
            )
            alert_operator(
                what=f"inspect dirt in audit worktree {worktree}",
                where="tools/dependabot_review.py, cleanup_worktree",
                cause=f"git status --porcelain exited {dirty.returncode}: {detail}",
                consequence="refusing to treat failed git status as a clean worktree",
                repo=target_repo.name,
            )
        else:
            dirt = (dirty.stdout or "").strip()
            if dirt:
                print(
                    f"  CLEANUP WARNING: audit worktree {worktree} is dirty before "
                    f"removal. This is unexpected (the audit run commits nothing and "
                    f"the known dirt sources are fixed: #1155 inventory, #1371 .pyc). "
                    f"Investigate the writer -- do NOT add a `git restore`. "
                    f"`git worktree remove` (no --force) will refuse below if this "
                    f"dirt blocks it.\n"
                    f"  git status --porcelain:\n"
                    + "\n".join(f"    {line}" for line in dirt.splitlines()),
                    file=sys.stderr,
                )

    wt_remove = run(["git", "-C", str(target_repo), "worktree", "remove", str(worktree)])
    if wt_remove.returncode != 0:
        success = False
        print(
            f"  CLEANUP FAILURE: `git worktree remove {worktree}` returned "
            f"{wt_remove.returncode}\n"
            f"  stderr: {wt_remove.stderr.strip()[:300] if wt_remove.stderr else '(none)'}\n"
            f"  This worktree is now an ORPHAN. Investigate before next run "
            f"-- a stuck worktree blocks `git worktree add` for the same PR.",
            file=sys.stderr,
        )

    br_delete = run(["git", "-C", str(target_repo), "branch", "-d", branch])
    if br_delete.returncode != 0:
        success = False
        # branch -d failing post-worktree-remove-failure is expected (the
        # branch is still associated with the leaked worktree). Print
        # diagnostically rather than crying wolf separately when the root
        # cause is already surfaced above.
        if wt_remove.returncode == 0:
            print(
                f"  CLEANUP FAILURE: `git branch -d {branch}` returned "
                f"{br_delete.returncode}\n"
                f"  stderr: {br_delete.stderr.strip()[:300] if br_delete.stderr else '(none)'}",
                file=sys.stderr,
            )

    return success


class DuplicateTargetRepoError(RuntimeError):
    """#4779 R2: repository exists under more than one Projects root."""

    #: What process_repo records after ``<repo>#`` (#5110).
    tag = "duplicate-clone"


class LiveCopyRefusedError(DuplicateTargetRepoError):
    """#5110: the live_copies entry for a repository under two roots cannot be used."""

    tag = "live-copy-refused"


class TargetRootsConfigError(RuntimeError):
    """#4779 R1/R2: Projects roots setting is broken or names a missing root."""


class GitAccessRefusedError(RuntimeError):
    """#4779 R3: git refused to operate on the resolved checkout (e.g., safe.directory)."""


class OrphanCanaryError(RuntimeError):
    """#4038: orphan worktree canary could not run git branch/worktree list."""


# #4038: distinct sentinel for an unestablishable baseline (not 0 / green base).
BASELINE_UNAVAILABLE = -1


_GIT_ACCESS_REFUSAL_MARKERS = (
    "dubious ownership",
    "safe.directory",
    "permission denied",
    "unable to access",
)


def is_git_access_refusal(stderr: str) -> bool:
    """True when git's stderr reports an ownership or access refusal (#4779 R3)."""
    low = (stderr or "").lower()
    return any(marker in low for marker in _GIT_ACCESS_REFUSAL_MARKERS)


def diagnose_git_refusal(stderr: str, target_repo: Path) -> str:
    """Actionable error message naming the cause and fix for a git refusal (#4779 R3)."""
    detail = (stderr or "").strip()[:300]
    low = detail.lower()
    safe_path = str(target_repo).replace("\\", "/")
    if "dubious ownership" in low or "safe.directory" in low:
        return (
            f"git refused to open checkout {target_repo} due to dubious ownership "
            f"(safe.directory refusal): {detail}. "
            f"Change required: add the checkout to git's safe.directory list with "
            f"`git config --global --add safe.directory '{safe_path}'` "
            f"(for Windows git on a WSL share, add `%(prefix)/{safe_path}` if needed) "
            f"and re-run; never falling back to another copy."
        )
    return (
        f"git refused to operate on checkout {target_repo}: {detail}. "
        f"Change required: verify git access and permissions for {target_repo} "
        f"and re-run; never falling back to another copy."
    )


def check_for_orphan_worktrees(target_repo: Path) -> list[str]:
    """#1133/#1357/#1360: enumerate pre-existing dependabot worktrees in
    `target_repo`'s git that match BOTH the script's path pattern
    (`{target_name}-dependabot-N`) AND a paired `dependabot-audit-N`
    branch. Returns list of orphan worktree paths. Empty list = clean.

    The branch is the strong-provenance signal. `create_audit_worktree`
    creates worktrees via `git worktree add ... -b dependabot-audit-N`,
    so the branch always exists when this script leaves a worktree behind.
    `cleanup_worktree` deletes the branch via `git branch -d`. A real
    leaked worktree from a crashed run therefore has BOTH the matching
    path AND the matching branch; if the branch is missing, the worktree
    is not this script's orphan.

    #1360: the canary is now per-repo — each fleet repo's git is scanned
    separately rather than one global scan against AssemblyZero's git
    that aborted the whole fleet on per-repo state.

    Before #1357 the canary matched on path name alone (`if prefix in
    Path(path).name`), which false-positived on any worktree whose name
    happened to contain `{target_name}-dependabot-` regardless of origin.
    """
    # Provenance step: enumerate the script's own audit branches. If
    # none exist, there cannot be any real script orphans.
    branch_result = run([
        "git", "-C", str(target_repo), "branch", "--list",
        "--format=%(refname:short)", "dependabot-audit-*",
    ])
    if branch_result.returncode != 0:
        err_text = (branch_result.stderr or branch_result.stdout or "").strip()
        if is_git_access_refusal(err_text):
            raise GitAccessRefusedError(diagnose_git_refusal(err_text, target_repo))
        msg = (
            f"orphan canary `git branch --list` failed for {target_repo} "
            f"(exit {branch_result.returncode}): {err_text[:300]}"
        )
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"scan orphan audit branches in {target_repo}",
            where="tools/dependabot_review.py, check_for_orphan_worktrees",
            cause=msg,
            consequence="refusing to report orphan canary clean; repo marked errored",
            repo=target_repo.name,
        )
        raise OrphanCanaryError(msg)
    audit_ns: set[str] = set()
    for raw in branch_result.stdout.splitlines():
        name = raw.strip()
        if not name.startswith("dependabot-audit-"):
            continue
        n_str = name[len("dependabot-audit-"):]
        if n_str.isdigit():
            audit_ns.add(n_str)
    if not audit_ns:
        return []

    # Now pair worktrees against the audit-branch set.
    result = run(["git", "-C", str(target_repo), "worktree", "list", "--porcelain"])
    if result.returncode != 0:
        err_text = (result.stderr or result.stdout or "").strip()
        if is_git_access_refusal(err_text):
            raise GitAccessRefusedError(diagnose_git_refusal(err_text, target_repo))
        msg = (
            f"orphan canary `git worktree list` failed for {target_repo} "
            f"(exit {result.returncode}): {err_text[:300]}"
        )
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"scan orphan worktrees in {target_repo}",
            where="tools/dependabot_review.py, check_for_orphan_worktrees",
            cause=msg,
            consequence="refusing to report orphan canary clean; repo marked errored",
            repo=target_repo.name,
        )
        raise OrphanCanaryError(msg)
    orphans: list[str] = []
    prefix = f"{target_repo.name}-dependabot-"
    for line in result.stdout.splitlines():
        if not line.startswith("worktree "):
            continue
        path = line[len("worktree "):].strip()
        name = Path(path).name
        if not name.startswith(prefix):
            continue
        n_str = name[len(prefix):]
        if n_str in audit_ns:
            orphans.append(path)
    return orphans


# ---------------------------------------------------------------------------
# Per-PR processing
# ---------------------------------------------------------------------------

def run_baseline_gate(pr: PRInfo, worktree: Path, touches_py: bool,
                      js_dirs: list[str]) -> tuple[int, str]:
    """#1992: re-run the gate with the PR's changes REMOVED.

    The audit worktree was created as `dependabot-audit-<N>` pointing at
    the base, then `gh pr checkout --detach` moved HEAD onto the PR. So
    checking that branch back out restores the base content in the very
    same worktree -- same machine, same env, same suite, only the bump
    removed. That is what makes the comparison meaningful.

    #2130: `--detach` is load-bearing here and must match the PR-head side.
    `gh pr checkout --detach` leaves HEAD detached, so a plain
    `git checkout <branch>` restores the base content AND re-attaches HEAD,
    changing two variables at once. Six orchestrator integration tests read
    the current branch and fail when there isn't one, so the PR head failed
    them and the base passed them -- on every PR, in every ecosystem,
    regardless of content. Five unrelated bumps (pathspec, packaging,
    langgraph-checkpoint-sqlite, mypy, pytest-cov) each drew an identical
    six-test verdict of "this bump introduced the failure"; an npm-only PR
    drew it too. Measured on one commit in one worktree: attached, 9 passed;
    detached, 6 failed.

    Staying detached keeps content the only thing that differs. It does not
    fix those tests' dependence on being on a branch -- that is a real defect
    in them, tracked separately -- but it stops the gate from misattributing
    it to whatever it happens to be auditing.

    Returns (exit_code, combined_output). Returns (BASELINE_UNAVAILABLE, "")
    when the base could not be established, which the caller reads as
    "baseline could not be established" (not exonerable and never misreported
    as "base is green", #4038).
    """
    branch = f"dependabot-audit-{pr.number}"
    print(f"  BASELINE: re-running the gate on the base ({branch}) to see "
          f"whether these failures predate the bump (#1992)")
    # #1997/#4038: a missing worktree makes subprocess raise OSError on cwd
    # BEFORE git runs. Return BASELINE_UNAVAILABLE (-1, "") and alert so the
    # sweep survives, never exonerates, and never falsely claims "base is green".
    try:
        checkout = run(["git", "checkout", "--detach", branch],
                       cwd=str(worktree))
    except OSError as err:
        msg = f"BASELINE: worktree unusable ({err}) -- not exonerable"
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"run baseline gate for PR #{pr.number}",
            where="tools/dependabot_review.py, run_baseline_gate",
            cause=msg,
            consequence="baseline unavailable; PR is not exonerable",
        )
        return BASELINE_UNAVAILABLE, ""
    if checkout.returncode != 0:
        msg = (
            f"BASELINE: could not restore the base commit {branch} "
            f"(exit {checkout.returncode}) -- not exonerable"
        )
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"restore baseline commit for PR #{pr.number}",
            where="tools/dependabot_review.py, run_baseline_gate",
            cause=msg,
            consequence="baseline unavailable; PR is not exonerable",
        )
        return BASELINE_UNAVAILABLE, ""

    output = ""
    code = 0
    if touches_py:
        # #4736: the base commit is the primary checkout's local `main`,
        # which can lag origin. A base that predates the fake-root guard is
        # not run either; an unrun baseline is simply not exonerable.
        missing, guard_error = fake_root_guard_gap(worktree, fetch=False)
        if guard_error or missing:
            why = guard_error or (f"the base lacks {', '.join(missing)}, "
                                  f"which origin/{BASE_BRANCH} has")
            print(f"  BASELINE: not run, {why} (#4736) -- not exonerable",
                  file=sys.stderr)
            return BASELINE_UNAVAILABLE, ""
        if evict_poetry_venv(worktree) is False:
            return BASELINE_UNAVAILABLE, ""
        if not install_deps(worktree):
            msg = "BASELINE: poetry install failed on the base -- not exonerable"
            print(f"  ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what=f"install baseline deps for PR #{pr.number}",
                where="tools/dependabot_review.py, run_baseline_gate",
                cause=msg,
                consequence="baseline unavailable; PR is not exonerable",
            )
            return BASELINE_UNAVAILABLE, ""
        code, output = run_tests_detailed(worktree)
        if code == TIMEOUT_EXIT:
            print(f"  BASELINE: pytest timed out on the base after "
                  f"{PYTEST_TIMEOUT_S}s -- not exonerable (#4737)",
                  file=sys.stderr)
            return BASELINE_UNAVAILABLE, ""
    # #3300: preserve PYTEST_EXIT_NO_TESTS_COLLECTED (5) so callers can tell
    # "base genuinely has no pytest suite" apart from "base ran N>0 tests and
    # passed (exit 0)".
    if code in (0, PYTEST_EXIT_NO_TESTS_COLLECTED) and js_dirs:
        sink: list[str] = []
        ok, _ = run_js_gate(worktree, js_dirs, sink)
        output += "\n" + "\n".join(sink)
        if not ok:
            code = 1
    return code, output


def _process_pr_inside_worktree(
    pr: PRInfo, repo: str, worktree: Path,
) -> Outcome:
    """Inner pipeline that assumes the audit worktree has been created.

    Returns an Outcome: 'merged', 'deferred', or 'errored', with its reason.
    Does NOT clean up -- cleanup is the caller's responsibility
    (process_pr's try/finally).
    """
    if not checkout_pr_into_worktree(worktree, pr.number, repo):
        msg = f"gh pr checkout failed for {repo}#{pr.number}"
        print(f"  ERROR: {msg}")
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"check out PR {repo}#{pr.number} into audit worktree",
            where="tools/dependabot_review.py, _process_pr_inside_worktree",
            cause=msg,
            consequence="PR marked errored without running test gates",
            repo=repo,
        )
        return Outcome("errored", "gh pr checkout failed")

    files = _pr_changed_files(pr.number, repo)
    if files is None:
        msg = (
            f"could not list PR #{pr.number} changed files "
            f"(gh pr diff --name-only failed); refusing to guess ecosystems"
        )
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"list changed files for {repo}#{pr.number}",
            where="tools/dependabot_review.py, _process_pr_inside_worktree",
            cause=msg,
            consequence="PR marked errored so neither Python nor npm gate can be silently skipped",
            repo=repo,
        )
        return Outcome("errored", "gh pr diff --name-only failed; changed files unknown")
    touches_py = _touches_python(files)
    js_dirs = _js_manifest_dirs(files)

    gate_descs: list[str] = []
    exit_code = 0
    defer_reason = ""
    gate_output = ""
    # #4736/#4737: a deferral whose suite never ran, or was killed, has no
    # failures to compare, so the baseline is not run for it either.
    skip_baseline = False
    rebase_explanation: str | None = None

    # #4736: before the Python gate installs or runs anything, make sure the
    # head carries the fake-root guard whenever the base branch does. On
    # Windows an unguarded suite creates real folders at the top of the C:
    # drive for every fake root its tests use.
    guard_missing: list[str] = []
    if touches_py:
        guard_missing, guard_error = fake_root_guard_gap(worktree)
        if guard_error:
            print(f"  ERROR: could not compare the fake-root guard with "
                  f"origin/{BASE_BRANCH}: {guard_error}. Not running the "
                  f"suite (#4736).")
            return Outcome(
                "errored",
                f"fake-root guard check failed ({guard_error}); suite not run")
        if guard_missing:
            names = ", ".join(guard_missing)
            print(f"  SKIP GATE: this head lacks {names}, which "
                  f"origin/{BASE_BRANCH} has. Its suite would run without the "
                  f"fake-root guard (#4706), so install, pytest and the "
                  f"baseline are not run (#4736).")
            exit_code = 1
            skip_baseline = True
            defer_reason = (f"this head predates the fake-root guard ({names} "
                            f"is on {BASE_BRANCH} but not in this head), so "
                            f"the suite was not run (#4736); it is tested "
                            f"once the branch carries the guard")
            rebase_explanation = (
                f"This PR's head predates `{names}`, which `{BASE_BRANCH}` "
                f"carries, so its suite was not run. Requesting "
                f"`@dependabot rebase` so the next `/dependabot` run tests it "
                f"with the guard in place.")

    # #1400: only run the Python gate (poetry install + pytest) when the
    # PR actually touches a Python file or manifest. A Dockerfile-only
    # bump, an npm bump, or a github-actions workflow pin cannot break
    # the Python venv by construction; running the Python gate on those
    # PRs is wasted work and creates false-negative deferrals when the
    # PR's branch has any pre-existing lockfile issue (e.g. honeypot's
    # docker PRs #52/#53/#55 carried the pre-cleanup jiter manifest).
    if touches_py and not guard_missing:
        if evict_poetry_venv(worktree) is False:
            return Outcome("errored", "poetry venv eviction failed")

        if not install_deps(worktree):
            msg = f"poetry install failed for {repo}#{pr.number}"
            print(f"  ERROR: {msg}")
            print(f"  ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what=f"install dependencies for {repo}#{pr.number}",
                where="tools/dependabot_review.py, _process_pr_inside_worktree",
                cause=msg,
                consequence="PR deferred without running pytest",
                repo=repo,
            )
            # Issue #1091: post as a formal review-comment so the failure
            # path also accrues to the user's Code Review profile stat.
            posted = review_comment_on_pr(
                pr.number, repo,
                f"{REVIEW_BODY_PREFIX} -- "
                "`poetry install` failed. See the PR's Actions output for the "
                "captured stderr; re-run locally via `gh pr checkout` if needed.",
            )
            if posted is False:
                err_msg = f"failed to post install-failure review comment on {repo}#{pr.number}"
                print(f"  ERROR: {err_msg}", file=sys.stderr)
                alert_operator(
                    what=f"post install-failure review on {repo}#{pr.number}",
                    where="tools/dependabot_review.py, _process_pr_inside_worktree",
                    cause=err_msg,
                    consequence="PR marked errored because install-failure review did not post",
                    repo=repo,
                )
                return Outcome("errored", "poetry install failed and review comment could not be posted")
            return Outcome("deferred", "poetry install failed")

        exit_code, gate_output = run_tests_detailed(worktree)

        if exit_code == TIMEOUT_EXIT:
            # #4737: run() killed the suite's whole tree and printed
            # TIMEOUT. A killed run has no failure list to compare with a
            # baseline, and a second 30-minute run would only time out too.
            print(f"  pytest: TIMEOUT after {PYTEST_TIMEOUT_S}s -- deferring "
                  f"(#4737)")
            defer_reason = (f"pytest TIMEOUT after {PYTEST_TIMEOUT_S}s; the "
                            f"suite's process tree was killed (#4737)")
            skip_baseline = True
        elif exit_code == PYTEST_EXIT_NO_TESTS_COLLECTED:
            # #3300: exit 5 ("no tests collected") is only safe to treat as a
            # pass (#1397 decorative-deps repo) when the base branch ALSO
            # collects no tests. If the base collects tests and this bump
            # drops collection to 0, defer instead of approving an untested PR.
            base_py_code, _ = run_baseline_gate(pr, worktree, True, [])
            if base_py_code == PYTEST_EXIT_NO_TESTS_COLLECTED:
                print("  pytest: no tests collected on PR and base (exit 5) -- "
                      "treating as PASS (decorative-deps repo with no test suite)")
                gate_descs.append("pytest: no tests collected on PR and base "
                                  "(exit 5, treated as pass per #1397/#3300)")
                exit_code = 0
            else:
                why = (
                    "baseline could not be established"
                    if base_py_code == BASELINE_UNAVAILABLE
                    else f"base collected tests (exit {base_py_code}) while PR collected 0 tests"
                )
                print(f"  pytest: no tests collected (exit 5) -- NOT exonerated "
                      f"({why}) -- deferring (#3300)")
                defer_reason = (
                    f"pytest collected 0 tests (exit 5) -- dropped from base "
                    f"suite [{why}] (#3300)"
                )
                skip_baseline = True
        elif exit_code == 0:
            gate_descs.append("pytest passed (exit 0)")
        else:
            defer_reason = f"test suite FAILED (exit {exit_code})"

    # #1839: npm gate for every touched manifest directory, after the
    # Python gate -- a grouped PR touching both ecosystems must pass both.
    if exit_code == 0 and js_dirs:
        js_sink: list[str] = []
        js_ok, js_desc = run_js_gate(worktree, js_dirs, js_sink)
        gate_descs.append(js_desc)
        if not js_ok:
            if js_desc.startswith("ERROR: node_modules cleanup failed"):
                return Outcome("errored", js_desc)
            exit_code = 1
            defer_reason = js_desc
            gate_output = "\n".join(js_sink)

    # #1992: baseline-aware gating. A red gate might mean the bump broke
    # something -- or it might mean this repo's default branch was ALREADY
    # broken, in which case the bump is being blamed for a failure that
    # predates it. Re-run the same gate against the base and compare.
    # Only ever runs on the failure path, so a passing PR costs nothing.
    if exit_code != 0 and not skip_baseline:
        pr_failures = extract_failures(gate_output)
        base_code, base_output = run_baseline_gate(
            pr, worktree, touches_py, js_dirs)
        base_failures = extract_failures(base_output)
        if base_code != 0 and is_exonerated_by_baseline(
                pr_failures, base_failures):
            shared = ", ".join(sorted(pr_failures)[:3])
            print(f"  EXONERATED: every failure here already fails on the "
                  f"base without this bump ({len(pr_failures)} failing, "
                  f"base has {len(base_failures)}) -- #1992")
            gate_descs.append(
                f"gate RED but exonerated against a RED baseline (#1992): "
                f"the {len(pr_failures)} failing test(s) already fail on the "
                f"base commit without this bump [{shared}]. This repository's "
                f"suite is broken independently of this dependency")
            exit_code = 0
            defer_reason = ""
        else:
            why = ("base is green -- this bump introduced the failure"
                   if base_code == 0 else
                   "failures differ from the base run" if base_failures
                   else "baseline could not be established")
            print(f"  NOT exonerated ({why}) -- deferring")
            defer_reason = f"{defer_reason} [baseline check: {why}]"

    if not touches_py and not js_dirs:
        # #1400: PR touches neither ecosystem -- docker / workflow / docs
        # content cannot break a venv or an npm tree. Skip the gates and
        # pass through; the review body says so truthfully (#1839).
        print(f"  PR #{pr.number} touches no Python- or npm-relevant files "
              f"-- skipping install/test gates (#1400). "
              f"Treating as PASS for the dep-bump gate.")
        gate_descs.append("no Python- or npm-relevant files changed; "
                          "install/test gates skipped (#1400)")

    if exit_code != 0:
        package_count = count_packages(pr.body)
        # Issue #1091: post as a formal review-comment (creates a
        # PullRequestReview event attributed to the invoking user)
        # rather than an issue comment. Even on the deferral path the
        # user has audited the PR; the credit should reflect that.
        posted = review_comment_on_pr(
            pr.number, repo,
            f"{REVIEW_BODY_PREFIX} -- {defer_reason}. "
            f"Not approving, not merging. "
            f"Re-run locally via `gh pr checkout` if needed; the PR's Actions "
            f"output is the forensic record.",
        )
        if posted is False:
            err_msg = f"failed to post deferral review comment on {repo}#{pr.number}"
            print(f"  ERROR: {err_msg}", file=sys.stderr)
            alert_operator(
                what=f"post deferral review on {repo}#{pr.number}",
                where="tools/dependabot_review.py, _process_pr_inside_worktree",
                cause=err_msg,
                consequence="PR marked errored because deferral review comment failed",
                repo=repo,
            )
            return Outcome("errored", f"{defer_reason} (deferral review comment failed)")
        # Issue #994: prefer staleness diagnosis over recreate.
        # If the branch is behind main, the failure may be an artifact of a
        # missing fix on main; rebase first before considering the upgrade
        # incompatible.
        if is_pr_branch_stale(pr.number, repo):
            print("  PR branch is stale (base behind main) -- "
                  "requesting @dependabot rebase")
            if rebase_explanation:
                rebase_ok = request_dependabot_rebase(
                    pr.number, repo, explanation=rebase_explanation,
                )
            else:
                rebase_ok = request_dependabot_rebase(pr.number, repo)
            if rebase_ok is False:
                return Outcome("errored", f"{defer_reason} (@dependabot rebase comment failed)")
        elif package_count > 1 and not guard_missing:
            print(f"  Multi-package PR ({package_count} packages) -- "
                  f"requesting dependabot recreate")
            recreate_ok = request_dependabot_recreate(pr.number, repo)
            if recreate_ok is False:
                return Outcome("errored", f"{defer_reason} (@dependabot recreate comment failed)")
        return Outcome("deferred", defer_reason)

    # ---- Green path ----
    if not inject_no_issue(pr, repo):
        msg = f"inject No-Issue failed for {repo}#{pr.number}"
        print(f"  ERROR: {msg}")
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"inject No-Issue tag on {repo}#{pr.number}",
            where="tools/dependabot_review.py, _process_pr_inside_worktree",
            cause=msg,
            consequence="PR marked errored without approval or merge",
            repo=repo,
        )
        return Outcome("errored", "inject No-Issue failed")

    # Small wait for pr-sentinel to re-evaluate the edited body
    time.sleep(5)

    if not approve_pr(pr.number, repo, "; ".join(gate_descs)):
        msg = f"approve failed for {repo}#{pr.number}"
        print(f"  ERROR: {msg}")
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"approve PR {repo}#{pr.number}",
            where="tools/dependabot_review.py, _process_pr_inside_worktree",
            cause=msg,
            consequence="PR marked errored without merge",
            repo=repo,
        )
        return Outcome("errored", "approve failed")

    if not wait_for_mergeable(pr.number, repo):
        # Distinguish failure modes. Re-query mergeable_state to decide
        # remediation. The approval from approve_pr has already been
        # posted -- on the dirty branch (merge conflict), dependabot
        # rebase resolves the conflict without us touching the
        # approval (GitHub auto-dismisses stale reviews on force-push
        # if dismiss_stale_reviews is on; otherwise it persists and
        # the next tool run skips re-approval). Without this branch,
        # the tool would mark green-but-dirty PRs as "errored" forever
        # even though dependabot can fix them with one comment.
        final_state_result = run([
            "gh", "api", f"repos/{repo}/pulls/{pr.number}",
            "--jq", ".mergeable_state",
        ])
        final_state = (final_state_result.stdout or "").strip().strip('"')
        if final_state_result.returncode != 0 or not final_state:
            detail = (final_state_result.stderr or final_state_result.stdout or "").strip()[:300]
            msg = (
                f"failed to query final mergeable_state for {repo}#{pr.number} "
                f"(exit {final_state_result.returncode}): {detail}"
            )
            print(f"  ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what=f"query final mergeable_state for {repo}#{pr.number}",
                where="tools/dependabot_review.py, _process_pr_inside_worktree",
                cause=msg,
                consequence="PR marked errored instead of guessing in-flight state",
                repo=repo,
            )
            return Outcome("errored", "failed to query mergeable_state after wait timeout")
        if final_state in ("dirty", "behind"):
            # #1975: 'behind' joins 'dirty' here. Both need the branch
            # rebased before they can merge, and neither improves with
            # more waiting -- so request the rebase immediately instead
            # of spending the full poll budget discovering it.
            reason = ("merge conflict" if final_state == "dirty"
                      else "head is behind base")
            print(f"  ERROR: mergeable_state '{final_state}' -- {reason}, "
                  f"requesting @dependabot rebase. Approval persists; next run "
                  f"re-evaluates post-rebase.")
            request_dependabot_rebase(pr.number, repo)
            return Outcome("errored", f"approved, but mergeable_state "
                                      f"'{final_state}' ({reason}); "
                                      f"@dependabot rebase requested")
        # #1399: blocked/behind/unknown after timeout = state is genuinely
        # in-flight (cerberus arrival tail, required check still running,
        # base branch lag, etc.), NOT a permanent failure. Classify as
        # "deferred" so the summary shows "try again next run" instead of
        # "investigate this error". The approval persists; the next run
        # finds the PR mergeable and merges it. This is the actual fix
        # for the #84 (2026-05-29) and #47 (2026-05-30) cases where the
        # tool reported errored but a re-run merged the PR within seconds.
        print(f"  DEFER: mergeable_state '{final_state}' after wait timeout -- "
              f"likely cerberus-arrival tail or pending check. Approval "
              f"persists; next run will re-evaluate. (See #1399.)")
        return Outcome("deferred", f"approved, but mergeable_state "
                                   f"'{final_state}' after the wait (#1399)")

    # #4949: the merge goes through the external merge driver; an outcome
    # other than merged is its stated outcome, held for the run's one summary
    # email by squash_merge, with no per-PR alert.
    merge = squash_merge(pr.number, repo)
    if merge == "errored":
        print(f"  ERROR: {repo}#{pr.number} {merge.reason}")
        print(f"  ERROR: {repo}#{pr.number} {merge.reason}", file=sys.stderr)
        return merge
    if merge != "merged":
        print(f"  DEFER: {repo}#{pr.number} {merge.reason}")
        return merge

    return Outcome("merged", "; ".join(gate_descs))


def process_pr(pr: PRInfo, repo: str, target_repo: Path) -> Outcome:
    """Process a single PR. Returns an Outcome: 'merged', 'deferred', or
    'errored', with its reason.

    #1360: `target_repo` is the local clone of the PR's repo. Pre-#1360
    this was `main_repo` (always AssemblyZero), which forced foreign
    PR content into AZ's git.

    #1133: cleanup is wrapped in try/finally so it runs on every exit
    path -- normal return, sub-helper return, OR exception (Ctrl-C,
    subprocess timeout, network blip). The pre-#1133 design only
    covered explicit return statements, so any exception leaked the
    worktree.
    """
    print(f"\n=== PR #{pr.number}: {pr.title} ===")

    if not verify_author(pr):
        return Outcome("errored", f"author {pr.author_login!r} is not "
                                  f"dependabot; refused")

    worktree, branch = create_audit_worktree(target_repo, pr.number)
    if worktree is None:
        # #1370: worktree-add failed (e.g. an orphan already occupies the
        # path). create_audit_worktree already printed the diagnostic.
        # Record this PR as errored and let the sweep continue -- do NOT
        # enter the cleanup try/finally below with a None worktree.
        return Outcome("errored", "could not create the audit worktree")

    cleanup_ok: bool | None = True
    try:
        outcome = _process_pr_inside_worktree(pr, repo, worktree)
    finally:
        cleanup_ok = cleanup_worktree(target_repo, worktree, branch)
        if cleanup_ok is False:
            # cleanup_worktree already printed the diagnostic. Add a
            # loud ERROR + WARNING line and alert the operator (#4038).
            msg = (
                f"WARNING: leftover state for PR #{pr.number} at {worktree}. "
                f"Manual cleanup required before next run."
            )
            print(f"  ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what=f"clean up audit worktree for {repo}#{pr.number}",
                where="tools/dependabot_review.py, process_pr",
                cause=msg,
                consequence="worktree/branch cleanup failed; PR marked errored",
                repo=repo,
            )
    if cleanup_ok is False:
        return Outcome(
            "errored",
            f"worktree cleanup failed for {worktree} (prior outcome: {outcome})",
        )
    return outcome


# ---------------------------------------------------------------------------
# Fleet enumeration (Issue #1091)
# ---------------------------------------------------------------------------

def _search_roots(default_parent: Path, roots: list[Path] | None = None) -> list[Path]:
    """Resolve the Projects roots list to search for a fleet repo (#4779 R1)."""
    if roots is not None:
        return [Path(r) for r in roots]
    try:
        setting = projects_root.projects_roots_file()
        if setting is not None:
            return projects_root.projects_roots()
    except RuntimeError as exc:
        raise TargetRootsConfigError(str(exc)) from exc
    return [default_parent.parent]


def _live_copy(repo_name: str, copies: list[Path], roots: list[Path] | None) -> Path:
    """#5110: the copy the Projects roots setting's live_copies names for a repository under two roots.

    Only a configured roots setting names live copies; with ``roots`` passed
    explicitly none is named. No entry raises DuplicateTargetRepoError, as
    #4779 R2 refuses; an entry that cannot be used raises LiveCopyRefusedError
    naming why; a setting that cannot be read raises TargetRootsConfigError.
    """
    try:
        setting = None if roots is not None else projects_root.projects_roots_file()
        return projects_root.live_copy(repo_name, copies, setting)
    except projects_root.DuplicateCopies as exc:
        raise DuplicateTargetRepoError(
            f"the repository {repo_name} exists under more than one Projects root: "
            + ", ".join(str(c) for c in copies)
            + "; remove one copy, or name the live one under live_copies in the "
            "Projects roots setting, before the nightly tests or merges it (#4779, #5110)"
        ) from exc
    except projects_root.LiveCopyRefused as exc:
        raise LiveCopyRefusedError(f"{exc} (#5110)") from exc
    except RuntimeError as exc:
        raise TargetRootsConfigError(str(exc)) from exc


def resolve_target_repo_dir(
    repo_full: str,
    default_parent: Path,
    roots: list[Path] | None = None,
) -> Path | None:
    """#1360, #4779: resolve the local clone path for a fleet repo across Projects roots.

    Returns Path to the local clone, or None if not found under any root.

    Lookup (#4779):
    1. Resolve the Projects roots list (`roots` when explicitly passed; else
       `projects_root.projects_roots()` when `paths.projects_roots_file` is
       configured; else `[default_parent.parent]`).
    2. Require every configured root to exist on disk (`TargetRootsConfigError`
       if any root is missing so a second copy cannot hide under it).
    3. Find all copies `<root>/<short_name>` across every root. If more than
       one root holds `<short_name>`, return the copy the Projects roots
       setting's `live_copies` names for it (#5110). With no entry, raise
       `DuplicateTargetRepoError` naming every copy — never silently pick a
       stale copy or test/merge (#4779 R2). An entry naming a folder that is
       not one of the copies, or is not a git checkout, raises
       `LiveCopyRefusedError` naming why; no copy is picked by guess.
    4. If exactly one copy exists, return it when `<copy>/.git` exists, else None.
    5. If no copy exists under any searched root and `<short_name>` matches
       `default_parent.name` with a `.git`, return `default_parent` (the
       AZ-self path). Otherwise return None so the caller counts `#missing-clone`.
    """
    repo_name = repo_full.split("/")[-1]
    search_roots = _search_roots(default_parent, roots=roots)
    missing = projects_root.missing_roots(search_roots)
    if missing:
        raise TargetRootsConfigError(
            "a Projects root does not exist, so target repo lookup stopped: "
            + ", ".join(str(r) for r in missing)
            + "; restore it or update the Projects roots setting (#4779)"
        )

    copies: list[Path] = []
    seen_keys: set[str] = set()
    for root in search_roots:
        candidate = root / repo_name
        if not candidate.exists():
            continue
        key = os.path.normcase(str(candidate.resolve()))
        if key in seen_keys:
            continue
        seen_keys.add(key)
        copies.append(candidate)

    if len(copies) > 1:
        return _live_copy(repo_name, copies, roots)
    if len(copies) == 1:
        return copies[0] if (copies[0] / ".git").exists() else None

    if repo_name == default_parent.name and (default_parent / ".git").exists():
        return default_parent
    return None


def list_fleet_repos(user: str = GITHUB_USER) -> list[str]:
    """List user-owned repos that we should attempt to process.

    #1839: the fleet is the WORK QUEUE -- repos with at least one open
    dependabot PR -- intersected with the user's non-archived, non-fork
    repos. Pre-#1839 this probed each repo for a root `pyproject.toml`
    (the gate was Poetry-only), which excluded exactly the JS repos the
    gate can now handle (~47 of the fleet's 84 open dependabot PRs on
    2026-07-28) and burned one API probe per repo. With per-ecosystem
    gate selection in _process_pr_inside_worktree, any repo with open
    PRs is processable; repos with nothing open have nothing to do.

    Returned sorted for deterministic ordering run to run.

    #4750: the listing also carries each repository's visibility, which is
    recorded in _REPO_VISIBILITY so repo_is_public needs no second call.
    """
    result = run([
        "gh", "repo", "list", user,
        "--limit", str(FLEET_REPO_LIMIT),
        "--json", "name,nameWithOwner,isArchived,isFork,visibility",
    ])
    if result.returncode != 0:
        msg = f"ERROR: Failed to list fleet repos: {(result.stderr or '').strip()[:300]}"
        print(msg, file=sys.stderr)
        alert_operator(
            what=f"list fleet repositories for {user}",
            where="tools/dependabot_review.py, list_fleet_repos",
            cause=msg,
            consequence="fleet enumeration aborted with exit 1",
        )
        sys.exit(msg)
    repos = json.loads(result.stdout or "[]")
    for r in repos:
        visibility = str(r.get("visibility") or "").strip().upper()
        if visibility:
            _REPO_VISIBILITY[r["nameWithOwner"]] = visibility
    allowed = {
        r["nameWithOwner"] for r in repos
        if not r.get("isArchived") and not r.get("isFork")
    }

    search = run([
        "gh", "search", "prs",
        "--author", "app/dependabot",
        "--state", "open",
        "--owner", user,
        "--limit", str(FLEET_REPO_LIMIT),
        "--json", "repository",
    ])
    if search.returncode != 0:
        msg = f"ERROR: Failed to search open dependabot PRs: {(search.stderr or '').strip()[:300]}"
        print(msg, file=sys.stderr)
        alert_operator(
            what=f"search open dependabot PRs for {user}",
            where="tools/dependabot_review.py, list_fleet_repos",
            cause=msg,
            consequence="fleet enumeration aborted with exit 1",
        )
        sys.exit(msg)
    rows = json.loads(search.stdout or "[]")
    with_open_prs = {row["repository"]["nameWithOwner"] for row in rows}

    return sorted(with_open_prs & allowed)


def repo_is_public(repo: str) -> tuple[bool, str]:
    """#4750: whether GitHub reports ``repo`` as PUBLIC, and if not, why.

    Returns ``(True, "")`` for a public repository and ``(False, reason)``
    for any other. The visibility comes from this run's fleet listing when it
    covered the repository, and otherwise from ``gh repo view``. A visibility
    that cannot be read counts as private: skipping spends no Actions minutes,
    and acting on a private repository would.
    """
    visibility = _REPO_VISIBILITY.get(repo)
    if visibility is None:
        try:
            result = run(["gh", "repo", "view", repo,
                          "--json", "visibility", "--jq", ".visibility"],
                         timeout=VISIBILITY_TIMEOUT_S)
        except OSError as exc:
            return False, (f"visibility could not be read "
                           f"({type(exc).__name__}: {exc}); treated as private")
        if result.returncode != 0:
            detail = ((result.stderr or "").strip()
                      or f"exit {result.returncode}")
            return False, (f"visibility could not be read ({detail[:200]}); "
                           f"treated as private")
        visibility = (result.stdout or "").strip().upper()
        if not visibility:
            return False, ("visibility could not be read (gh returned "
                           "nothing); treated as private")
        _REPO_VISIBILITY[repo] = visibility
    if visibility == "PUBLIC":
        return True, ""
    return False, f"visibility is {visibility}"


def select_public_repos(
    repos: list[str], include_private: bool,
) -> tuple[list[str], list[str]]:
    """#4750: split ``repos`` into those this run acts on and those it skips.

    main() calls this once, before the zero-review pre-pass, and every path
    that acts on a repository (the pre-pass, the worker pool, the sequential
    loop, --repo mode) takes its repositories from the first list. Each
    skipped repository prints one line naming it and the reason. With
    ``include_private`` every repository is kept and no visibility is read.
    """
    if include_private:
        return list(repos), []
    kept: list[str] = []
    skipped: list[str] = []
    for repo in repos:
        public, reason = repo_is_public(repo)
        if public:
            kept.append(repo)
        else:
            skipped.append(repo)
            print(f"  [SKIP] {repo}: {reason}. Private repositories are "
                  f"skipped this run; the reason is printed above (#4750, "
                  f"#5105).")
    return kept, skipped


@dataclass(frozen=True)
class PrivateBudget:
    """#5105: this month's private Actions Linux minutes, as billing reported.

    ``minutes`` is None when they could not be read, and ``reason`` says why.
    """

    minutes: float | None
    reason: str = ""


def private_budget_failure(reason: str) -> PrivateBudget:
    """#5105: a billing read that failed. The minutes are unknown, so the run
    fails closed: every private repository is skipped."""
    return PrivateBudget(None, reason)


def billing_month() -> tuple[int, int]:
    """#5105: the calendar month GitHub bills in, by UTC: (year, month)."""
    now = datetime.datetime.now(datetime.UTC)
    return now.year, now.month


def format_minutes(minutes: float) -> str:
    """#5105: minutes as the startup line prints them: whole minutes with no
    decimal point, anything else to two places."""
    if float(minutes).is_integer():
        return str(int(minutes))
    return f"{minutes:.2f}"


def read_private_minutes(user: str, year: int, month: int) -> PrivateBudget:
    """#5105: the month-to-date Actions Linux minutes of ``user``'s private
    repositories, summed from GitHub's billing usage report.

    Each entry with ``sku`` "Actions Linux" names a repository by its bare
    name; its visibility comes from this run's fleet listing, or from
    ``gh repo view`` for a repository the listing did not cover. Public
    repositories' minutes are left out. Any failure -- the call failing, JSON
    that does not parse or has an unexpected shape, or a billed repository
    whose visibility cannot be resolved -- returns a failure with the reason,
    never a partial sum.
    """
    endpoint = (f"users/{user}/settings/billing/usage"
                f"?year={year}&month={month}")
    try:
        result = run(["gh", "api", endpoint], timeout=BILLING_TIMEOUT_S,
                     quiet_on_failure=True)
    except OSError as exc:
        return private_budget_failure(
            f"the billing usage API could not be called "
            f"({type(exc).__name__}: {exc})")
    if result.returncode != 0:
        detail = (result.stderr or "").strip() or f"exit {result.returncode}"
        return private_budget_failure(
            f"the billing usage API failed ({detail[:200]})")
    try:
        payload = json.loads(result.stdout or "")
    except ValueError as exc:
        return private_budget_failure(
            f"the billing usage API returned malformed JSON ({exc})")
    items = payload.get("usageItems") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return private_budget_failure(
            "the billing usage API returned unexpected JSON (no usageItems "
            "list)")
    total = 0.0
    for item in items:
        if not isinstance(item, dict):
            return private_budget_failure(
                "the billing usage API returned unexpected JSON (an entry "
                "that is not an object)")
        if item.get("sku") != BILLING_SKU:
            continue
        name = item.get("repositoryName")
        quantity = item.get("quantity")
        if (not isinstance(name, str) or not name.strip()
                or "/" in name
                or isinstance(quantity, bool)
                or not isinstance(quantity, (int, float))
                or not 0 <= quantity < float("inf")
                or item.get("unitType") != BILLING_UNIT):
            return private_budget_failure(
                f"the billing usage API returned unexpected JSON (an "
                f"{BILLING_SKU} entry without a repository name, a "
                f"non-negative quantity and the unit {BILLING_UNIT})")
        repo = f"{user}/{name.strip()}"
        public, _ = repo_is_public(repo)
        if public:
            continue
        if repo not in _REPO_VISIBILITY:
            return private_budget_failure(
                "the visibility of a repository billed this month could not "
                "be resolved")
        total += quantity
    return PrivateBudget(total)


def merge_driver_unready() -> _merge_driver.DependabotLanding | None:
    """#5105: why the external merge driver could not merge any PR tonight,
    or None when it is configured, readable and has its Dependabot mode.

    The reasons never name the driver's path.
    """
    try:
        driver = _merge_driver.driver_path()
    except _merge_driver.MergeDriverError:
        return _merge_driver.dependabot_failure("not_configured", (
            f"the external merge driver is not configured "
            f"({_merge_driver.DRIVER_ENV} is unset or names no file)"))
    try:
        has_mode = _merge_driver.has_dependabot_mode(driver)
    except OSError as exc:
        return _merge_driver.dependabot_failure("driver_unreadable", (
            f"the external merge driver could not be read "
            f"({type(exc).__name__})"))
    if not has_mode:
        return _merge_driver.dependabot_failure("no_dependabot_mode", (
            f"the external merge driver has no "
            f"{_merge_driver.DEPENDABOT_FLAG} mode"))
    return None


def decide_private_repos(*, fleet: bool, public_only: bool,
                         include_private: bool,
                         ceiling: int) -> tuple[bool, str]:
    """#5105: whether this run acts on private repositories, and if not, why.

    A fleet sweep reads the month's private Actions Linux minutes and prints
    them against ``ceiling`` on one line, whatever else is decided, then acts
    on private repositories only when the switch or --include-private is on,
    --public-only is not, the minutes were read and are strictly below the
    ceiling, and the external merge driver can merge. A sweep of one named
    repository reads no billing and acts on a private repository only with
    --include-private, as before #5105.
    """
    if not fleet:
        if public_only:
            return False, "--public-only was passed"
        if include_private:
            return True, ""
        return False, ("a sweep of one named repository acts on a private "
                       "repository only with --include-private")
    year, month = billing_month()
    budget = read_private_minutes(GITHUB_USER, year, month)
    shown = ("unknown" if budget.minutes is None
             else format_minutes(budget.minutes))
    print(f"Private Actions minutes this month (#5105): {shown} / {ceiling} "
          f"({year}-{month:02d}, {BILLING_SKU}, private repositories only)")
    if public_only:
        return False, "--public-only was passed"
    if not (INCLUDE_PRIVATE_REPOS or include_private):
        return False, ("the INCLUDE_PRIVATE_REPOS switch is off and "
                       "--include-private was not passed")
    if budget.minutes is None:
        return False, ("failing closed, this month's private minutes are "
                       f"unknown: {budget.reason}")
    if budget.minutes >= ceiling:
        return False, (f"{shown} private minutes this month reached the "
                       f"{ceiling}-minute ceiling")
    blocker = merge_driver_unready()
    if blocker is not None:
        return False, (f"{blocker.detail}, so no private repository's PR "
                       f"could be merged")
    return True, ""


# ---------------------------------------------------------------------------
# Per-repo processing (Issue #1093 — extracted for cross-repo parallelism)
# ---------------------------------------------------------------------------

def process_repo(
    repo: str,
    main_repo: Path,
    dry_run: bool = False,
    ignore_orphans: bool = False,
    budget: PRBudget | None = None,
    skip_after: int = SKIP_AFTER_DEFERRALS,
    only_prs: set[int] | None = None,
    skip_prs: set[int] | None = None,
    ledger: "InFlightLedger | None" = None,
    roots: list[Path] | None = None,
) -> dict[str, list[str]]:
    """Process all dependabot PRs in one repo, sequentially.

    #1360: `main_repo` here is only used as a parent-dir hint for finding
    the sibling clone of `repo`. The actual worktree machinery operates
    on the target repo's git, not main_repo's. Skips the repo entirely
    if no local clone is found.

    Within a repo, PR processing is sequential — each merge moves
    `main` and subsequent PRs need to test against the new HEAD.
    Cross-repo parallelism is the caller's responsibility.

    Returns a per-repo result dict with the same shape as the
    aggregate (merged / deferred / errored / limit_skipped /
    skipped_unchanged lists of `repo#N` strings). Empty lists when no
    PRs are open.

    #1339: PRs process oldest-first (ascending PR number) — FIFO drains
    the queue tail, and under ``--limit`` it makes selection deterministic
    instead of inheriting gh's newest-first listing order.

    #4737: every tested or skipped PR is recorded once, through
    _record_outcome, with one OUTCOME line. With a ``ledger``, a PR is
    entered in it before it is tested and cleared once its outcome is
    recorded; a PR that IN_FLIGHT_STRIKES runs began at its current head
    without recording an outcome is deferred without running. Anything that
    escapes the PR loop carries the results so far as ``dependabot_partial``.
    """
    sub: dict[str, list[str]] = {k: [] for k in RESULT_KEYS}
    print(f"\n{'=' * 60}")
    print(f"REPO: {repo}")
    print(f"{'=' * 60}")

    # #1360, #4779: resolve the target repo's local clone across all configured
    # Projects roots. A repository held under two roots is processed from the
    # copy live_copies names (#5110); with no entry it is refused and counted
    # (#duplicate-clone), and an entry that cannot be used is refused and
    # counted (#live-copy-refused); a broken/missing root is counted
    # (#roots-config-error); a repository under no root stays counted
    # (#missing-clone).
    try:
        target_repo = (
            resolve_target_repo_dir(repo, main_repo)
            if roots is None
            else resolve_target_repo_dir(repo, main_repo, roots=roots)
        )
    except DuplicateTargetRepoError as exc:
        print(f"  ERROR: {exc}", file=sys.stderr)
        sub["errored"].append(f"{repo}#{exc.tag}")
        return sub
    except TargetRootsConfigError as exc:
        print(f"  ERROR: {exc}", file=sys.stderr)
        sub["errored"].append(f"{repo}#roots-config-error")
        return sub

    if target_repo is None:
        repo_name = repo.split("/")[-1]
        searched = ", ".join(str(r / repo_name) for r in _search_roots(main_repo, roots=roots))
        msg = (
            f"SKIP: no local clone for {repo} (looked at {searched}). "
            f"Clone the repo locally and re-run."
        )
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"locate local clone for {repo}",
            where="tools/dependabot_review.py, process_repo",
            cause=msg,
            consequence="repo recorded errored (#missing-clone); sweep continues",
            repo=repo,
        )
        sub["errored"].append(f"{repo}#missing-clone")
        return sub

    # #1360/#1358/#4779: per-repo orphan canary and git access verification.
    # If git refuses the checkout (e.g., Windows safe.directory refusal on a
    # \\wsl.localhost checkout), record a counted, named error and never fall
    # back to another copy.
    try:
        orphans = check_for_orphan_worktrees(target_repo)
    except GitAccessRefusedError as exc:
        print(f"  ERROR: {exc}", file=sys.stderr)
        sub["errored"].append(f"{repo}#git-access-refused")
        return sub
    except OrphanCanaryError as exc:
        print(f"  ERROR: {exc}", file=sys.stderr)
        sub["errored"].append(f"{repo}#orphan-canary-failed")
        return sub
    if orphans:
        print(
            f"  WARNING: pre-existing dependabot worktrees on "
            f"{target_repo.name}:",
            file=sys.stderr,
        )
        for o in orphans:
            print(f"    {o}", file=sys.stderr)
        if not ignore_orphans:
            print(
                f"  SKIP: {repo} this run. Resolve the orphans, then re-run. "
                f"Pass --ignore-orphans to override.",
                file=sys.stderr,
            )
            sub["errored"].append(f"{repo}#orphan-worktrees")
            return sub
        print(
            "  proceeding anyway because --ignore-orphans was set",
            file=sys.stderr,
        )

    try:
        prs = list_dependabot_prs(repo)
    except PRListError as e:
        # #1370: a PR-list failure for this repo must not abort the whole
        # fleet sweep. Record it as errored and move on; other repos'
        # results still aggregate into the summary.
        print(f"  ERROR: {e}", file=sys.stderr)
        alert_operator(
            what=f"list open dependabot PRs for {repo}",
            where="tools/dependabot_review.py, process_repo",
            cause=str(e),
            consequence="repo recorded errored (#pr-list-failed); sweep continues",
            repo=repo,
        )
        sub["errored"].append(f"{repo}#pr-list-failed")
        return sub
    if not prs:
        print(f"  No open dependabot PRs in {repo}.")
        return sub
    print(f"  Found {len(prs)} open dependabot PR(s):")
    for pr in prs:
        print(f"    #{pr.number}: {pr.title} "
              f"({count_packages(pr.body)} packages)")
    if dry_run:
        return sub
    try:
        for pr in sorted(prs, key=lambda p: p.number):
            # #2155: the zero-review pre-pass runs this same function with
            # `only_prs` set, so its PRs go through every gate below exactly
            # as the normal sweep would -- no second processing path to
            # drift. The sweep then passes `skip_prs` for whatever the
            # pre-pass already handled, so a PR is never audited twice in one
            # run (which would post a duplicate review and spend a second
            # budget slot).
            if only_prs is not None and pr.number not in only_prs:
                continue
            if skip_prs and pr.number in skip_prs:
                continue
            # #1838: a PR already deferred at this exact head SHA cannot
            # produce a different result -- skip before spending a budget
            # slot, building a worktree, or posting a duplicate review.
            if already_deferred_at_head(pr, repo, skip_after):
                print(f"  SKIP #{pr.number}: deferred {skip_after}+ times at "
                      f"current head {pr.head_oid[:9]} -- unchanged since "
                      f"last audit (#1838/#1947)")
                _record_outcome(
                    sub, repo, pr, "skipped_unchanged",
                    f"deferred {skip_after}+ times at current head "
                    f"{pr.head_oid[:9]}; unchanged since last audit",
                )
                continue
            key = f"{repo}#{pr.number}"
            # #4737 R3: a run that began this PR and recorded no outcome left
            # its entry behind. Say so; once IN_FLIGHT_STRIKES runs have done
            # it at the PR's current head, do not run it a further time.
            prior = ledger.entry(key) if ledger is not None else None
            if prior is not None:
                prior_runs = prior.get("runs") or []
                prior_head = str(prior.get("head") or "")
                last_run = prior_runs[-1] if prior_runs else "?"
                repeat = (f"run {last_run} began this PR at head "
                          f"{prior_head[:9]} and recorded no outcome")
                print(f"  REPEAT PR #{pr.number}: {repeat}")
                if (pr.head_oid and prior_head == pr.head_oid
                        and len(prior_runs) >= IN_FLIGHT_STRIKES):
                    _record_outcome(
                        sub, repo, pr, "deferred",
                        f"{repeat}; deferred without running after "
                        f"{len(prior_runs)} runs with no outcome",
                    )
                    continue
            if budget is not None and not budget.try_acquire():
                # #1339: budget spent — remaining PRs are untouched, recorded
                # visibly (no silent caps), and left for the next harvest.
                _record_outcome(
                    sub, repo, pr, "limit_skipped",
                    "harvest limit reached; left for the next run",
                )
                continue
            if ledger is not None:
                ledger.begin(key, pr.head_oid)
            try:
                result = process_pr(pr, repo, target_repo)
            except KeyboardInterrupt:
                # The entry stays: the next run reports this PR as a repeat
                # and, at IN_FLIGHT_STRIKES, defers it without running it.
                _record_outcome(
                    sub, repo, pr, "errored",
                    "interrupted by SIGINT during this PR; in-flight entry "
                    "kept (see #4740)",
                )
                raise
            except Exception as exc:  # noqa: BLE001 -- recorded, alerted, next PR
                traceback.print_exc()
                cause = f"{type(exc).__name__}: {exc}"
                _record_outcome(sub, repo, pr, "errored", cause)
                if ledger is not None:
                    ledger.clear(key)
                alert_operator(
                    what=f"testing dependabot PR {key}",
                    where="tools/dependabot_review.py, process_repo",
                    cause=cause,
                    consequence=(
                        f"{key} is recorded errored for this run; the sweep "
                        f"goes on to the repo's next PR"
                    ),
                    repo=repo,
                )
                continue
            status = str(result)
            reason = getattr(result, "reason", "")
            if status not in OUTCOME_STATUSES:
                reason = (f"process_pr returned the unknown status "
                          f"{status!r}" + (f" ({reason})" if reason else ""))
                status = "errored"
            _record_outcome(sub, repo, pr, status, reason)
            if ledger is not None:
                ledger.clear(key)
    except BaseException as exc:
        exc.dependabot_partial = sub
        raise
    return sub


def _record_outcome(sub: dict[str, list[str]], repo: str, pr: PRInfo,
                    status: str, reason: str) -> None:
    """Record one PR's result in ``sub`` and print its OUTCOME line (#4737)."""
    sub[status].append(f"{repo}#{pr.number}")
    print(f"  OUTCOME PR #{pr.number}: {status} -- {reason}")


def _extend_results(results: dict[str, list[str]],
                    sub: dict[str, list[str]] | None) -> None:
    """Add one process_repo result dict, possibly partial, to ``results``."""
    if not sub:
        return
    for k in RESULT_KEYS:
        results[k].extend(sub.get(k, []))


def _repo_level_errors(repo: str, sub: dict[str, list[str]]) -> list[str]:
    """The errored entries in ``sub`` that name ``repo`` itself, not one PR (#5107).

    process_repo records a repository it refused before listing its PRs as
    ``<repo>#<reason>`` (``#duplicate-clone``, ``#missing-clone`` and the
    rest); a PR's entry is ``<repo>#<number>``.
    """
    prefix = f"{repo}#"
    return [
        entry for entry in sub.get("errored", [])
        if entry.startswith(prefix) and not entry[len(prefix):].isdigit()
    ]


# ---------------------------------------------------------------------------
# Worktree guard (#1699)
# ---------------------------------------------------------------------------

def is_linked_worktree(repo: Path) -> bool:
    """True if `repo` is a LINKED git worktree rather than a main working tree.

    dependabot_review creates and tears down its own `dependabot-audit-N`
    worktrees off the main repo. If it is itself launched from inside a linked
    worktree, `--main-repo` (which defaults to cwd) silently points at the
    worktree, and the tool starts adding worktrees-of-a-worktree and deleting
    branches against the wrong git dir. The /dependabot skill's "do NOT invoke
    from inside a worktree" rule was enforced by memory alone; this is the
    code-level guard.

    Detection is the canonical one: compare the per-worktree git dir
    (`--absolute-git-dir`) to the shared common dir (`--git-common-dir`). In a
    linked worktree the former is `…/.git/worktrees/<name>` and the latter is
    `…/.git`; in the main working tree they resolve to the same path.

    Returns False when `repo` has no `.git` entry (the separate `.git`-exists
    check owns plain non-git directories). Raises RuntimeError / OSError and
    alerts when git cannot be executed, `git rev-parse` fails inside a git
    repo, or path resolution fails (#4038).
    """
    if not (repo / ".git").exists():
        return False

    def _git_out(*args: str) -> tuple[int, str, str]:
        try:
            r = subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", check=False,
            )
        except OSError as exc:
            msg = f"worktree guard could not execute git in {repo}: {exc}"
            print(f"ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what=f"run worktree guard on {repo}",
                where="tools/dependabot_review.py, is_linked_worktree",
                cause=msg,
                consequence="raising RuntimeError; refusing to bypass worktree guard",
                repo=str(repo),
            )
            raise RuntimeError(msg) from exc
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()

    rc_gd, git_dir, err_gd = _git_out("rev-parse", "--absolute-git-dir")
    rc_cd, common_dir, err_cd = _git_out("rev-parse", "--git-common-dir")
    if rc_gd != 0 or rc_cd != 0 or not git_dir or not common_dir:
        msg = (
            f"worktree guard `git rev-parse` failed in {repo} "
            f"(git-dir rc={rc_gd} {err_gd!r}, common-dir rc={rc_cd} {err_cd!r})"
        )
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"verify git worktree layout for {repo}",
            where="tools/dependabot_review.py, is_linked_worktree",
            cause=msg,
            consequence="raising RuntimeError; refusing to bypass worktree guard",
            repo=str(repo),
        )
        raise RuntimeError(msg)

    git_dir_p = Path(git_dir)
    common_p = Path(common_dir)
    if not common_p.is_absolute():
        # `--git-common-dir` may be relative to the worktree cwd.
        common_p = repo / common_p
    try:
        if git_dir_p.resolve() != common_p.resolve():
            return True
    except OSError as exc:
        msg = f"worktree guard path resolution failed for {repo}: {exc}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"resolve git dir paths for {repo}",
            where="tools/dependabot_review.py, is_linked_worktree",
            cause=msg,
            consequence="raising OSError; refusing to fall back to parts heuristic",
            repo=str(repo),
        )
        raise
    return "worktrees" in git_dir_p.parts


def guard_not_worktree(main_repo: Path) -> None:
    """Refuse to run when `main_repo` is a linked worktree (#1699). Exits."""
    if is_linked_worktree(main_repo):
        sys.exit(
            f"REFUSING TO RUN: {main_repo} is a linked git worktree, not a main "
            f"working tree.\n"
            f"dependabot_review.py creates its own audit worktrees off the main "
            f"repo and must be launched from the main working tree.\n"
            f"cd into the main repo (the dir whose .git is a directory) and pass "
            f"--main-repo <main-repo-path>, then re-run. (#1699)"
        )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _one_alert_email(run_main):
    """One run, with one alert email at most (#5108).

    Every failure the run alerts is collected (``RUN_ALERTS``) and carried by
    the end-of-run alert at the end of ``main``. A run that stops before that
    alert (an exception, ``sys.exit``, an interrupt) still emails what it
    collected, once, here.
    """
    @functools.wraps(run_main)
    def wrapped() -> None:
        RUN_ALERTS.start()
        stopped_by = "the run returned before its end-of-run alert"
        try:
            run_main()
        except BaseException as exc:
            stopped_by = f"the run stopped early: {type(exc).__name__}: {exc}"
            raise
        finally:
            collected = RUN_ALERTS.stop()
            if collected:
                alert_operator(
                    what="dependabot review run ended early",
                    where="tools/dependabot_review.py, main",
                    cause=_with_collected(stopped_by, collected),
                    consequence="the run's remaining work did not happen; "
                                "the run log has the detail",
                )
    return wrapped


@_one_alert_email
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Deterministic dependabot PR review + merge "
                    "(author gate + exit-code gate, no LLM in loop).",
    )
    parser.add_argument("--repo", default=DEFAULT_REPO,
                        help=f"GitHub repo (default: {DEFAULT_REPO})")
    parser.add_argument(
        "--fleet", action="store_true",
        help=(
            "Process dependabot PRs across ALL user-owned repos with open "
            "dependabot PRs — every ecosystem, not just Poetry (#1839). "
            "Multiplies review-event volume across the fleet. Mutually "
            "exclusive with --repo (--fleet wins). (#1091)"
        ),
    )
    parser.add_argument(
        "--workers", type=int, default=3,
        help=(
            "Cross-repo parallelism (#1093). Number of repos to process "
            "concurrently in --fleet mode. PRs within a single repo "
            "remain sequential (each merge moves main; the next PR "
            "should test against the new HEAD). Ignored when --fleet "
            "is not set. Default: 3."
        ),
    )
    parser.add_argument("--main-repo", default=str(Path.cwd()),
                        help="Path to main repo (default: cwd)")
    parser.add_argument("--dry-run", action="store_true",
                        help="List PRs that would be processed; take no action")
    parser.add_argument(
        "--ignore-orphans", action="store_true",
        help=(
            "#1133: by default the script refuses to run if pre-existing "
            "`*-dependabot-N` worktrees are detected (signal that a prior "
            "run leaked state). Pass this to proceed anyway -- but resolve "
            "the orphans first or they accumulate."
        ),
    )
    parser.add_argument(
        "--limit", type=int, default=0,
        help=(
            "#1339: process at most N PRs this run (0 = unlimited, the "
            "default). Merged, deferred, and errored attempts all consume "
            "budget; remaining PRs are reported as limit-skipped and left "
            "for the next harvest. Selection is deterministic: repos in "
            "name order, PRs oldest-first — so consecutive limited runs "
            "drain the queue FIFO. Implies sequential processing "
            "(--workers is ignored)."
        ),
    )
    parser.add_argument(
        "--reaudit-all", action="store_true",
        help=(
            "#1947: audit every PR even if this tool already deferred it at "
            "the same head SHA. Normally a PR deferred SKIP_AFTER_DEFERRALS "
            "times at one SHA is skipped, which keeps a permanently-red repo "
            "from costing an audit per day forever -- but it also strands "
            "PRs whose deferral came from a flaky test or from a bug since "
            "fixed. This forces a full sweep: strictly MORE verification "
            "than the default, never less."
        ),
    )
    parser.add_argument(
        "--no-run-log", action="store_true",
        help=(
            "#1403: by default every run tees its full output to a "
            "timestamped file under data/dependabot-runs/ in AssemblyZero "
            "(manual drains previously left no record). Pass this to skip."
        ),
    )
    parser.add_argument(
        "--audit-python", default=None, metavar="PATH",
        help=(
            "#2126: interpreter to build the audit venv with. The venv is "
            "rebuilt from scratch per PR, so a locked binary dependency with "
            "no wheel for the default interpreter makes every audit a source "
            "build -- and fail, for every PR, including an unchanged baseline. "
            "Overrides DEPENDABOT_AUDIT_PYTHON. Unset means whatever poetry "
            "picks."
        ),
    )
    parser.add_argument(
        "--include-private", action="store_true",
        help=(
            "#4750: act on private repositories too, for this run only. By "
            "default the tool acts only on repositories GitHub reports as "
            "PUBLIC, because on a private repository every review, merge and "
            "@dependabot command spends GitHub Actions minutes. The standing "
            "switch is INCLUDE_PRIVATE_REPOS. #5105: with --repo, this is "
            "the only way to act on a private repository; in a fleet sweep "
            "the private-minutes ceiling still applies."
        ),
    )
    parser.add_argument(
        "--public-only", action="store_true",
        help=(
            "#5105: act on public repositories only, for this run, even when "
            "this month's private Actions minutes are under the ceiling. A "
            "fleet sweep still prints the month's private minutes."
        ),
    )
    parser.add_argument(
        "--private-minutes-ceiling", type=int,
        default=PRIVATE_MINUTES_CEILING, metavar="MINUTES",
        help=(
            "#5105: a fleet sweep acts on private repositories only while "
            "this calendar month's private Actions Linux minutes are "
            "strictly below this many (default "
            f"{PRIVATE_MINUTES_CEILING}, the operator's ruling). 0 skips "
            "private repositories."
        ),
    )
    args = parser.parse_args()
    if args.private_minutes_ceiling < 0:
        sys.exit(f"--private-minutes-ceiling must be >= 0, got "
                 f"{args.private_minutes_ceiling}")
    if args.public_only and args.include_private:
        sys.exit("--public-only and --include-private contradict each other; "
                 "pass one")

    if args.audit_python:
        global AUDIT_PYTHON
        AUDIT_PYTHON = args.audit_python

    # #1876: UTF-8 the streams BEFORE _Tee wraps them, so both the
    # terminal and the run log can carry subprocess output verbatim.
    _force_utf8_streams()

    # #1403: open the run log FIRST so every subsequent line is recorded.
    run_log_path = None if args.no_run_log else setup_run_log()
    if run_log_path:
        print(f"Run log: {run_log_path}")

    main_repo = Path(args.main_repo).resolve()
    if not (main_repo / ".git").exists():
        sys.exit(f"Not a git repo: {main_repo}")

    # #1699: a linked worktree also has a `.git` (a file, not a dir), so it
    # passes the check above. Refuse here -- running from a worktree makes the
    # tool add worktrees-of-a-worktree and delete branches against the wrong
    # git dir. This replaces the memory-only "don't run from a worktree" rule.
    guard_not_worktree(main_repo)

    # #1360: the orphan-worktree canary is now per-repo (inside
    # process_repo). Pre-#1360 there was a global canary here that
    # aborted the whole fleet on AssemblyZero's worktree state; that
    # blocked work across 16 repos every time AZ had even one orphan,
    # and conflated foreign-repo worktrees (which pre-#1360 lived in
    # AZ's namespace) with AZ's own orphans. See #1360 for the full
    # investigation; #1358 closed by this same change.

    # #4750: visibility is read afresh in every run.
    _REPO_VISIBILITY.clear()

    # Issue #1091: fleet mode enumerates user-owned Poetry repos.
    if args.fleet:
        print(f"Fleet mode — enumerating {GITHUB_USER}'s repos with open "
              f"dependabot PRs (#1839)...")
        repos = list_fleet_repos()
        print(f"  Found {len(repos)} repo(s) with open dependabot PRs.")
    else:
        repos = [args.repo]

    # #4750: act only on public repositories unless private ones are on. This
    # is the one point every path passes through: the pre-pass, the worker
    # pool, the sequential loop and --repo mode all take their repositories
    # from `repos` below, so a skipped repository gets no review, comment,
    # @dependabot command, merge or test run.
    # #5105: a fleet sweep turns private repositories on only under the
    # month's private-minutes ceiling, failing closed; the reason they are
    # off is printed once, here.
    include_private, private_reason = decide_private_repos(
        fleet=args.fleet, public_only=args.public_only,
        include_private=args.include_private,
        ceiling=args.private_minutes_ceiling)
    if include_private:
        print("Private repositories included this run (#4750, #5105).")
    else:
        print(f"Private repositories skipped this run (#5105): "
              f"{private_reason}.")
        print(f"Public repositories only (#4750): checking the visibility of "
              f"{len(repos)} repo(s)...")
    repos, skipped_private = select_public_repos(repos, include_private)

    # #1339: calibrated harvest. gh's repo listing orders by recent push
    # (non-deterministic run to run), so a limited run sorts repos by name
    # — with oldest-first PRs inside process_repo, consecutive limited
    # runs drain the fleet queue FIFO, deterministically.
    # #1947: 0 disables the deferral skip entirely for this run.
    skip_after = 0 if args.reaudit_all else SKIP_AFTER_DEFERRALS
    if args.reaudit_all:
        print("Re-audit mode: the deferral skip is disabled; every open PR "
              "will be audited regardless of prior deferrals (#1947).")

    if args.limit < 0:
        sys.exit(f"--limit must be >= 0, got {args.limit}")
    budget = PRBudget(args.limit) if args.limit > 0 else None
    if budget:
        repos = sorted(repos)
        print(f"Harvest limit: {budget.limit} PR(s) this run (sequential).")

    # Aggregate results across repos.
    results: dict[str, list[str]] = {k: [] for k in RESULT_KEYS}
    # #4746: the Summary counts the reviews this run posts, so start at zero.
    REVIEW_TALLY.reset()

    # #4737 R3: one ledger for the run, shared by every process_repo call.
    # A run is named by its log file, or by the same timestamp form when it
    # keeps no log.
    ledger = InFlightLedger(
        IN_FLIGHT_LEDGER,
        run_log_path.name if run_log_path
        else datetime.datetime.now(datetime.UTC).astimezone().strftime(
            "%Y-%m-%d_%H%M%S"),
    )

    # #2155: zero-review pre-pass. Repos process in sorted-name order, so a
    # --limit budget is spent by the alphabetically-early repos and the same
    # tail is skipped "(queue untouched)" every single day. Deterministic
    # ordering makes that starvation permanent rather than merely unlucky:
    # two repos' PRs had never received one automated review.
    #
    # Only meaningful when a budget can actually run out, so it is gated on
    # `budget`. Uncapped runs reach everything anyway and would just pay the
    # extra review lookups for nothing.
    prepass: list[tuple[str, PRInfo]] = []
    if budget and repos:
        print(f"\nZero-review pre-pass: scanning {len(repos)} repo(s) for "
              f"PRs this tool has never audited (#2155)...")
        prepass = build_zero_review_queue(repos)
        if prepass:
            print(f"  {len(prepass)} never-audited PR(s), oldest first "
                  f"(max {ZERO_REVIEW_PREPASS_MAX}):")
            for repo, pr in prepass:
                print(f"    {repo}#{pr.number}  created {pr.created_at or '?'}"
                      f"  {pr.title[:60]}")
        else:
            print("  none — every open PR has been audited at least once.")

    # Numbers the pre-pass handled, per repo, so the normal sweep does not
    # audit them a second time in the same run.
    done_by_repo: dict[str, set[int]] = {}
    # #5107: repositories the pre-pass refused before listing a PR (a copy
    # under two Projects roots, no clone, an orphan worktree...). The sweep
    # would refuse them again for the same reason and count the error twice.
    refused_by_prepass: dict[str, list[str]] = {}

    # Wrap the worker dispatch + summary print in try/finally so the
    # Summary block ALWAYS prints, even when a stray SIGINT trips the
    # KeyboardInterrupt handler in __main__ before we'd otherwise
    # reach the summary section. Without this, the previous run
    # finished processing every PR but exited via SIGINT during
    # executor.shutdown() teardown, losing the entire Summary +
    # FLEET-COMPLETE marker. (Despite #1173's CREATE_NEW_PROCESS_GROUP
    # fix, SIGINT is still arriving from somewhere in the Windows
    # scheduled-task subprocess tree. Not worth chasing further --
    # belt-and-suspenders: print summary in finally.)
    try:
        # #2155: serve the starved tail first, through the ordinary
        # process_repo path so every gate (orphan canary, deferral skip,
        # budget, author/exit-code gates) applies unchanged. Grouped by repo
        # so each repo's worktree preconditions are established once.
        if prepass and not args.dry_run:
            by_repo: dict[str, set[int]] = {}
            for repo, pr in prepass:
                by_repo.setdefault(repo, set()).add(pr.number)
            for repo, numbers in by_repo.items():
                if budget is not None and budget.exhausted:
                    break
                print(f"\n{'=' * 60}\nPRE-PASS REPO: {repo}\n{'=' * 60}")
                try:
                    sub = process_repo(
                        repo, main_repo, args.dry_run, args.ignore_orphans,
                        budget=budget, skip_after=skip_after,
                        only_prs=numbers, ledger=ledger,
                    )
                except BaseException as exc:
                    # #4737: the PRs this repo finished before the failure
                    # still reach the summary in the finally below.
                    _extend_results(results,
                                    getattr(exc, "dependabot_partial", None))
                    raise
                _extend_results(results, sub)
                done_by_repo.setdefault(repo, set()).update(numbers)
                refused = _repo_level_errors(repo, sub)
                if refused:
                    refused_by_prepass[repo] = refused

        # Issue #1093: parallelize across repos in --fleet mode. Single-
        # repo mode (or --workers=1) keeps the sequential path. Within a
        # repo, processing is always sequential.
        if args.fleet and args.workers > 1 and not args.dry_run and not budget:
            print(f"\nProcessing {len(repos)} repo(s) with {args.workers} "
                  f"worker(s)...")
            with ThreadPoolExecutor(max_workers=args.workers) as executor:
                futures = {
                    executor.submit(
                        process_repo, repo, main_repo, args.dry_run,
                        args.ignore_orphans, None, skip_after,
                        ledger=ledger,
                    ): repo
                    for repo in repos
                }
                for future in as_completed(futures):
                    repo = futures[future]
                    try:
                        sub = future.result()
                    except KeyboardInterrupt as exc:
                        # Intentional Ctrl-C: let it propagate to __main__'s
                        # handler (sys.exit(130)). The finally below still
                        # prints the partial summary first, with the PRs
                        # this repo finished before it (#4737).
                        _extend_results(results,
                                        getattr(exc, "dependabot_partial", None))
                        raise
                    except BaseException as e:  # noqa: BLE001
                        # #1370: catch BaseException, not just Exception. A
                        # worker that raised SystemExit (e.g. a stray sys.exit
                        # deep in a helper) previously escaped an
                        # `except Exception` here, propagated out of the
                        # as_completed loop, and dropped every worker that
                        # hadn't been iterated yet -- truncating the summary
                        # even though those workers had completed. Recording
                        # the failing repo, alerting, and exiting non-zero
                        # after the summary keeps both truthfulness and loud
                        # failure (#1370, #4038).
                        tb = traceback.format_exc()
                        cause = f"{type(e).__name__}: {e}"
                        print(f"\n  ERROR: worker for {repo} raised: {cause}\n{tb}",
                              file=sys.stderr)
                        alert_operator(
                            what=f"dependabot worker for {repo}",
                            where="tools/dependabot_review.py, main",
                            cause=cause,
                            consequence=f"{repo} recorded errored; run will exit non-zero after summary",
                            repo=repo,
                        )
                        # #4737: the PRs it finished before it raised.
                        _extend_results(results,
                                        getattr(e, "dependabot_partial", None))
                        sub = {"merged": [], "deferred": [],
                               "errored": [repo], "limit_skipped": [],
                               "skipped_unchanged": []}
                    _extend_results(results, sub)
        else:
            for repo in repos:
                # #1339: once the budget is spent, later repos are not even
                # enumerated — their queues are untouched, next harvest's
                # name-ordered pass reaches them deterministically.
                if budget is not None and budget.exhausted:
                    print(f"\n  Harvest limit reached — skipping {repo} "
                          f"(queue untouched).")
                    continue
                if repo in refused_by_prepass:
                    # #5107: counted once, in the pre-pass.
                    print(f"\n  {repo}: already refused by the pre-pass this "
                          f"run ({', '.join(refused_by_prepass[repo])}); not "
                          f"processed or counted again (#5107).")
                    continue
                try:
                    sub = process_repo(
                        repo, main_repo, args.dry_run, args.ignore_orphans,
                        budget=budget, skip_after=skip_after,
                        skip_prs=done_by_repo.get(repo), ledger=ledger,
                    )
                except BaseException as exc:
                    # #4737: the PRs this repo finished before the failure
                    # still reach the summary in the finally below.
                    _extend_results(results,
                                    getattr(exc, "dependabot_partial", None))
                    raise
                _extend_results(results, sub)
    finally:
        # Dry-run skips the result-aggregation summary -- it only
        # listed PRs without taking action, so there's nothing to
        # summarize. Real runs always print Summary + FLEET-COMPLETE,
        # even if a stray SIGINT cut the processing loop short --
        # try/finally ensures we get the partial-results report.
        # No `return` here; return-in-finally would swallow any
        # KeyboardInterrupt being propagated up to __main__'s catch.
        if args.dry_run:
            print("\n(dry-run; exiting)")
        else:
            # Issue #1093: review-event counter. The counter makes Code
            # Review profile-stat math visible so the operator can verify
            # credit was earned each run. #4746: the counts are the reviews
            # approve_pr and review_comment_on_pr posted, as REVIEW_TALLY
            # recorded them, not inferred from the outcome lists: a PR
            # approved and then deferred or errored got an APPROVED review,
            # and a deferral that ran nothing posted no review.
            approved_events = REVIEW_TALLY.count(REVIEW_APPROVED)
            commented_events = REVIEW_TALLY.count(REVIEW_COMMENTED)
            total_events = approved_events + commented_events

            print("\n=== Summary ===")
            print(f"  Merged:   {results['merged']}")
            # #4744: no claim about the worktree here. process_pr removes it
            # on every path; a deferral's evidence is the run log and the
            # review comment on the PR.
            print(f"  Deferred: {results['deferred']}")
            print(f"  Errored:  {results['errored']}")
            if results["limit_skipped"]:
                # #1339: no silent caps — every PR the limit left behind
                # is named, so "covered everything" can never be misread.
                print(f"  Limit-skipped (left for next harvest): "
                      f"{results['limit_skipped']}")
            if results["skipped_unchanged"]:
                # #1838: standing deferrals with an unchanged head are not
                # re-audited; they create no review events and burn no
                # budget. A rebase or new push re-audits them.
                print(f"  Skipped (already deferred at unchanged head): "
                      f"{results['skipped_unchanged']}")
            if skipped_private:
                # #4750: repositories, not PRs, so they stay out of
                # RESULT_KEYS. None of them was touched this run.
                print(f"  Skipped (private, #4750): {skipped_private}")
            print(
                f"  Review events created: {approved_events} APPROVED "
                f"+ {commented_events} COMMENTED = {total_events} total"
            )

            # Self-marked completion line. The PowerShell wrapper's OK/EXIT
            # marker write proved unreliable in the scheduled-task context
            # (Status:Ready, Last Result:0, but no | OK | line ever lands).
            # Printing a marker as the last line of the python tool's output
            # bypasses that -- cmd /c >> $LogFile captures it reliably, since
            # we already know the per-line streaming works. morning_status_tool
            # can grep for this marker as a secondary completion signal.
            end_stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            print(
                f"\n=== {end_stamp} | FLEET-COMPLETE | "
                f"merged={len(results['merged'])} "
                f"deferred={len(results['deferred'])} "
                f"errored={len(results['errored'])} "
                f"skipped_unchanged={len(results['skipped_unchanged'])} ==="
            )
            # #1403: repeat the log path at the very end — after a long
            # drain the opening line is thousands of lines up-scroll.
            if run_log_path:
                print(f"Full run log: {run_log_path}")

    # #5108: collecting ends here, so the alert below is the run's one email
    # and carries every failure alerted while it ran.
    collected = RUN_ALERTS.stop()

    # #4038: never exit 0 when any PR or repo errored. #3124: an errored item
    # could not be determined, which is exit 2 in the scheme
    # tools/check_requirements.py documents; deferred never changes it.
    if not args.dry_run and results["errored"]:
        outcome = FleetOutcome(
            checked=(
                len(results["merged"]) + len(results["deferred"])
                + len(results["errored"]) + len(results["skipped_unchanged"])
            ),
            failed=0,
            not_determined=len(results["errored"]),
            deferred=len(results["deferred"]),
            noun="items",
        )
        msg = (
            f"dependabot review finished with {len(results['errored'])} "
            f"errored item(s): {results['errored']}. {outcome.closing_line()}"
        )
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what="dependabot review run",
            where="tools/dependabot_review.py, main",
            cause=_with_collected(msg, collected),
            consequence=(
                f"exiting {outcome.exit_code()} after printing full summary"
            ),
            repo="fleet" if args.fleet else args.repo,
        )
        sys.exit(outcome.exit_code())

    # #5108: a failure that left no errored item (a dry run's, or one whose
    # PR still reached an outcome) was not emailed when it happened, so it
    # is emailed here, once, with the rest.
    if collected:
        alert_operator(
            what="dependabot review run",
            where="tools/dependabot_review.py, main",
            cause=_with_collected(
                f"dependabot review finished with no errored item, but "
                f"{len(collected)} failure(s) or unmerged PR(s) were held for "
                f"this summary.",
                collected,
            ),
            consequence="the exit code is unchanged; each failure's own "
                        "consequence is listed above",
            repo="fleet" if args.fleet else args.repo,
        )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        # SIGINT can reach the parent for two distinct reasons on
        # Windows: (a) the user actually pressed Ctrl-C, or (b) a
        # child subprocess crashed and its console-group event
        # propagated up. The old message blamed the user
        # unconditionally -- which is wrong, and was reported as
        # #1172 after multiple phantom interruptions during tonight's
        # fleet runs. After landing the _CREATION_FLAGS isolation,
        # case (b) should be largely eliminated, but the message
        # stays neutral so we don't lie if it ever does fire.
        print(
            "\nInterrupted (SIGINT received) -- shutting down "
            "cleanly. Worker threads will finish their current PR's "
            "cleanup. Next run resumes from this state.",
            file=sys.stderr,
        )
        sys.exit(130)
