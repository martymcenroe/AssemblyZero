"""Draft updater for applying verdict resolutions.

Issue #257: Update draft LLD with:
- Resolved open questions (mark checkboxes as [x] with resolution)
- Tier 3 suggestions (append new section)
"""

import logging
import re
from dataclasses import replace
from typing import List, Tuple

from assemblyzero.workflows.requirements.parsers.verdict_parser import (
    VerdictParseResult,
    ResolvedQuestion,
    Tier3Suggestion,
)

logger = logging.getLogger(__name__)


def update_draft(
    draft: str,
    verdict_result: VerdictParseResult
) -> Tuple[str, List[str]]:
    """Update draft with resolutions and suggestions from verdict.
    
    Args:
        draft: The current draft content.
        verdict_result: Parsed verdict with resolutions and suggestions.
        
    Returns:
        Tuple of (updated_draft, warnings). Since #3585 every problem raises,
        so ``warnings`` is always empty; it stays in the signature for the
        review node, which still unpacks it.

    Raises:
        ValueError: the draft is empty, or a resolution or suggestion cannot
            be applied, naming it (#3585). Each used to become a warning the
            caller only printed, and the approved draft lost the resolution.
    """
    if not draft:
        raise ValueError("cannot apply the verdict's resolutions to an empty draft")
    
    warnings = []
    updated_draft = draft
    
    # Apply resolutions to open questions
    if verdict_result.resolutions:
        updated_draft, resolution_warnings = _apply_resolutions(
            updated_draft, verdict_result.resolutions
        )
        warnings.extend(resolution_warnings)
    
    # Add suggestions section if there are any
    if verdict_result.suggestions:
        updated_draft, suggestion_warnings = _add_suggestions_section(
            updated_draft, verdict_result.suggestions
        )
        warnings.extend(suggestion_warnings)
    
    return updated_draft, warnings


def _apply_resolutions(
    draft: str,
    resolutions: List[ResolvedQuestion]
) -> Tuple[str, List[str]]:
    """Apply resolved questions to the draft.
    
    Finds matching open questions and marks them as resolved.
    
    Args:
        draft: Current draft content.
        resolutions: List of resolved questions.
        
    Returns:
        Tuple of (updated_draft, warnings).
    """
    warnings = []
    updated_draft = draft
    
    for resolution in resolutions:
        # Find the Open Questions section
        oq_section_match = re.search(
            r"((?:^##?#?\s*Open Questions\s*\n)(.*?))(?=^##|\Z)",
            updated_draft,
            re.MULTILINE | re.DOTALL
        )
        
        if not oq_section_match:
            raise ValueError(
                f"the reviewer resolved {resolution.question_text!r}, and the "
                f"draft has no Open Questions section to record it in"
            )
        
        section_start = oq_section_match.start()
        section_end = oq_section_match.end()
        section_content = oq_section_match.group(0)
        
        # Try to find and update the matching question
        updated_section, found = _update_question_in_section(
            section_content,
            resolution
        )
        
        if found:
            # Replace the section in the draft
            updated_draft = (
                updated_draft[:section_start] +
                updated_section +
                updated_draft[section_end:]
            )
        else:
            raise ValueError(
                f"the reviewer resolved {resolution.question_text!r}, and there "
                f"is no question in the draft's Open Questions section it matches"
            )

    return updated_draft, warnings


def _update_question_in_section(
    section: str,
    resolution: ResolvedQuestion
) -> Tuple[str, bool]:
    """Update a single question in the Open Questions section.
    
    Args:
        section: The Open Questions section content.
        resolution: The resolution to apply.
        
    Returns:
        Tuple of (updated_section, found). ``found`` is also True when the
        section already carries the question resolved, so applying the same
        verdict twice is idempotent (#3585: an unmatched question now raises,
        and an already-resolved one is not unmatched).
    """
    if "~~" in resolution.question_text:
        # The reviewer quotes a question struck through (`~~q?~~`); the draft
        # carries its words without the markup.
        resolution = replace(
            resolution, question_text=resolution.question_text.replace("~~", "").strip()
        )

    # Escape special regex characters in the question text
    question_pattern = re.escape(resolution.question_text)
    
    # Make the pattern more flexible - allow partial matches
    # Remove leading/trailing punctuation for matching
    clean_question = resolution.question_text.strip().rstrip('?').strip()
    question_pattern_flexible = re.escape(clean_question)
    
    # Pattern 1: Exact match with unchecked checkbox
    # - [ ] Question text here?
    pattern1 = rf"(- \[ \]\s*)({question_pattern}\??)"
    match1 = re.search(pattern1, section, re.IGNORECASE)
    
    if match1:
        # Check if already resolved (idempotency)
        if _is_already_resolved(section, match1.start(), match1.end()):
            return section, True
        
        replacement = f"- [x] {resolution.question_text} **RESOLVED:** {resolution.resolution_text}"
        updated = section[:match1.start()] + replacement + section[match1.end():]
        return updated, True
    
    # Pattern 2: Flexible match (question might be worded slightly differently)
    pattern2 = rf"(- \[ \]\s*)([^\n]*{question_pattern_flexible}[^\n]*\??)"
    match2 = re.search(pattern2, section, re.IGNORECASE)
    
    if match2:
        if _is_already_resolved(section, match2.start(), match2.end()):
            return section, True
        
        original_question = match2.group(2)
        replacement = f"- [x] {original_question} **RESOLVED:** {resolution.resolution_text}"
        updated = section[:match2.start()] + replacement + section[match2.end():]
        return updated, True
    
    # Pattern 3: Match by question number if available
    if resolution.question_number is not None:
        # Look for numbered questions like "1. [ ] Question" or "Q1: [ ] Question"
        pattern3 = rf"(?:{resolution.question_number}\.\s*|- \[ \]\s*Q{resolution.question_number}[:\s]*)([^\n]+)"
        match3 = re.search(pattern3, section, re.IGNORECASE)
        
        if match3:
            full_match = match3.group(0)
            original_question = match3.group(1)
            # Convert to standard format with resolution
            replacement = f"- [x] {original_question.strip()} **RESOLVED:** {resolution.resolution_text}"
            updated = section.replace(full_match, replacement, 1)
            return updated, True
    
    # Pattern 4: the one unchecked question that carries the resolution's
    # significant words, scored as whole words (#2995).
    line_match = _best_word_match(section, clean_question)
    if line_match:
        if _is_already_resolved(section, line_match.start(), line_match.end()):
            return section, True

        original_question = line_match.group(1)
        replacement = f"- [x] {original_question} **RESOLVED:** {resolution.resolution_text}"
        updated = section[:line_match.start()] + replacement + section[line_match.end():]
        return updated, True

    if _resolved_line_carries(section, clean_question):
        return section, True
    return section, False


#: Words that say nothing about which question is meant (#2995). Pattern 4
#: used to count "should", "which" and "there" as significant.
_QUESTION_STOPWORDS = frozenset({
    "a", "an", "and", "any", "are", "as", "at", "be", "been", "but", "by",
    "can", "could", "do", "does", "for", "from", "had", "has", "have", "how",
    "if", "in", "into", "is", "it", "its", "may", "might", "must", "no", "not",
    "of", "on", "or", "our", "should", "so", "such", "than", "that", "the",
    "their", "them", "then", "there", "these", "they", "this", "those", "to",
    "was", "we", "were", "what", "when", "where", "whether", "which", "while",
    "who", "why", "will", "with", "would", "you", "your",
})

#: The fewest significant words a resolution must carry to be matched by them.
_MIN_SIGNIFICANT_WORDS = 3

#: The share of the resolution's significant words a question must carry.
_WORD_MATCH_FLOOR = 0.75


def _significant_words(text: str) -> set[str]:
    """Whole words that identify a question: no stopwords, plurals folded."""
    words = set()
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        if len(word) < 3 or word in _QUESTION_STOPWORDS:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.add(word)
    return words


def _best_word_match(section: str, question: str) -> re.Match[str] | None:
    """The one unchecked question line that carries the question's words.

    Pattern 4 used to take the first unchecked line containing the question's
    first three words longer than three characters, as substrings, with no
    stopword filter (#2995), so "test" matched "latest" and one question's
    answer could be written onto another and tick its box. Now each line is
    scored by the share of the question's significant words it carries as
    whole words. A line is taken only when it reaches the floor and no other
    line does; otherwise there is no match, and the caller reports the miss.
    """
    wanted = _significant_words(question)
    if len(wanted) < _MIN_SIGNIFICANT_WORDS:
        return None

    reaching = [
        line_match
        for line_match in re.finditer(r"- \[ \]\s*([^\n]+)", section)
        if len(wanted & _significant_words(line_match.group(1))) / len(wanted)
        >= _WORD_MATCH_FLOOR
    ]
    return reaching[0] if len(reaching) == 1 else None


def _resolved_line_carries(section: str, question: str) -> bool:
    """A `- [x]` line in the section already holds this question (#3585)."""
    wanted = question.lower()
    return bool(wanted) and any(
        line.strip().lower().startswith("- [x]") and wanted in line.lower()
        for line in section.splitlines()
    )


def _is_already_resolved(section: str, match_start: int, match_end: int) -> bool:
    """Check if a question is already marked as resolved.
    
    Args:
        section: The section content.
        match_start: Start of the match.
        match_end: End of the match.
        
    Returns:
        True if already resolved.
    """
    # Check if there's already a [x] at this location
    before_match = section[max(0, match_start-10):match_start]
    at_match = section[match_start:match_end]
    
    if "- [x]" in at_match or "- [x]" in before_match:
        return True
    
    # Check if RESOLVED marker already exists after this line
    line_end = section.find('\n', match_end)
    if line_end == -1:
        line_end = len(section)
    rest_of_line = section[match_end:line_end]
    
    if "**RESOLVED:**" in rest_of_line or "RESOLVED:" in rest_of_line:
        return True
    
    return False


def _add_suggestions_section(
    draft: str,
    suggestions: List[Tier3Suggestion]
) -> Tuple[str, List[str]]:
    """Add Tier 3 suggestions section to the draft.
    
    Args:
        draft: Current draft content.
        suggestions: List of suggestions to add.
        
    Returns:
        Tuple of (updated_draft, warnings).
    """
    warnings = []
    
    if not suggestions:
        return draft, warnings
    
    # Check if suggestions section already exists (idempotency)
    if re.search(r"^##\s*Reviewer Suggestions", draft, re.MULTILINE):
        # Section exists - check if these suggestions are already there
        existing_suggestions = set()
        existing_match = re.search(
            r"##\s*Reviewer Suggestions\s*\n(.*?)(?=^##|\Z)",
            draft,
            re.MULTILINE | re.DOTALL
        )
        if existing_match is None:
            # #3585: the heading matched and its section did not (a heading
            # that ends the document has no newline), which used to surface as
            # an AttributeError that the review node then swallowed.
            raise ValueError(
                "the draft has a '## Reviewer Suggestions' heading whose "
                "section cannot be read, so the reviewer's suggestions cannot "
                "be added to it"
            )
        existing_text = existing_match.group(1)
        for suggestion in suggestions:
            if suggestion.suggestion_text in existing_text:
                existing_suggestions.add(suggestion.suggestion_text)
        
        # Only add new suggestions
        new_suggestions = [
            s for s in suggestions
            if s.suggestion_text not in existing_suggestions
        ]
        
        if not new_suggestions:
            return draft, warnings  # All suggestions already present
        
        # Append new suggestions to existing section
        insert_point = existing_match.end()
        new_content = "\n"
        for suggestion in new_suggestions:
            if suggestion.category:
                new_content += f"- **{suggestion.category}:** {suggestion.suggestion_text}\n"
            else:
                new_content += f"- {suggestion.suggestion_text}\n"
        
        updated = draft[:insert_point] + new_content + draft[insert_point:]
        return updated, warnings
    
    # Create new section
    suggestions_section = "\n\n## Reviewer Suggestions\n\n"
    suggestions_section += "*Non-blocking recommendations from the reviewer.*\n\n"
    
    for suggestion in suggestions:
        if suggestion.category:
            suggestions_section += f"- **{suggestion.category}:** {suggestion.suggestion_text}\n"
        else:
            suggestions_section += f"- {suggestion.suggestion_text}\n"
    
    # Find the best place to insert (before final sections like "Definition of Done")
    # or at the end if no obvious place
    insert_patterns = [
        r"^##\s*Definition of Done",
        r"^##\s*References",
        r"^##\s*Appendix",
        r"^##\s*Changelog",
    ]
    
    insert_point = len(draft)
    for pattern in insert_patterns:
        match = re.search(pattern, draft, re.MULTILINE)
        if match:
            insert_point = min(insert_point, match.start())
            break
    
    if insert_point == len(draft):
        # Append at the end
        updated = draft.rstrip() + suggestions_section
    else:
        # Insert before the found section
        updated = draft[:insert_point].rstrip() + suggestions_section + "\n" + draft[insert_point:]
    
    return updated, warnings