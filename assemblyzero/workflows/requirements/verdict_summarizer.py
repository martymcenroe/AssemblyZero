"""Verdict summarization for bounded feedback windows.

Issue #497: Bounded Verdict History in LLD Revision Loop

Summarizes prior verdicts into structured one-line summaries with
persistence tracking. Supports both JSON (#494) and text verdict formats.
"""

import json
import logging
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Optional

from assemblyzero.core.verdict_schema import VERDICT_SCHEMA

logger = logging.getLogger(__name__)

#: Blocking-issue text field defined by ``VERDICT_SCHEMA`` (#4258).
_BLOCKING_ITEM_PROPS = (
    VERDICT_SCHEMA["properties"]["blocking_issues"]["items"]["properties"]
)
BLOCKING_ISSUE_TEXT_FIELD = "issue"
if BLOCKING_ISSUE_TEXT_FIELD not in _BLOCKING_ITEM_PROPS:  # pragma: no cover
    raise RuntimeError(
        f"VERDICT_SCHEMA blocking_issues item properties missing "
        f"{BLOCKING_ISSUE_TEXT_FIELD!r}: {sorted(_BLOCKING_ITEM_PROPS)}"
    )


@dataclass
class VerdictSummary:
    """Compressed representation of a single prior verdict."""

    iteration: int
    verdict: str
    issue_count: int
    persisting_issues: list[str]
    new_issues: list[str]


def extract_blocking_issues(verdict_text: str) -> list[str]:
    """Extract blocking issue descriptions from a verdict string.

    Auto-detects format:
    - JSON format (#494): parses ``blocking_issues`` array from JSON
    - Text format (current): regex extracts lines matching ``[BLOCKING]``
      or ``**BLOCKING**`` patterns

    A JSON verdict is read strictly (#3585, #4258): text that starts with ``{``
    and is not JSON, a JSON verdict with no ``blocking_issues`` list, and an
    issue item with no non-empty ``issue`` text (the field declared by
    ``VERDICT_SCHEMA``) each raise ValueError naming the problem. They used to
    fall back to reading the JSON as prose, or to "0 issues".

    Args:
        verdict_text: Raw verdict string (text or JSON format).

    Returns:
        List of blocking issue description strings. Empty list if no issues
        found or if verdict_text is empty/None.
    """
    if not verdict_text or not verdict_text.strip():
        return []

    stripped = verdict_text.strip()

    # Attempt JSON parsing first
    if stripped.startswith("{"):
        data = _load_json_verdict(stripped)
        if not isinstance(data, dict) or "blocking_issues" not in data:
            raise ValueError(
                f"the JSON verdict carries no 'blocking_issues' key: {stripped[:200]!r}"
            )
        issues = data["blocking_issues"]
        if not isinstance(issues, list):
            raise ValueError(
                f"the JSON verdict's 'blocking_issues' is not a list (it is "
                f"{type(issues).__name__}): {stripped[:200]!r}"
            )
        descriptions = []
        for index, item in enumerate(issues):
            if not isinstance(item, dict) or BLOCKING_ISSUE_TEXT_FIELD not in item:
                raise ValueError(
                    f"the JSON verdict's blocking_issues item {index} has no "
                    f"{BLOCKING_ISSUE_TEXT_FIELD!r}: {item!r}"
                )
            text = item[BLOCKING_ISSUE_TEXT_FIELD]
            if not isinstance(text, str) or not text.strip():
                raise ValueError(
                    f"the JSON verdict's blocking_issues item {index} has empty "
                    f"or non-string {BLOCKING_ISSUE_TEXT_FIELD!r}: {item!r}"
                )
            descriptions.append(text)
        return descriptions

    # Text format extraction
    # Match patterns like:
    #   - **[BLOCKING]** Description here
    #   - **BLOCKING** Description here
    #   - [BLOCKING] Description here
    pattern = r"-\s*\*{0,2}\[?BLOCKING\]?\*{0,2}\s+(.+)"
    matches = re.findall(pattern, stripped)
    return [m.strip() for m in matches]


def _load_json_verdict(text: str):
    """Parse a verdict that starts with ``{``, or raise naming it (#3585)."""
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        logger.error(
            "a verdict in the history starts with '{' and is not valid JSON: %s; "
            "it begins %r", exc, text[:200],
        )
        raise ValueError(
            f"the verdict starts with '{{' and is not valid JSON ({exc}); it "
            f"begins {text[:200]!r}"
        ) from exc


def _verdict_line_status(text: str) -> str:
    """The status an explicit ``Verdict:`` line states, or "" when none does.

    Reads ``Verdict: BLOCKED``, ``## Verdict: APPROVED``, ``**Verdict:**
    APPROVED`` and ``Verdict: [x] APPROVED``: markdown emphasis, heading marks
    and a ticked box are dropped, and the first word after the colon decides.
    """
    for line in text.splitlines():
        cleaned = line.replace("*", "").replace("#", "").strip()
        if not cleaned.lower().startswith("verdict"):
            continue
        rest = cleaned[len("verdict"):].lstrip()
        if not rest.startswith(":"):
            continue
        words = rest[1:].upper().replace("[X]", " ").split()
        if words and words[0].strip(".,;:!") in ("APPROVED", "BLOCKED"):
            return words[0].strip(".,;:!")
    return ""


def _extract_verdict_status(verdict_text: str) -> str:
    """Extract the verdict status string from a verdict.

    #3585: the status comes from the JSON ``verdict`` field, or from an
    explicit verdict line. Any "APPROVED" in the text used to decide it, so
    "NOT APPROVED" read as APPROVED. A JSON verdict that does not parse raises.

    UNKNOWN is an answer, not a failure: the review node stores actionable
    feedback in the history (#506), usually a bullet list with no verdict
    line, and UNKNOWN is what such an entry says about its status.

    Args:
        verdict_text: Raw verdict text.

    Returns:
        One of "BLOCKED", "APPROVED", or "UNKNOWN".
    """
    if not verdict_text or not verdict_text.strip():
        return "UNKNOWN"

    stripped = verdict_text.strip()

    if stripped.startswith("{"):
        data = _load_json_verdict(stripped)
        if isinstance(data, dict) and "verdict" in data:
            verdict_val = str(data["verdict"]).upper()
            if verdict_val in ("BLOCKED", "APPROVED"):
                return verdict_val
            return "UNKNOWN"

    return _verdict_line_status(stripped) or "UNKNOWN"


def identify_persisting_issues(
    current_issues: list[str],
    prior_issues: list[str],
    similarity_threshold: float = 0.8,
) -> tuple[list[str], list[str]]:
    """Classify current issues as persisting or new relative to prior iteration.

    Uses normalized string comparison (lowered, stripped, punctuation-removed)
    to detect when the same issue reappears across iterations.

    Args:
        current_issues: Issues from the current verdict.
        prior_issues: Issues from the immediately preceding verdict.
        similarity_threshold: Minimum ratio for SequenceMatcher to consider
            two issue strings as "the same issue". Default 0.8.

    Returns:
        Tuple of (persisting_issues, new_issues).
    """
    if not current_issues:
        return [], []
    if not prior_issues:
        return [], list(current_issues)

    def _normalize(text: str) -> str:
        """Lowercase, strip, remove punctuation for comparison."""
        cleaned = re.sub(r"[^\w\s]", "", text.lower().strip())
        return cleaned

    persisting: list[str] = []
    new: list[str] = []

    normalized_prior = [_normalize(p) for p in prior_issues]

    for issue in current_issues:
        norm_current = _normalize(issue)
        is_persisting = False
        for norm_prior in normalized_prior:
            ratio = SequenceMatcher(None, norm_current, norm_prior).ratio()
            if ratio >= similarity_threshold:
                is_persisting = True
                break
        if is_persisting:
            persisting.append(issue)
        else:
            new.append(issue)

    return persisting, new


def summarize_verdict(
    verdict_text: str,
    iteration: int,
    prior_issues: Optional[list[str]] = None,
) -> VerdictSummary:
    """Produce a structured summary of a single verdict.

    Args:
        verdict_text: Raw verdict string.
        iteration: 1-based iteration number.
        prior_issues: Blocking issues from the previous iteration
            (for persistence detection). None for iteration 1 (no prior).

    Returns:
        VerdictSummary dataclass.
    """
    verdict_status = _extract_verdict_status(verdict_text)
    current_issues = extract_blocking_issues(verdict_text)
    issue_count = len(current_issues)

    if prior_issues is not None:
        persisting, new = identify_persisting_issues(current_issues, prior_issues)
    else:
        persisting = []
        new = list(current_issues)

    return VerdictSummary(
        iteration=iteration,
        verdict=verdict_status,
        issue_count=issue_count,
        persisting_issues=persisting,
        new_issues=new,
    )


def format_summary_line(summary: VerdictSummary) -> str:
    """Render a VerdictSummary as a single human-readable markdown line.

    Format:
        - Iteration {N}: {VERDICT} — {count} issues ({M} persists: "desc1", "desc2"; {K} new)

    Args:
        summary: VerdictSummary to format.

    Returns:
        Single markdown line string.
    """
    persist_count = len(summary.persisting_issues)
    new_count = len(summary.new_issues)

    if persist_count > 0:
        persist_descs = ", ".join(f'"{desc}"' for desc in summary.persisting_issues)
        persist_part = f"{persist_count} persists: {persist_descs}"
    else:
        persist_part = "0 persists"

    return (
        f"- Iteration {summary.iteration}: {summary.verdict} — "
        f"{summary.issue_count} issues ({persist_part}; {new_count} new)"
    )