"""Mechanical LLD validation node.

Issue #277: Add mechanical validation to catch path errors and section
inconsistencies before Gemini review.

Issue #306: Add title issue number validation to detect mismatches before
human or Gemini review.

Issue #312: Add pattern detection for function references vs approach mitigations
to reduce false positive warnings.

Issue #322: Add explicit check for invalid/missing repo_root, returning blocking
error instead of silent skip.

Issue #334: Normalize change types with parenthetical suffixes (e.g., "Add (Directory)")
and save validation errors to lineage for audit trail.

Issue #600: Integrate AST-based import sentinel to catch missing imports in
existing Python files referenced by the LLD before Gemini review.

#3585 (ADR 0236, standard 0034): a check that cannot run is a failure. A title
the issue-number check cannot read blocks the draft; a git probe of the base
that cannot answer raises ``GitOperationError``; a similar-file search or an
AST sentinel that crashes raises naming the file; a lineage record or a
telemetry record that cannot be written stops the run.

This node validates LLD content deterministically without LLM calls:
- Mandatory sections exist (2.1, 11, 12)
- File paths are valid (Modify/Delete exist, Add parents exist)
- No placeholder prefixes (src/, lib/, app/) unless they exist
- Definition of Done matches Files Changed
- Risk mitigations trace to functions (warning only, with smart filtering)
- LLD title issue number matches workflow issue number
- Target repo validation (None, empty, non-existent paths are blocking errors)
- Change type normalization (handles parenthetical suffixes like "Add (Directory)")
- AST-based import sentinel on existing Python files (findings warn; a crash raises)
- A requirement naming a concept the target builds at runtime has a file that
  builds or declares it in Section 2.1 (#4537; the homes come from N0b's
  ``runtime_homes``)
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Dict

from assemblyzero.core import alert
from assemblyzero.core.seats import resolve
from assemblyzero.utils.ast_sentinel import analyze_file as ast_analyze_file
from assemblyzero.workflows.requirements.runtime_homes import unlanded_requirements
from assemblyzero.workflows.requirements.state import lineage_dir, lineage_draft_number

logger = logging.getLogger(__name__)

# =============================================================================
# Data Structures
# =============================================================================


class ValidationSeverity(Enum):
    """Severity level for validation issues."""

    ERROR = "error"  # Blocks workflow
    WARNING = "warning"  # Logged but does not block


@dataclass
class ValidationError:
    """A validation issue found in the LLD."""

    severity: ValidationSeverity
    section: str
    message: str
    file_path: str | None = None


# =============================================================================
# Constants
# =============================================================================

# Section headers that must be present
# Note: 2.1 is h3 (###), but 11 and 12 are h2 (##) in the LLD template
MANDATORY_SECTIONS = ["### 2.1", "## 11", "## 12"]

# Common placeholder prefixes that often indicate hallucinated paths
PLACEHOLDER_PREFIXES = ["src", "lib", "app"]

# #2208: words a pass criterion uses when it defers a value rather than
# carrying one. Matched case-insensitively as substrings, so "as specified"
# also catches "exactly as specified".
PLACEHOLDER_CRITERION_WORDS = (
    "correct",
    "appropriate",
    "expected value",
    "proper",
    "as specified",
    "per the design doc",
    "per the aesthetic doc",
    "per the spec",
    "per spec",
    "matching the",
    "as documented",
    "as defined in",
    "defined in the",
)

# Stopwords to filter from keyword extraction
STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for",
    "of", "with", "by", "from", "as", "is", "was", "are", "were", "been",
    "be", "have", "has", "had", "do", "does", "did", "will", "would",
    "could", "should", "may", "might", "must", "shall", "can", "need",
    "this", "that", "these", "those", "it", "its", "if", "when", "where",
    "how", "what", "which", "who", "whom", "why", "all", "each", "every",
    "both", "few", "more", "most", "other", "some", "such", "no", "not",
    "only", "same", "so", "than", "too", "very", "just", "also", "any",
}

# Issue #312: Patterns for detecting explicit function references
# Examples:
# - `function_name` (backticks around identifier)
# - function_name() (parentheses after identifier)
# - "in function_name" or "via function_name"
FUNCTION_REFERENCE_PATTERNS = [
    re.compile(r'`([a-zA-Z_][a-zA-Z0-9_]*)`', re.IGNORECASE),  # `func_name`
    re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*\(\)', re.IGNORECASE),  # func_name()
    re.compile(r'\bin\s+([a-zA-Z_][a-zA-Z0-9_]*)\b', re.IGNORECASE),  # in func_name
    re.compile(r'\bvia\s+([a-zA-Z_][a-zA-Z0-9_]*)\b', re.IGNORECASE),  # via func_name
]

# Issue #312: Patterns for detecting approach-style mitigations
# Examples:
# - O(n), O(1), O(log n) (algorithmic complexity)
# - UTF-8, encoding, codec (encoding practices)
# - opt-in, default unchanged, explicitly (configuration practices)
APPROACH_MITIGATION_PATTERNS = [
    re.compile(r'O\([^)]+\)', re.IGNORECASE),  # O(n), O(1), O(log n)
    re.compile(r'\b(UTF-8|encoding|codec)\b', re.IGNORECASE),  # Encoding references
    re.compile(r'\b(opt-in|default\s+unchanged|explicitly)\b', re.IGNORECASE),  # Practices
]

# Issue #306: Pattern for extracting issue number from LLD title
# Supports: hyphen (-), en-dash (–), em-dash (—)
# Handles leading zeros: # 099 - Feature or # 99 - Feature
#
# #2234: the drafter renders the template's `{IssueID}` slot as "Issue #7", not
# as a bare "7", so every healthy draft of run-issue7-234943 was titled
# "# Issue #7 - Feature: ..." and warned "Could not extract issue number from
# title" — with the number sitting at the fourth character. The optional
# "Issue" word and "#" sigil below are what the drafter actually emits; the
# digits, the separator and the leading-zero handling are unchanged.
TITLE_ISSUE_NUMBER_PATTERN = re.compile(
    # Matches "# 0099 -", "# 99 –", "# 99 —", "# Issue #7 -", "# issue 7 -"
    r'^#\s+(?:[Ii]ssue\s+)?#?\s*0*(\d+)\s+[-–—]',
    re.MULTILINE
)


# =============================================================================
# Issue #334: Change Type Normalization Functions
# =============================================================================


def normalize_change_type(raw_change_type: str) -> tuple[str, bool]:
    """Normalize change types with parenthetical suffixes.
    
    Issue #334: Handles change types like "Add (Directory)" by extracting
    the base type and setting an is_directory flag.
    
    Args:
        raw_change_type: Raw change type string (e.g., "Add (Directory)", "Modify")
        
    Returns:
        Tuple of (normalized_type, is_directory)
        e.g., "Add (Directory)" -> ("add", True)
             "Modify" -> ("modify", False)
    """
    if not raw_change_type:
        return ("", False)
    
    # Strip whitespace
    cleaned = raw_change_type.strip()
    
    # Check for parenthetical suffix
    is_directory = False
    if "(" in cleaned:
        # Split on opening parenthesis
        parts = cleaned.split("(", 1)
        base_type = parts[0].strip()
        
        # Check if the parenthetical contains "directory"
        if len(parts) > 1:
            parenthetical = parts[1].lower()
            is_directory = "directory" in parenthetical
    else:
        base_type = cleaned
    
    # Normalize to lowercase
    normalized_type = base_type.lower().strip()
    
    return (normalized_type, is_directory)


def save_validation_errors_to_lineage(
    errors: list[str],
    lineage_path: Path,
    draft_number: int
) -> Path:
    """Save validation errors to lineage folder for audit trail.
    
    Issue #334: Creates a markdown file in the lineage folder documenting
    all validation errors for a specific draft iteration.
    
    Args:
        errors: List of validation error messages
        lineage_path: Path to the lineage folder
        draft_number: The draft iteration number
        
    Returns:
        Path to the saved error file
    """
    # Sanitize draft number to prevent path traversal
    safe_draft_number = abs(int(draft_number))
    
    # Create lineage directory if it doesn't exist
    lineage_path = Path(lineage_path).resolve()
    lineage_path.mkdir(parents=True, exist_ok=True)
    
    # Create error file path
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    error_filename = f"validation-errors-draft{safe_draft_number:03d}-{timestamp}.md"
    error_file_path = lineage_path / error_filename
    
    # Build markdown content
    content_lines = [
        f"# Validation Errors - Draft {safe_draft_number}",
        "",
        f"**Generated:** {datetime.now().isoformat()}",
        f"**Draft Number:** {safe_draft_number}",
        f"**Error Count:** {len(errors)}",
        "",
        "## Errors",
        "",
    ]
    
    for i, error in enumerate(errors, 1):
        # Escape special characters to prevent log injection
        escaped_error = error.replace("<", "&lt;").replace(">", "&gt;")
        content_lines.append(f"{i}. {escaped_error}")
    
    content_lines.append("")
    
    # Write to file
    error_file_path.write_text("\n".join(content_lines), encoding="utf-8")
    
    logger.info(f"Saved validation errors to: {error_file_path}")
    
    return error_file_path


def validate_directory_creation_order(
    changes: list[dict]
) -> list[str]:
    """Validate that directory entries appear before files that depend on them.
    
    Issue #334: Checks that when a directory is declared with "Add (Directory)",
    any files within that directory can use it as a valid parent.
    
    Args:
        changes: List of FileChange dicts with path, change_type, and is_directory
        
    Returns:
        List of error messages if validation fails
    """
    errors = []
    
    # Track directories that will be created
    directories_to_create: set[str] = set()
    
    # First pass: collect all directories that will be created
    for change in changes:
        if change.get("is_directory", False) and change.get("change_type", "").lower() == "add":
            path = change.get("path", "").replace("\\", "/").rstrip("/")
            directories_to_create.add(path)
    
    # Second pass: check file order (files should come after their parent directories)
    seen_directories: set[str] = set()
    
    for change in changes:
        path = change.get("path", "").replace("\\", "/")
        is_directory = change.get("is_directory", False)
        change_type = change.get("change_type", "").lower()
        
        if is_directory and change_type == "add":
            seen_directories.add(path.rstrip("/"))
        elif change_type == "add" and not is_directory:
            # Check if parent directory is in directories_to_create but not yet seen
            parent = str(Path(path).parent).replace("\\", "/")
            
            if parent in directories_to_create and parent not in seen_directories:
                errors.append(
                    f"File '{path}' depends on directory '{parent}' which appears later in the table. "
                    "Reorder entries so directories come before their contents."
                )
    
    return errors


def print_validation_errors(
    errors: list[str],
    max_display: int = 5
) -> None:
    """Print validation errors to console with truncation for readability.
    
    Issue #334: Provides user-visible feedback about validation failures
    with reasonable truncation for large error lists.
    
    Args:
        errors: List of validation error messages
        max_display: Maximum number of errors to display before truncation
    """
    if not errors:
        return
    
    print("\n[ERROR] MECHANICAL VALIDATION FAILED:")
    print("=" * 50)
    
    # Display up to max_display errors
    displayed = errors[:max_display]
    for i, error in enumerate(displayed, 1):
        # Escape special characters for safe console output
        safe_error = error.replace("<", "&lt;").replace(">", "&gt;")
        print(f"  {i}. {safe_error}")
    
    # Show count of remaining errors
    remaining = len(errors) - max_display
    if remaining > 0:
        print(f"\n  ... and {remaining} more error(s)")
    
    print("=" * 50)
    print()


# =============================================================================
# Issue #322: Repo Root Validation Functions
# =============================================================================


def validate_repo_root(repo_root: Path | None) -> tuple[bool, str | None]:
    """Validate that repo_root is valid and exists.
    
    Issue #322: Explicit check for invalid/missing repo_root.
    
    Returns:
        tuple of (is_valid, error_message)
        - (True, None) if valid
        - (False, error_message) if invalid
    """
    # Check for None
    if repo_root is None:
        return (False, "Cannot validate file paths: target_repo not specified")
    
    # Check for empty string (Path("") becomes "." in pathlib - current directory)
    repo_str = str(repo_root)
    if not repo_str or repo_str.strip() == "" or repo_str == ".":
        return (False, "Cannot validate file paths: target_repo not specified (empty value)")
    
    # Check if path exists on filesystem
    if not repo_root.exists():
        return (False, f"Cannot validate file paths: target_repo '{repo_root}' does not exist")
    
    return (True, None)


def validate_file_paths_with_repo_check(
    files: list[dict],
    repo_root: Path | None,
    base_branch: str = "",
) -> tuple[list[ValidationError], bool]:
    """Validate file paths against repo, with explicit repo validation.
    
    Issue #322: Explicit check for invalid/missing repo_root before path validation.
    Issue #334: Supports is_directory flag for directory entries.
    
    Returns:
        tuple of (errors, was_validated)
        - errors: List of validation errors (may include blocking repo error)
        - was_validated: Whether path validation actually ran
    """
    errors: list[ValidationError] = []
    
    # First validate repo_root
    is_valid, error_message = validate_repo_root(repo_root)
    
    if not is_valid:
        errors.append(
            ValidationError(
                severity=ValidationSeverity.ERROR,
                section="2.1",
                message=error_message,
            )
        )
        return (errors, False)
    
    # repo_root is valid, proceed with file path validation
    path_errors = validate_file_paths(files, repo_root, base_branch)
    errors.extend(path_errors)
    
    return (errors, True)


# =============================================================================
# Issue #312: Pattern Detection Functions
# =============================================================================


def contains_explicit_function_reference(mitigation_text: str) -> tuple[bool, list[str]]:
    """Check if mitigation contains explicit function reference syntax.
    
    Returns tuple of (has_reference, matched_references).
    True if text contains backticks around identifier or parentheses after identifier.
    
    Note: Returns the actual matched references for prioritization logic.
    
    Args:
        mitigation_text: The mitigation text to check.
        
    Returns:
        Tuple of (has_reference, list of matched function names).
    """
    matched_functions = []
    
    for pattern in FUNCTION_REFERENCE_PATTERNS:
        matches = pattern.findall(mitigation_text)
        matched_functions.extend(matches)
    
    return (len(matched_functions) > 0, matched_functions)


def is_approach_mitigation(mitigation_text: str) -> tuple[bool, list[str]]:
    """Check if mitigation describes an approach rather than function.
    
    Returns tuple of (is_approach, matched_patterns).
    True if text describes algorithmic complexity, encoding practices,
    configuration flags, or other coding practices.
    
    Args:
        mitigation_text: The mitigation text to check.
        
    Returns:
        Tuple of (is_approach, list of matched pattern descriptions).
    """
    matched_patterns = []
    
    for pattern in APPROACH_MITIGATION_PATTERNS:
        if pattern.search(mitigation_text):
            matched_patterns.append(pattern.pattern)
    
    return (len(matched_patterns) > 0, matched_patterns)


def should_warn_missing_function(
    mitigation_text: str,
    matched_functions: list[str],
) -> bool:
    """Determine if missing function match warrants a warning.
    
    Logic (addressing G3 mixed content issue):
    1. If mitigation contains explicit function reference (backticks/parens):
       - Extract the specific referenced function names
       - If ANY referenced function is NOT in matched_functions, WARN
       - Approach patterns do NOT suppress warnings for explicit references
    2. If mitigation has NO explicit function reference:
       - If it matches approach patterns, SKIP warning
       - Otherwise, SKIP warning (plain description)
    
    This ensures explicit function references ALWAYS trigger warnings if unmatched,
    even when approach patterns are also present (mixed content case).
    
    Args:
        mitigation_text: The mitigation text.
        matched_functions: List of function names found in Section 2.4.
        
    Returns:
        True if a warning should be emitted, False otherwise.
    """
    has_ref, referenced_funcs = contains_explicit_function_reference(mitigation_text)
    
    if has_ref:
        # Explicit function reference present - check if ANY referenced function is missing
        normalized_matched = [f.lower() for f in matched_functions]
        
        for ref_func in referenced_funcs:
            ref_func_lower = ref_func.lower()
            # Check if this referenced function is in the matched list
            found = any(
                ref_func_lower in matched_func or matched_func in ref_func_lower
                for matched_func in normalized_matched
            )
            if not found:
                # At least one explicit reference is unmatched - warn
                return True
        
        # All explicit references matched - no warning
        return False

    # No explicit function reference: approach-style or plain description,
    # don't warn (#2989: the caller logs which; nothing is computed here)
    return False


def log_skipped_mitigation(mitigation_text: str, matched_patterns: list[str]) -> None:
    """Log skipped approach-style mitigation at DEBUG level for traceability.
    
    Called when a mitigation is classified as approach-style and warning is skipped.
    Logs the mitigation text and which patterns matched for debugging purposes.
    
    Args:
        mitigation_text: The mitigation text that was skipped.
        matched_patterns: List of pattern descriptions that matched.
    """
    logger.debug(
        f"Skipped approach-style mitigation: '{mitigation_text[:80]}...' "
        f"(matched patterns: {', '.join(matched_patterns)})"
    )


# =============================================================================
# Issue #306: Title Issue Number Validation
# =============================================================================


def extract_title_issue_number(content: str) -> int | None:
    """Extract issue number from LLD title line.
    
    Handles:
        - Standard format: # 306 - Feature: Title
        - Drafter format: # Issue #306 - Feature: Title (#2234)
        - Leading zeros: # 099 - Feature: Title
        - Various dashes: hyphen (-), en-dash (–), em-dash (—)
        
    Args:
        content: Full LLD markdown content
        
    Returns:
        Extracted issue number as int, or None when the title carries none.
        The number is group 1, which is digits only, so ``int`` cannot fail:
        #3585 removed a handler that implied it could.
    """
    match = TITLE_ISSUE_NUMBER_PATTERN.search(content)
    if not match:
        return None
    # Group 1 is the number without leading zeros
    return int(match.group(1))


def validate_title_issue_number(content: str, issue_number: int) -> list[ValidationError]:
    """Verify the LLD title contains the correct issue number.

    A title the check cannot read (no H1, or no number in it) is an ERROR
    (#3585): it used to be a WARNING, so a draft whose issue could not be
    checked passed N1.5 as if it had been, and the drafter was never told.

    Args:
        content: Full LLD markdown content
        issue_number: Expected issue number from workflow context

    Returns:
        List of ValidationError dicts. Empty if valid.
    """
    errors = []

    # Check if H1 heading exists
    h1_match = re.search(r'^#\s+', content, re.MULTILINE)
    if not h1_match:
        errors.append(
            ValidationError(
                severity=ValidationSeverity.ERROR,
                section="Title",
                message=(
                    f"No H1 title found in LLD, so its issue number cannot be "
                    f"checked; the first line must be '# {issue_number} - "
                    f"Feature: <title>'"
                ),
            )
        )
        return errors

    # Extract issue number from title
    extracted_number = extract_title_issue_number(content)

    if extracted_number is None:
        errors.append(
            ValidationError(
                severity=ValidationSeverity.ERROR,
                section="Title",
                message=(
                    f"Could not extract issue number from title, so it cannot "
                    f"be checked against issue {issue_number}; the title must "
                    f"read '# {issue_number} - Feature: <title>'"
                ),
            )
        )
        return errors
    
    # Compare extracted number with expected number
    if extracted_number != issue_number:
        errors.append(
            ValidationError(
                severity=ValidationSeverity.ERROR,
                section="Title",
                message=f"Title issue number ({extracted_number}) doesn't match workflow issue ({issue_number})",
            )
        )
    
    return errors


# =============================================================================
# Validation Functions
# =============================================================================


def validate_test_plan_pass_criteria(lld_content: str) -> list[ValidationError]:
    """Reject pass criteria that defer a value instead of carrying it (#2208).

    The spec stage is drafted from the LLD, not from the design docs. A pass
    criterion reading "needles show correct width/color" or "colors per the
    aesthetic doc" hands the spec writer nothing to assert, so the only test
    it can produce is one that verifies nothing --
    ``assert isinstance(img, Image.Image)`` -- which the spec reviewer then
    rejects for assertion traceability, round after round, to the cap.

    That deadlock cost seven spec-stage halts on one issue across
    2026-08-10/11, 6-12 minutes each, while the values sat in a design doc
    the test writer never read. The defect was visible in the LLD's own text
    at draft time, which is why it belongs here: this fails during the lld
    stage, before any spec tokens are spent, and names the row to fix.

    A criterion may cite the binding doc -- it must also carry the value.
    ``needle pixels classify as candy-apple #F73923 (aesthetic doc)`` passes;
    ``needle color per the aesthetic doc`` does not.
    """
    errors: list[ValidationError] = []
    section = _extract_test_plan_section(lld_content)
    if not section:
        return errors

    for row_id, criterion in _iter_pass_criteria(section):
        lowered = criterion.lower()
        hits = [w for w in PLACEHOLDER_CRITERION_WORDS if w in lowered]
        if hits and not _carries_a_literal(criterion):
            errors.append(
                ValidationError(
                    severity=ValidationSeverity.ERROR,
                    section="10 Test Plan",
                    message=(
                        f"Critical: test {row_id}'s pass criterion says "
                        f"{hits[0]!r} but carries no value -- quote the "
                        f"literal it asserts (a number, a hex colour, a "
                        f"backticked symbol), citing the binding doc if you "
                        f"like: {criterion[:80]!r}"
                    ),
                )
            )
    return errors


def _extract_test_plan_section(lld_content: str) -> str:
    """The Test Plan section's body, or "" when the LLD has none.

    Matched on heading text rather than number, so renumbering the template
    cannot silently disable the check.
    """
    out: list[str] = []
    inside = False
    for line in (lld_content or "").splitlines():
        if line.startswith("#"):
            heading = line.lstrip("#").strip().lower()
            if "test plan" in heading:
                inside = True
                continue
            if inside:
                # Deeper subsections stay inside; a new top-level section ends it.
                depth = len(line) - len(line.lstrip("#"))
                if depth <= 2:
                    inside = False
        elif inside:
            out.append(line)
    return "\n".join(out)


def _iter_pass_criteria(section: str):
    """Yield (row id, final cell) for each data row of the test table.

    The pass criterion is the last column by template convention. Header and
    separator rows are skipped; a row with fewer than three cells is not a
    test row.
    """
    for line in section.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 3:
            continue
        if set("".join(cells)) <= set("-: "):        # separator row
            continue
        if cells[0].lower() in {"id", "test", "#"}:  # header row
            continue
        yield cells[0] or "?", cells[-1]


def _carries_a_literal(text: str) -> bool:
    """True when a criterion carries something a test can assert against.

    Deliberately generous -- a backticked symbol, a quoted string, or any
    digit counts. This catches criteria with NO value at all; it does not
    adjudicate whether the value is the right one. A narrower rule would
    fire on good rows and teach drafters to pad, which is worse than the
    defect (the fleet's no-false-alarms rule).
    """
    if "`" in text or '"' in text or "'" in text:
        return True
    return any(ch.isdigit() for ch in text)


#: #2563: numeric tokens inside an extracted literal ("0.12 R" -> "0.12").
_NUMERIC_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?")


def _number_survives(token: str, lld_content: str) -> bool:
    """The numeric token appears in the LLD as its own number.

    Boundary-guarded so "12" never matches inside "0.12" and "0.12" never
    matches inside "0.125" -- a conservation check that can be satisfied by
    a coincidental substring is not a check.
    """
    return re.search(
        rf"(?<![\d.]){re.escape(token)}(?!\d)", lld_content
    ) is not None


def validate_assertion_literal_conservation(
    issue_body: str, lld_content: str
) -> list[ValidationError]:
    """Reject a derivation that shed a source row's literals (#2563).

    The #331 issue's S6 row states its mirror-band check with a ruled
    sampling window ("sampled ONLY at horizontal offsets 0.12 R-0.25 R
    either side of the vertical axis" -- the #361 ruling), and the generated
    LLD restated the check twice with no window; 0.12 appeared nowhere in
    the document. The spec-stage reviewer then correctly proved the
    requirement set contradictory from the geometry and halted the roll for
    an operator ruling made six days earlier. In a ruling-dense requirement
    the subordinate clause IS the ruling; a derivation that sheds it
    re-opens settled conflicts.

    Mechanics: for each row of each decision table in the SOURCE issue (the
    ruled #332 shape -- an ID column and a binding-value column), every
    literal `extract_literals` finds in the row's cells must survive into
    the LLD -- hex colours verbatim (case-insensitive), numeric literals as
    boundary-guarded numbers anywhere in the document. Absence-phrase
    literals ("renders nothing") are phrasing, not values, and are not
    conserved. A row whose literals were shed is named with exactly what
    went missing, so the revision loop hands the drafter the clause to
    carry rather than a style note.

    An issue with no decision table (most repos, every non-visual issue)
    yields no checks and no errors -- not applicable is not failure.
    """
    from assemblyzero.workflows.implementation_spec.assertion_manifest import (
        _HEX_RE,
        extract_literals,
        is_criteria_table,
    )
    from assemblyzero.workflows.requirements.form_check import parse_tables

    errors: list[ValidationError] = []
    if not issue_body or not lld_content:
        return errors

    lld_lower = lld_content.lower()
    for table in parse_tables(issue_body):
        if not is_criteria_table(table):
            continue
        for row in table.rows:
            if not row:
                continue
            row_id = row[0] or "?"
            source_text = " | ".join(row[1:])
            missing: list[str] = []
            for literal in extract_literals(source_text):
                if _HEX_RE.fullmatch(literal):
                    if literal.lower() not in lld_lower:
                        missing.append(literal)
                    continue
                tokens = _NUMERIC_TOKEN_RE.findall(literal)
                if not tokens:
                    # Absence/identity phrasing ("renders nothing") -- a
                    # legitimate literal for the manifest, but phrasing is
                    # the drafter's to restate; only values are conserved.
                    continue
                if any(
                    not _number_survives(token, lld_content)
                    for token in tokens
                ):
                    missing.append(literal)
            if missing:
                errors.append(
                    ValidationError(
                        severity=ValidationSeverity.ERROR,
                        section="10 Test Plan",
                        message=(
                            f"Critical: source decision-table row {row_id}'s "
                            f"qualifiers were lost in derivation -- "
                            f"{', '.join(repr(m) for m in missing[:6])} "
                            f"appear(s) nowhere in the LLD. Carry the "
                            f"qualifying clause (sampling window, offset, "
                            f"threshold) into the derived requirement and "
                            f"test rows verbatim; the qualifier is the "
                            f"ruling, not commentary (#2563)"
                        ),
                    )
                )
    return errors


def validate_decision_table_survives(
    issue_body: str, lld_content: str
) -> list[ValidationError]:
    """Reject a derivation that destroyed the source's table SHAPE (#2608).

    #2563's sibling, and deliberately a separate check rather than an
    extension of it. That gate conserves LITERALS -- every hex and number
    from a source row must appear somewhere in the LLD -- and it is
    shape-blind by construction. Measured on run-issue331-093613: the
    source's nine-row `| ID | Element | Binding value | Assertion method |`
    table became a seven-item bullet list, the gate fired five criticals for
    genuinely-missing numbers, the drafter repaired by appending bullets
    carrying those numbers, and the gate went green with the table still
    gone. S7 and S9 never returned and every assertion method was lost.

    The downstream cost is precise: `compile_manifest` looks for a criteria
    decision table in the LLD, found none, and reported "not applicable" --
    so the #2533 protection, which exists because drafters invent expected
    values, switched off for the run that most needed it.

    So: when the SOURCE carries a criteria decision table and the derived
    LLD carries none, that is a structure a downstream stage consumes being
    destroyed in derivation. It is an ERROR here, where the revision loop
    can still fix it, rather than a silent abstain three stages later.

    An issue with no criteria table yields no checks -- the ordinary case,
    and not a failure.
    """
    from assemblyzero.workflows.implementation_spec.assertion_manifest import (
        is_criteria_table,
    )
    from assemblyzero.workflows.requirements.form_check import parse_tables

    errors: list[ValidationError] = []
    if not issue_body or not lld_content:
        return errors

    source_tables = [
        table for table in parse_tables(issue_body) if is_criteria_table(table)
    ]
    if not source_tables:
        return errors

    lld_tables = parse_tables(lld_content)
    if any(is_criteria_table(table) for table in lld_tables):
        return errors

    source_ids = [
        (row[0] or "?") for table in source_tables for row in table.rows if row
    ]
    errors.append(
        ValidationError(
            severity=ValidationSeverity.ERROR,
            section="3 Requirements",
            message=(
                f"Critical: the source issue carries a criteria decision "
                f"table ({len(source_ids)} row(s): "
                f"{', '.join(source_ids[:9])}) and the LLD carries none. "
                f"{len(lld_tables)} table(s) were parsed in the LLD and not "
                f"one has an ID column and a binding column. Restating the "
                f"rows as prose or bullets does not satisfy this: the "
                f"assertion-manifest compiler reads the TABLE, and without "
                f"it the #2533 protection silently does not run for this "
                f"roll. Carry the decision table into the LLD as a table, "
                f"one row per source row, keeping the ID and binding-value "
                f"columns (#2608)"
            ),
        )
    )
    return errors


def validate_requirements_land_where_they_run(
    lld_content: str,
    files: list[dict],
    runtime_homes: dict,
) -> list[ValidationError]:
    """A requirement about a runtime concept needs a file that builds it (#4537).

    An approved LLD required "the observation generator MUST set `stale:
    true`" and listed only a new module beside an offline compiler, while the
    target built the observation in one function of a file the plan never
    changed. The homes are N0b's: the concepts the issue names that the
    target declares as types, and the functions that return them. A
    requirement that names one, while Section 2.1 changes no file that
    builds or declares it, is refused, naming the requirement and the file
    that builds it.

    Every requirement is read whatever the homes hold. With none, no
    requirement names a concept the target builds, so none is refused: N0b
    found that answer and said it in its log, and this check reaches the same
    one by reading the requirements, not by skipping them.
    """
    from assemblyzero.core.validation.test_plan_validator import extract_requirements

    return [
        ValidationError(
            severity=ValidationSeverity.ERROR,
            section="3",
            message=message,
        )
        for message in unlanded_requirements(
            list(extract_requirements(lld_content)), files, runtime_homes
        )
    ]


def validate_mandatory_sections(lld_content: str) -> list[ValidationError]:
    """Verify that all mandatory LLD sections exist.

    Args:
        lld_content: The LLD markdown content.

    Returns:
        List of ERRORs for any missing mandatory section.
    """
    errors = []

    for section in MANDATORY_SECTIONS:
        if section not in lld_content:
            # Extract section number for clearer message
            section_num = section.replace("### ", "")
            errors.append(
                ValidationError(
                    severity=ValidationSeverity.ERROR,
                    section=section_num,
                    message=f"Critical: Section {section_num} missing from LLD",
                )
            )

    return errors


_SECTION_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_SECTION_HEADING = re.compile(r"^ {0,3}(#{1,6})([ \t]*)(.*)$")


def _opens_with_number(heading_text: str, number: str) -> bool:
    """True when the heading text starts with ``number`` and not a longer one."""
    if not heading_text.startswith(number):
        return False
    rest = heading_text[len(number):]
    return not rest or not (rest[0].isdigit() or (rest[0] == "." and rest[1:2].isdigit()))


def section_bounds(
    content: str, number: str, min_depth: int
) -> tuple[int, int, int] | None:
    """Locate the section whose heading opens with ``number``.

    Issue #2990: the heading must start its own line, outside a fenced code
    block, at ``min_depth`` hashes or more. The section ends at the next
    heading outside a fence of the same depth or shallower, or at the end of
    the document. A ``###`` in a table cell, in prose or in a code block no
    longer cuts it short, and a ``##`` after a ``###`` section now ends it.

    Returns (heading_start, body_start, body_end) as offsets into ``content``,
    or None when no such heading exists.
    """
    offset = 0
    fence: str | None = None
    depth: int | None = None
    heading_start = body_start = 0
    for line in content.splitlines(keepends=True):
        text = line.rstrip("\r\n")
        fence_match = _SECTION_FENCE.match(text)
        if fence is not None:
            marker = fence_match.group(1) if fence_match else ""
            if marker[:1] == fence[0] and len(marker) >= len(fence):
                fence = None
        elif fence_match:
            fence = fence_match.group(1)
        else:
            heading = _SECTION_HEADING.match(text)
            if heading:
                level = len(heading.group(1))
                if depth is None:
                    if level >= min_depth and _opens_with_number(heading.group(3), number):
                        depth = level
                        heading_start, body_start = offset, offset + len(line)
                elif level <= depth and heading.group(2):
                    return heading_start, body_start, offset
        offset += len(line)
    if depth is None:
        return None
    return heading_start, body_start, len(content)


def _section_body(content: str, number: str, min_depth: int) -> str | None:
    """The body of the section ``section_bounds`` finds, or None."""
    bounds = section_bounds(content, number, min_depth)
    return None if bounds is None else content[bounds[1]:bounds[2]]


def parse_files_changed_table(lld_content: str) -> tuple[list[dict], list[ValidationError]]:
    """Extract file entries from Section 2.1 table.
    
    Issue #334: Now normalizes change types and sets is_directory flag.

    Args:
        lld_content: The LLD markdown content.

    Returns:
        Tuple of (list of file dicts with path/change_type/description/is_directory, parse errors).
    """
    files = []
    errors = []

    # Find Section 2.1 (#2990: bounded by real headings, not a bare ###)
    section_content = _section_body(lld_content, "2.1", 3)

    if section_content is None:
        errors.append(
            ValidationError(
                severity=ValidationSeverity.ERROR,
                section="2.1",
                message="Section 2.1 not found or malformed",
            )
        )
        return files, errors

    # Find markdown table rows (| file | type | description |)
    # Table format: | `path` | Type | Description |
    # Allow for variations: with/without backticks, varying whitespace
    # Issue #334: Updated pattern to capture change types with parenthetical suffixes
    table_pattern = re.compile(
        r"\|\s*`?([^`|]+?)`?\s*\|\s*([^|]+?)\s*\|\s*([^|]*)\s*\|",
        re.MULTILINE,
    )

    matches = list(table_pattern.finditer(section_content))

    # Valid base change types we expect (after normalization)
    valid_change_types = {"add", "modify", "delete", "create", "update", "remove"}

    # Filter out header rows and invalid entries
    data_rows = []
    for match in matches:
        path = match.group(1).strip()
        raw_change_type = match.group(2).strip()

        # Skip header rows - check for common header text
        path_lower = path.lower()
        raw_change_type_lower = raw_change_type.lower()

        if path_lower in ("file", "---", "-") or "---" in path:
            continue
        if raw_change_type_lower in ("change type", "change", "type", "---", "-"):
            continue

        # Issue #334: Normalize the change type
        normalized_type, is_directory = normalize_change_type(raw_change_type)

        # Only accept valid base change types
        if normalized_type not in valid_change_types:
            continue

        # Path must look like a file path (contain / or . ) OR be a directory
        if "/" not in path and "." not in path and "\\" not in path:
            # Allow paths without extensions if marked as directory
            if not is_directory:
                continue

        data_rows.append((match, normalized_type, is_directory))

    if not data_rows:
        errors.append(
            ValidationError(
                severity=ValidationSeverity.ERROR,
                section="2.1",
                message="Section 2.1 table malformed or empty - no file entries found",
            )
        )
        return files, errors

    for match, normalized_type, is_directory in data_rows:
        path = match.group(1).strip()
        description = match.group(3).strip()

        files.append({
            "path": path,
            "change_type": normalized_type.capitalize(),  # Store as "Add", "Modify", etc.
            "description": description,
            "is_directory": is_directory,
        })

    return files, errors


def find_similar_files(filename: str, repo_root: Path, max_results: int = 3) -> list[str]:
    """Find files with similar names in the repository.

    Issue #300: Help drafter fix invalid paths by suggesting alternatives.

    Args:
        filename: The filename to search for (e.g., "new_repo.py").
        repo_root: Path to repository root.
        max_results: Maximum number of suggestions to return.

    Returns:
        List of relative paths to similar files; empty when the search ran
        and found none.

    Raises:
        OSError, ValueError: the search itself failed (#3585). It used to
            skip the directory, so the drafter got a shorter list of
            suggestions and nobody knew why.
    """
    suggestions = []

    # Normalize filename: convert underscores to hyphens and vice versa
    base_name = Path(filename).stem  # e.g., "new_repo"
    extension = Path(filename).suffix  # e.g., ".py"

    # Generate variants to search for
    variants = {
        base_name,
        base_name.replace("_", "-"),  # new_repo -> new-repo-setup
        base_name.replace("-", "_"),  # new-repo-setup -> new_repo
    }

    # Search common code directories (limit depth to avoid slowness)
    search_dirs = ["tools", "assemblyzero", "scripts", "src", "lib", "tests"]

    for search_dir in search_dirs:
        dir_path = repo_root / search_dir
        if not dir_path.exists():
            continue

        # Use glob to find matching files (limit depth)
        for pattern_base in variants:
            pattern = f"**/{pattern_base}{extension}"
            try:
                for match in dir_path.glob(pattern):
                    if match.is_file():
                        rel_path = str(match.relative_to(repo_root)).replace("\\", "/")
                        if rel_path not in suggestions:
                            suggestions.append(rel_path)
                            if len(suggestions) >= max_results:
                                return suggestions
            except (OSError, ValueError) as exc:
                logger.error(
                    "[N1.5] the similar-file search for %s failed in %s "
                    "(pattern %s): %s: %s; mechanical validation stops",
                    filename, dir_path, pattern, type(exc).__name__, exc,
                )
                raise

    return suggestions


def _exists_on_base(repo_root: Path, base_branch: str, path: str) -> bool:
    """Does the integration branch ship this path? (#2056)

    Resolved against origin/<base> -- the local attempt ref is never
    fast-forwarded (#2021), so a bare name would read a stale tree.

    An empty base is an answer: the run declared no integration branch, so
    there is nothing to ask git, and the path is "not on a base".

    ``git ls-tree`` answers on a base that resolves: an entry when the base
    ships the path, nothing when it does not. Any other outcome raises
    ``GitOperationError`` naming the repo, the ref and the path (#3585): git
    that cannot be run, a base that does not resolve, a directory that is not
    a repository. ``git cat-file -e`` used to be asked instead, and every one
    of those read as "the base does not ship this path", which told the
    drafter a correct Modify was wrong.
    """
    if not base_branch:
        return False
    import subprocess as _sp

    from assemblyzero.workflows.requirements.git_operations import GitOperationError

    ref = base_branch if base_branch.startswith("origin/") else f"origin/{base_branch}"
    normalised = path.replace("\\", "/")
    argv = [
        "git", "--literal-pathspecs", "ls-tree", "--full-tree", "-z",
        "--name-only", ref, "--", normalised,
    ]
    subject = f"whether {ref} in {repo_root} ships {normalised}"
    try:
        probe = _sp.run(argv, cwd=str(repo_root), capture_output=True, text=True)
    except OSError as exc:
        raise GitOperationError(
            f"cannot ask {subject}: git could not be run: {type(exc).__name__}: {exc}"
        ) from exc
    if probe.returncode != 0:
        raise GitOperationError(
            f"cannot ask {subject}: git ls-tree rc={probe.returncode}, "
            f"stderr: {probe.stderr.strip() or '(empty)'}"
        )
    return bool(probe.stdout.strip("\0").strip())


def validate_file_paths(
    files: list[dict],
    repo_root: Path,
    base_branch: str = "",
) -> list[ValidationError]:
    """Check that Modify/Delete files exist, Add files are new and have parents.

    Issue #300: Include file path suggestions when files don't exist.
    Issue #334: Track directories that will be created for parent validation.
    Issue #4501: An Add on a path that exists, here or on the base, is refused.
    The spec and implementation stages coerce one to a Modify, so nothing is
    overwritten, but that comes after the wrong document has landed.

    Args:
        files: List of file dicts with path, change_type, and is_directory.
        repo_root: Path to repository root.

    Returns:
        List of ERRORs for invalid paths.
    """
    errors = []
    
    # Issue #334: Track directories that will be created by "Add (Directory)" entries
    directories_to_create: set[str] = set()
    
    # First pass: collect all directories that will be created
    # Issue #388: Also collect parent directories implied by Add file entries
    for file_info in files:
        if file_info.get("change_type") != "Add":
            continue

        if file_info.get("is_directory", False):
            # Explicit directory creation
            dir_path = file_info["path"].replace("\\", "/").rstrip("/")
            directories_to_create.add(dir_path)
            # Also add all parent paths that this directory implies
            parts = dir_path.split("/")
            for i in range(1, len(parts)):
                parent = "/".join(parts[:i])
                if parent:
                    directories_to_create.add(parent)
        else:
            # Issue #388: Add file entries imply their parent directories
            # e.g., "new_package/module.py" implies "new_package/" exists
            parent_path = str(Path(file_info["path"]).parent).replace("\\", "/")
            if parent_path and parent_path != ".":
                directories_to_create.add(parent_path)
                # Also add ancestor directories
                parts = parent_path.split("/")
                for i in range(1, len(parts)):
                    ancestor = "/".join(parts[:i])
                    if ancestor:
                        directories_to_create.add(ancestor)

    for file_info in files:
        path = file_info["path"]
        change_type = file_info["change_type"]
        is_directory = file_info.get("is_directory", False)
        full_path = repo_root / path

        if change_type in ("Modify", "Delete"):
            # #2056: fourth organ of the two-trees disease. The checkout sits
            # on the default branch and mid-arc carries none of the arc, so a
            # CORRECT plan -- Modify a file an earlier phase landed on the
            # integration branch -- was rejected here, while a wrong Add for
            # the same file sailed through. boostgauge #2's LLD stage burned
            # its iterations against this and halted.
            if not full_path.exists() and _exists_on_base(
                repo_root, base_branch, path
            ):
                continue
            if not full_path.exists():
                # Issue #300: Find similar files to suggest
                filename = Path(path).name
                suggestions = find_similar_files(filename, repo_root)

                if suggestions:
                    suggestion_text = ", ".join(f"`{s}`" for s in suggestions)
                    message = (
                        f"File marked {change_type} but does not exist: {path}. "
                        f"Did you mean: {suggestion_text}?"
                    )
                else:
                    message = f"File marked {change_type} but does not exist: {path}"

                errors.append(
                    ValidationError(
                        severity=ValidationSeverity.ERROR,
                        section="2.1",
                        message=message,
                        file_path=path,
                    )
                )
        elif change_type == "Add":
            if full_path.exists() or _exists_on_base(repo_root, base_branch, path):
                remedy = (
                    "Remove the row: only a new directory is listed."
                    if is_directory else "Use Modify."
                )
                errors.append(
                    ValidationError(
                        severity=ValidationSeverity.ERROR,
                        section="2.1",
                        message=f"Marked Add but already exists: {path}. {remedy}",
                        file_path=path,
                    )
                )
                continue
            # Issue #334: For directories, check parent of directory
            # For files, check parent directory exists or will be created
            if is_directory:
                # For directory creation, check parent exists or will be created
                parent_dir = Path(path).parent
                parent_str = str(parent_dir).replace("\\", "/")
                full_parent = repo_root / parent_dir
                
                if parent_str and parent_str != ".":
                    if not full_parent.exists() and parent_str not in directories_to_create:
                        errors.append(
                            ValidationError(
                                severity=ValidationSeverity.ERROR,
                                section="2.1",
                                message=f"Parent directory does not exist for Add directory: {path}",
                                file_path=path,
                            )
                        )
            else:
                # For file creation, check parent exists or will be created
                parent_dir = full_path.parent
                parent_rel = str(Path(path).parent).replace("\\", "/")
                
                if not parent_dir.exists() and parent_rel not in directories_to_create:
                    errors.append(
                        ValidationError(
                            severity=ValidationSeverity.ERROR,
                            section="2.1",
                            message=f"Parent directory does not exist for Add file: {path}",
                            file_path=path,
                        )
                    )

    return errors


def detect_placeholder_prefixes(
    files: list[dict],
    repo_root: Path,
) -> list[ValidationError]:
    """Flag paths using src/, lib/, app/ when those directories don't exist.

    Args:
        files: List of file dicts with path.
        repo_root: Path to repository root.

    Returns:
        List of ERRORs for placeholder prefixes without matching directories.
    """
    errors = []

    for file_info in files:
        path = file_info["path"]
        parts = path.replace("\\", "/").split("/")

        if parts:
            prefix = parts[0]
            if prefix in PLACEHOLDER_PREFIXES:
                prefix_path = repo_root / prefix
                if not prefix_path.exists():
                    errors.append(
                        ValidationError(
                            severity=ValidationSeverity.ERROR,
                            section="2.1",
                            message=f"Path uses '{prefix}/' but that directory doesn't exist in repo: {path}",
                            file_path=path,
                        )
                    )

    return errors


def extract_files_from_section(lld_content: str, section_header: str) -> set[str]:
    """Extract file paths mentioned in a specific section.

    Looks for paths in backticks or common path patterns.

    Args:
        lld_content: The LLD markdown content.
        section_header: The section header to search (e.g., "## 12").

    Returns:
        Set of file paths mentioned in the section.
    """
    files = set()

    # Find the section; it runs through its own subsections to the next
    # heading of its depth or shallower (#2990: it used to stop at any ##).
    hashes = len(section_header) - len(section_header.lstrip("#"))
    section_content = _section_body(
        lld_content, section_header.lstrip("#").strip(), max(hashes, 1)
    )

    if section_content is None:
        return files

    # Extract paths in backticks
    backtick_paths = re.findall(r"`([^`]+\.[a-zA-Z]+)`", section_content)
    files.update(backtick_paths)

    # Also look for paths without backticks that look like file paths
    # Pattern: word/word/word.ext
    bare_paths = re.findall(r"[\w\-]+(?:/[\w\-]+)+\.\w+", section_content)
    files.update(bare_paths)

    return files


def cross_reference_sections(
    lld_content: str,
    files_changed: list[dict],
) -> list[ValidationError]:
    """Verify files in Definition of Done appear in Files Changed.

    Args:
        lld_content: The LLD markdown content.
        files_changed: List of file dicts from Section 2.1.

    Returns:
        List of ERRORs for mismatched references.
    """
    errors = []

    # Get files mentioned in Section 12 (Definition of Done, uses ## heading)
    dod_files = extract_files_from_section(lld_content, "## 12")

    # Get files from Section 2.1
    fc_files = {f["path"] for f in files_changed}

    # Find files in DoD but not in Files Changed
    missing = dod_files - fc_files

    for file_path in missing:
        # Only report if it looks like a real path (has directory structure)
        if "/" in file_path or "\\" in file_path:
            errors.append(
                ValidationError(
                    severity=ValidationSeverity.ERROR,
                    section="12",
                    message=f"Section 12 references file not in Section 2.1: {file_path}",
                    file_path=file_path,
                )
            )

    return errors


def extract_mitigations_from_risks(lld_content: str) -> list[str]:
    """Parse Section 11 Risks table to extract mitigation text.

    Args:
        lld_content: The LLD markdown content.

    Returns:
        List of mitigation text strings.
    """
    mitigations = []

    # Find Section 11 (uses ## heading in LLD template; #2990: its
    # subsections stay inside it)
    section_content = _section_body(lld_content, "11", 2)

    if section_content is None:
        return mitigations

    # Find table rows - mitigation is typically the last column
    # Pattern: | Risk | Impact | Likelihood | Mitigation |
    # or: | Risk | Impact | Mitigation |
    table_pattern = re.compile(
        r"\|\s*[^|]+\s*\|\s*[^|]+\s*\|\s*[^|]+\s*\|\s*([^|]+)\s*\|",
        re.MULTILINE,
    )

    for match in table_pattern.finditer(section_content):
        mitigation = match.group(1).strip()
        # Skip header rows and separators
        if mitigation and mitigation.lower() not in ("mitigation", "---", "-"):
            if "---" not in mitigation:
                mitigations.append(mitigation)

    return mitigations


def extract_function_names(lld_content: str) -> list[str]:
    """Parse Section 2.4 to extract function/method names.

    Args:
        lld_content: The LLD markdown content.

    Returns:
        List of function names found in code blocks.
    """
    functions = []

    # Find Section 2.4 (#2990: bounded by real headings, not a bare ###)
    section_content = _section_body(lld_content, "2.4", 3)

    if section_content is None:
        return functions

    # Find function definitions in code blocks
    # Pattern: def function_name( or async def function_name(
    func_pattern = re.compile(r"(?:async\s+)?def\s+(\w+)\s*\(")

    for match in func_pattern.finditer(section_content):
        functions.append(match.group(1))

    return functions


def extract_keywords(text: str) -> list[str]:
    """Extract significant keywords from mitigation text.

    Args:
        text: Text to extract keywords from.

    Returns:
        List of lowercase keywords with stopwords filtered.
    """
    if not text:
        return []

    # Tokenize: split on non-alphanumeric
    tokens = re.findall(r"\w+", text.lower())

    # Filter stopwords and short tokens
    keywords = [t for t in tokens if t not in STOPWORDS and len(t) > 2]

    return keywords


def trace_mitigations_to_functions(
    mitigations: list[str],
    functions: list[str],
) -> list[ValidationError]:
    """Check that each mitigation has at least one related function.

    Issue #312: Smart filtering to reduce false positives for approach-style mitigations.

    Args:
        mitigations: List of mitigation text strings.
        functions: List of function names.

    Returns:
        List of WARNINGs for untraced mitigations (filtered by approach detection).
    """
    warnings = []

    # Normalize function names for matching
    normalized_functions = [f.lower() for f in functions]

    for mitigation in mitigations:
        keywords = extract_keywords(mitigation)

        # Check if any keyword matches any function name (substring match)
        matched_functions = []
        for keyword in keywords:
            for func in normalized_functions:
                if keyword in func or func in keyword:
                    matched_functions.append(func)

        # Issue #312: Use smart filtering to decide whether to warn
        if not matched_functions:
            # No keyword match - warn when an explicit reference is not among
            # Section 2.4's functions (#2989: this passed `matched_functions`,
            # which is always empty here, so no reference could be found)
            if should_warn_missing_function(mitigation, normalized_functions):
                warnings.append(
                    ValidationError(
                        severity=ValidationSeverity.WARNING,
                        section="11",
                        message=f"Risk mitigation has no matching function: '{mitigation[:50]}...'",
                    )
                )
            else:
                # Check if it's approach-style and log for debugging
                is_approach, matched_patterns = is_approach_mitigation(mitigation)
                if is_approach:
                    log_skipped_mitigation(mitigation, matched_patterns)
                else:
                    # Plain description - also log at DEBUG
                    logger.debug(
                        f"Skipped plain description mitigation: '{mitigation[:80]}...'"
                    )

    return warnings


# =============================================================================
# Issue #600: AST Import Sentinel Integration
# =============================================================================


def run_ast_sentinel_on_modify_files(
    files: list[dict],
    repo_root: Path,
) -> list[ValidationError]:
    """Run AST-based import sentinel on existing Python files marked Modify.

    Issue #600: Catches missing imports in files that already exist on disk.
    Only runs on .py files with change_type "Modify" (files that must exist).
    Returns warnings (not errors) since sentinel findings are advisory and
    should not block the LLD workflow.

    A sentinel that crashes is not a finding: it is a check that did not run.
    It raises, after an ERROR line naming the file (#3585); it used to log at
    DEBUG and count the file as checked.

    Args:
        files: List of file dicts with path and change_type.
        repo_root: Path to repository root.

    Returns:
        List of WARNING-severity ValidationErrors for sentinel findings.
    """
    warnings: list[ValidationError] = []

    for file_info in files:
        # Only check existing Python files marked Modify
        if file_info.get("change_type") != "Modify":
            continue

        path = file_info["path"]
        if not path.endswith(".py"):
            continue

        full_path = repo_root / path
        if not full_path.exists():
            # validate_file_paths already handles missing Modify files
            continue

        try:
            result = ast_analyze_file(full_path)
        except Exception as exc:
            logger.error(
                "[N1.5] the AST import sentinel crashed on %s: %s: %s; "
                "mechanical validation stops",
                full_path, type(exc).__name__, exc,
            )
            raise

        if not result.ok:
            for err in result.errors:
                warnings.append(
                    ValidationError(
                        severity=ValidationSeverity.WARNING,
                        section="2.1",
                        message=(
                            f"AST sentinel: {path} line {err.line} — "
                            f"symbol '{err.name}' may not be imported"
                        ),
                        file_path=path,
                    )
                )

    return warnings


# =============================================================================
# Main Validation Node
# =============================================================================


def _save_errors_to_lineage(state: dict[str, Any], error_messages: list[str]) -> None:
    """Write the blocked draft's errors to the run's lineage folder (#334).

    The folder is ``lineage_path`` or, as on every real run, ``audit_dir``
    (#2992: nothing sets ``lineage_path``, so the record was never written);
    the draft is ``draft_count``, which ``generate_draft`` keeps.

    No folder in the state is not a failure: the answer-key replay calls the
    node with none on purpose. Nothing is written, and one WARNING line says
    so (#2992: the skip used to be silent).

    A write that fails raises after an ERROR line naming the issue, the repo,
    the draft and the folder (#3585). It used to be a WARNING, and the run
    went on without the audit record of why the draft was blocked.
    """
    lineage_path = lineage_dir(state)
    if not lineage_path:
        logger.warning(
            "[N1.5] issue #%s: the state has neither lineage_path nor audit_dir, "
            "so the mechanical validation errors are not saved",
            state.get("issue_number"),
        )
        return
    draft_number = lineage_draft_number(state)
    try:
        save_validation_errors_to_lineage(error_messages, Path(lineage_path), draft_number)
    except Exception as exc:
        logger.error(
            "[N1.5] cannot save the mechanical validation errors of issue #%s "
            "(repo %s, draft %s) to the lineage folder %s: %s: %s; the run stops",
            state.get("issue_number"), state.get("target_repo", ""), draft_number,
            lineage_path, type(exc).__name__, exc,
        )
        raise


def _validate_lld_mechanical_inner(state: Dict[str, Any]) -> Dict[str, Any]:
    """Mechanical validation of LLD content.

    Issue #277: Validates LLD structure and paths without LLM calls.
    Fails hard on errors, warns on suspicious patterns.

    Issue #294: Returns only state updates (not full state) for proper
    LangGraph merge behavior, ensuring validation_errors persist.

    Issue #306: Validates LLD title issue number matches workflow issue number.

    Issue #312: Smart filtering for approach-style mitigations to reduce
    false positive warnings.

    Issue #322: Explicit check for invalid/missing repo_root, returning
    blocking error instead of silent skip.

    Issue #334: Normalize change types with parenthetical suffixes and
    save validation errors to lineage for audit trail.

    Issue #600: Run AST-based import sentinel on existing Python files
    to catch missing imports early (warnings only).

    Args:
        state: Workflow state with current_draft and target_repo.

    Returns:
        Dict of state updates (validation_errors, validation_warnings, etc.)
    """
    lld_content = state.get("current_draft", "")
    target_repo = state.get("target_repo", "")
    issue_number = state.get("issue_number")

    # Handle empty draft
    if not lld_content or not lld_content.strip():
        error_messages = ["LLD content is empty"]

        # Issue #334: Save errors to lineage if path provided (#3585: or stop)
        _save_errors_to_lineage(state, error_messages)

        # Issue #334: Print errors to console
        print_validation_errors(error_messages)
        
        return {
            "validation_errors": error_messages,
            "validation_warnings": [],
            "lld_status": "BLOCKED",
            "error_message": "MECHANICAL VALIDATION FAILED:\n  - LLD content is empty",
        }

    # Issue #322: Get repo root for path validation with explicit validation
    # Convert to Path if non-empty, otherwise None
    if target_repo and str(target_repo).strip():
        repo_root = Path(target_repo)
    else:
        repo_root = None

    all_errors: list[ValidationError] = []
    all_warnings: list[ValidationError] = []

    # Step 1: Validate mandatory sections (fail fast)
    section_errors = validate_mandatory_sections(lld_content)
    if section_errors:
        all_errors.extend(section_errors)
        # Fail fast on missing sections - can't validate further
        error_messages = [e.message for e in all_errors]
        
        # Issue #334: Save errors to lineage (#3585: or stop)
        _save_errors_to_lineage(state, error_messages)
        
        # Issue #334: Print errors to console
        print_validation_errors(error_messages)
        
        return {
            "validation_errors": error_messages,
            "validation_warnings": [],
            "lld_status": "BLOCKED",
            "error_message": "MECHANICAL VALIDATION FAILED:\n" + "\n".join(
                f"  - {msg}" for msg in error_messages
            ),
        }

    # Step 2: Validate title issue number (Issue #306)
    if issue_number is not None:
        title_errors = validate_title_issue_number(lld_content, issue_number)
        for error in title_errors:
            if error.severity == ValidationSeverity.ERROR:
                all_errors.append(error)
            else:
                all_warnings.append(error)

    # Step 3: Parse Section 2.1 Files Changed table (now with normalization)
    files, parse_errors = parse_files_changed_table(lld_content)
    all_errors.extend(parse_errors)

    if parse_errors:
        # Can't continue validation without file list
        error_messages = [e.message for e in all_errors]
        
        # Issue #334: Save errors to lineage (#3585: or stop)
        _save_errors_to_lineage(state, error_messages)
        
        # Issue #334: Print errors to console
        print_validation_errors(error_messages)
        
        return {
            "validation_errors": error_messages,
            "validation_warnings": [],
            "lld_status": "BLOCKED",
            "error_message": "MECHANICAL VALIDATION FAILED:\n" + "\n".join(
                f"  - {msg}" for msg in error_messages
            ),
        }

    # Step 3.5: Issue #334 - Validate directory creation order
    order_errors = validate_directory_creation_order(files)
    for error_msg in order_errors:
        all_errors.append(
            ValidationError(
                severity=ValidationSeverity.ERROR,
                section="2.1",
                message=error_msg,
            )
        )

    # Step 4: Issue #322 - Validate file paths with explicit repo_root check
    # This replaces the old silent skip behavior
    # #4501: a mock has no remote to ask, by design (#3512); every Add now asks
    # the base, so a mock declares none and is judged on its checkout alone.
    path_errors, path_validation_ran = validate_file_paths_with_repo_check(
        files, repo_root,
        "" if state.get("config_mock_mode") else state.get("base_branch", ""),
    )
    all_errors.extend(path_errors)

    # If repo_root validation failed, we have a blocking error - return early
    if not path_validation_ran and path_errors:
        error_messages = [e.message for e in all_errors]
        
        # Issue #334: Save errors to lineage (#3585: or stop)
        _save_errors_to_lineage(state, error_messages)
        
        # Issue #334: Print errors to console
        print_validation_errors(error_messages)
        
        return {
            "validation_errors": error_messages,
            "validation_warnings": [],
            "lld_status": "BLOCKED",
            "error_message": "MECHANICAL VALIDATION FAILED:\n" + "\n".join(
                f"  - {msg}" for msg in error_messages
            ),
        }

    # Step 5: Detect placeholder prefixes (only if repo_root is valid)
    if path_validation_ran and repo_root:
        placeholder_errors = detect_placeholder_prefixes(files, repo_root)
        all_errors.extend(placeholder_errors)

    # Step 6: Cross-reference DoD with Files Changed
    xref_errors = cross_reference_sections(lld_content, files)
    all_errors.extend(xref_errors)

    # Step 6b (#2208): a pass criterion that defers its value leaves the spec
    # stage nothing to assert. Caught here, in the lld stage, rather than
    # after the spec has spent its budget discovering the same thing.
    all_errors.extend(validate_test_plan_pass_criteria(lld_content))

    # Step 6c (#2563): a derivation that sheds a source row's qualifying
    # literals re-opens ruled conflicts -- the #331 S6 sampling window
    # vanished and the spec reviewer re-proved a contradiction ruled six
    # days earlier. Every literal in the issue's decision-table rows must
    # survive into the LLD, or the row is named lossy.
    all_errors.extend(
        validate_assertion_literal_conservation(
            state.get("issue_body", ""), lld_content
        )
    )

    # Step 6d (#2608): #2563 conserves the row's LITERALS and is shape-blind.
    # A derivation can satisfy it by restating the numbers as bullets while
    # destroying the table, which is what run-issue331-093613 did -- and the
    # manifest compiler three stages later then read "no table" as "not
    # applicable" and switched the #2533 protection off. Checked here, where
    # both documents are in hand and the revision loop can still repair it.
    all_errors.extend(
        validate_decision_table_survives(
            state.get("issue_body", ""), lld_content
        )
    )

    # Step 6e (#4537): a requirement about a concept the target builds at
    # runtime is implemented only by a file that builds it. An approved plan
    # put such a mechanic in a module the target never runs.
    all_errors.extend(
        validate_requirements_land_where_they_run(
            lld_content, files, state.get("runtime_homes") or {}
        )
    )

    # Step 7: Trace risk mitigations (warnings only, with Issue #312 smart filtering)
    mitigations = extract_mitigations_from_risks(lld_content)
    functions = extract_function_names(lld_content)
    mitigation_warnings = trace_mitigations_to_functions(mitigations, functions)
    all_warnings.extend(mitigation_warnings)

    # Step 8: Issue #600 - Run AST sentinel on existing Modify Python files
    if path_validation_ran and repo_root:
        sentinel_warnings = run_ast_sentinel_on_modify_files(files, repo_root)
        all_warnings.extend(sentinel_warnings)

    # Aggregate results
    error_messages = [e.message for e in all_errors]
    warning_messages = [w.message for w in all_warnings]

    if all_errors:
        # Issue #334: Save errors to lineage (#3585: or stop)
        _save_errors_to_lineage(state, error_messages)
        
        # Issue #334: Print errors to console
        print_validation_errors(error_messages)
        
        return {
            "validation_errors": error_messages,
            "validation_warnings": warning_messages,
            "lld_status": "BLOCKED",
            "error_message": "MECHANICAL VALIDATION FAILED:\n" + "\n".join(
                f"  - {msg}" for msg in error_messages
            ),
        }

    # Log warnings but don't block
    if warning_messages:
        print("MECHANICAL VALIDATION WARNINGS:")
        for msg in warning_messages:
            print(f"  - {msg}")

    # Validation passed - return updates without error
    # Issue #302: Explicitly set lld_status to clear any previous BLOCKED status
    # (e.g., from a Gemini verdict). This prevents the router from thinking
    # validation failed when it actually passed.
    return {
        "validation_errors": [],
        "validation_warnings": warning_messages,
        "lld_status": "PENDING",  # Clear BLOCKED status from previous Gemini verdicts
        "error_message": "",
    }


def validate_lld_mechanical(state: Dict[str, Any]) -> Dict[str, Any]:
    """Mechanical validation, with every failure counted (#2074).

    A wrapper rather than an emission at each of the failure returns: a return
    added later would silently escape per-site instrumentation, and this node is
    exactly where new checks get added. Wrapping means a new check is counted
    the day it ships.

    A failure to record the telemetry alerts the operator and raises (#3585).
    It used to print a line to stdout and go on, so the counts the prompt
    revision ranks drafts by silently lost the roll's failures.
    """
    result = _validate_lld_mechanical_inner(state)

    errors = result.get("validation_errors") or []
    if errors:
        issue = state.get("issue_number")
        try:
            from assemblyzero.speedrun.must_resolve import run_context
            from assemblyzero.speedrun.prompt_telemetry import record_failures

            run_id, _ = run_context()
            record_failures(
                state.get("target_repo") or ".",
                [str(e) for e in errors],
                stage="lld",
                check="mechanical",
                issue=int(state.get("issue_number") or 0) or None,
                draft_number=lineage_draft_number(state),
                drafter_model=resolve(state, "requirements.draft").spec,
                run_id=run_id,
            )
        except Exception as exc:
            alert.alert_operator(
                what=(
                    f"record {len(errors)} mechanical-validation failure(s) to "
                    f"prompt telemetry"
                ),
                where=(
                    "assemblyzero.workflows.requirements.nodes.validate_mechanical."
                    "validate_lld_mechanical (requirements workflow, N1.5)"
                ),
                cause=f"{type(exc).__name__}: {exc}",
                consequence="the LLD run stops; the draft's verdict is not returned",
                repo=str(state.get("target_repo") or ""),
                issue=issue if isinstance(issue, int) else None,
            )
            raise

    return result
