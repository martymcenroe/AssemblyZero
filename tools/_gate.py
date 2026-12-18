"""Typed-confirmation gate for elevated-risk fleet tools (AZ #1231).

Tools whose source contains a command from the CLAUDE.md root "Banned
commands (ALWAYS)" table use `--execute` (not `--apply`) as their
opt-in mutation flag, per the two-tier rule codified in CLAUDE.md root
section "Destructive Scripts — `--apply` and `--execute`".

Such tools call `require_confirmation(operation, target)` after their
dry-run preview and before any mutation. The operator must type:

    approve forbidden <operation> for <target>

verbatim, on stdin. No retry loop. Wrong input or EOF → exit code 2. Every
outcome appends one structured line, with `outcome` "approved" or
"refused", to ~/.cache/classic-pat-tools/gate-refusals.jsonl before the
tool goes on or stops (#3091); an approval that cannot be recorded is
refused.

Design: see AZ #1231 (v1 spec, Clio session comment for full reasoning).
Reference: GitHub Settings → Danger Zone (type repo name to confirm).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from assemblyzero.core import alert

# One append-only log of both outcomes, "approved" and "refused" (#3091). The
# name predates approvals being recorded and is kept so its readers still find it.
GATE_REFUSAL_LOG = Path.home() / ".cache" / "classic-pat-tools" / "gate-refusals.jsonl"
GATE_PHRASE_PREFIX = "approve forbidden"
GOT_LOG_TRUNCATE = 80
EXIT_REFUSED = 2


def gate_phrase(operation: str, target: str) -> str:
    """The exact phrase the operator must type to confirm `operation` on `target`."""
    return f"{GATE_PHRASE_PREFIX} {operation} for {target}"


def _record_outcome(outcome: str, operation: str, target: str, expected: str, got: str) -> None:
    """Append one gate record, either outcome, to GATE_REFUSAL_LOG (#3091).

    An OSError on the log refuses the operation: an approval with no audit
    record does not go ahead, and a refusal still exits 2, not a traceback.
    """
    record = {
        "ts": time.time(),
        "outcome": outcome,
        "operation": operation,
        "target": target,
        "expected": expected,
        "got": got,
    }
    try:
        GATE_REFUSAL_LOG.parent.mkdir(parents=True, exist_ok=True)
        with GATE_REFUSAL_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
    except OSError as exc:
        cause = f"cannot write gate log {GATE_REFUSAL_LOG}: {exc}"
        print(f"ERROR: {cause}", file=sys.stderr)
        print("ERROR: Confirmation failed; aborting. No changes made.", file=sys.stderr)
        alert.alert_operator(
            what=f"typed-confirmation gate failed recording the {outcome} outcome for {operation}",
            where="tools/_gate.py:require_confirmation",
            cause=cause,
            consequence="aborted with exit 2; no changes made",
        )
        sys.exit(EXIT_REFUSED)


def require_confirmation(operation: str, target: str, *, stream=None) -> None:
    """Prompt for the gate phrase and record the outcome. Return on match; sys.exit(2) otherwise.

    Args:
        operation: imperative-hyphenated op token (e.g., "rewrite-history",
            "delete-protection", "force-push"). Comes from a module-level
            constant in the calling tool, not free-form operator input.
        target: the repository or resource the operation acts on
            (e.g., "martymcenroe/AssemblyZero" or "fleet").
        stream: optional input source for testing (defaults to stdin via input()).

    Every outcome first appends a JSONL record to GATE_REFUSAL_LOG with ts,
    outcome ("approved" or "refused"), operation, target, expected phrase,
    and got (truncated to GOT_LOG_TRUNCATE chars) (#3091).

    Behavior on approval: the record is written, then "Confirmed.
    Proceeding." is printed and the function returns. If the record cannot
    be written, the approval is refused: ERROR on stderr, one alert,
    sys.exit(EXIT_REFUSED).

    Behavior on refusal (wrong phrase or EOF):
        - Print a clear error to stderr.
        - sys.exit(EXIT_REFUSED) — does not return.
    """
    expected = gate_phrase(operation, target)

    print()
    print("=" * 70)
    print(f"DANGER: about to perform '{operation}' on '{target}'")
    print("This tool's source contains a command from the CLAUDE.md banned list.")
    print()
    print("Type the following EXACTLY to confirm (no abbreviations, no extra whitespace):")
    print(f"  {expected}")
    print()

    eof = False
    try:
        if stream is None:
            got = input("> ").rstrip("\r\n")
        else:
            line = stream.readline()
            if not line:
                raise EOFError
            got = line.rstrip("\r\n")
    except EOFError:
        eof = True
        got = ""

    approved = not eof and got == expected
    got_truncated = got[:GOT_LOG_TRUNCATE] + ("..." if len(got) > GOT_LOG_TRUNCATE else "")
    _record_outcome("approved" if approved else "refused", operation, target, expected, got_truncated)

    if approved:
        print("Confirmed. Proceeding.")
        return

    if eof:
        cause = f"EOF on stdin before confirmation phrase for '{operation}' on '{target}'"
        print(
            f"ERROR: Confirmation failed ({cause}; expected '{expected}').",
            file=sys.stderr,
        )
    else:
        cause = f"gate phrase mismatch (expected '{expected}', got '{got_truncated}')"
        print(
            f"ERROR: Confirmation failed (expected '{expected}', got '{got_truncated}').",
            file=sys.stderr,
        )
    print("Aborting. No changes made.", file=sys.stderr)
    try:
        alert.alert_operator(
            what=f"typed-confirmation gate refused '{operation}' on '{target}'",
            where="tools/_gate.py:require_confirmation",
            cause=cause,
            consequence="aborted with exit 2; no changes made",
        )
    except alert.AlertDeliveryError as exc:
        # alert_operator already named the undelivered step on stderr and
        # wrote its log record before raising. The refusal itself holds, so
        # it ends with the refusal code, not a traceback (#5093).
        print(
            f"ERROR: the refusal alert was NOT DELIVERED in full ({exc}); "
            f"the refusal still holds, exiting {EXIT_REFUSED}.",
            file=sys.stderr,
        )
        sys.exit(EXIT_REFUSED)
    sys.exit(EXIT_REFUSED)


def print_gate_phrase(operation: str, target: str) -> None:
    """For `--gate-print-only` support: print the expected phrase and return.

    Tools that accept `--gate-print-only` should call this and exit 0 without
    invoking require_confirmation(). Useful for runbook documentation.
    """
    print(gate_phrase(operation, target))
