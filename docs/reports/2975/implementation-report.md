# Implementation report: batch D21 (issues 2975, 2985, 2993, 2995)

Four findings of the #2927 audit in the requirements review path, each confirmed against the code on origin/main at 295f9bb4 before any change. None was already fixed and none needed an operator ruling. The triage notes named the right file for all four; the line numbers had moved.

## #2975: the file search reads only the repository's own files

`assemblyzero/workflows/requirements/nodes/analyze_codebase.py`, `_search_for_file`.

On main the search ran `rglob` from the repository root first, then from `src`, `lib`, `assemblyzero` and `tests`, and returned the first match in filesystem order. Nothing was pruned, so a name that existed only under the gitignored `data/`, a virtualenv, `node_modules` or `.git` was returned as related code.

The search is now one `Path.walk` from the root that never enters a directory whose name starts with `.`, a `node_modules`, `venv`, `__pycache__` or `site-packages` directory at any depth, or the top-level `data/`. A `data` package deeper down is still searched. Of all matches the shallowest wins, ties broken by path order, so the answer no longer depends on the filesystem. The walk keeps the root, rather than narrowing to the named source directories (the issue's second option), so a file under `tools/` or any other first-party directory is still found. The issue's first option, `git ls-files`, was not taken: every existing caller and test passes a plain directory, and a target that is not a git repository would have needed a second path.

`Path.walk` is given an `on_error` that raises. `rglob` swallowed a real `PermissionError`, so the #3585 promise that an unwalkable directory raises held only for an injected one; it now holds for a real mode-000 directory too. The two #3585 tests in `tests/unit/test_analyze_codebase_loud_failure.py` that injected the failure through `Path.rglob` now inject it through `Path.walk`, the call the search makes.

## #2985: an unread Tier 1 section is not a count of zero

`assemblyzero/workflows/requirements/nodes/review.py`, `_count_tier1_blocking_issues` and the REVISE branch of `review`.

On main the count read only `- [ ]` checkbox bullets, so a Tier 1 section written as a numbered list, plain bullets, a table or prose scored zero, and a well-formed REVISE carrying those blocking issues was upgraded to APPROVED (#1511).

The count now reads the section line by line. Blank lines, headings, horizontal rules, checkbox bullets, lines indented under a checkbox item and placeholder lines ("No blocking issues found.") are understood. If no real checkbox issue is found and any other line remains, the count returns `None`. The node treats `None` as BLOCKED, never an upgrade, and prints why. This is stricter than the issue's sketch, which returned unknown only when there were no checkbox lines at all: a section of placeholder checkboxes followed by a numbered issue would still have scored zero under the sketch.

## #2993: scope markers match whole words

`assemblyzero/workflows/requirements/ownership_check.py`, `_unscoped_universals`.

On main the exception markers were matched as substrings, so `per ` inside `proper`, `upper`, `super`, `paper` or `wrapper`, and `see ` inside `foresee` or `oversee`, scoped every universal in the criterion. The condition markers had the same shape: `where ` inside `anywhere`, `elsewhere`, `somewhere` and `nowhere`, `while` inside `meanwhile`, `if ` inside `motif`.

Both marker lists are now compiled into whole-word patterns. A hyphen counts as part of a word, so `per-key` is still not `per`, as before. Two markers were added so that whole-word matching keeps what substring matching caught correctly: `whenever` (which held `when`) and `with the exception of` (which held `except`).

## #2995: the last-resort question matcher scores whole words and refuses a guess

`assemblyzero/workflows/requirements/parsers/draft_updater.py`, Pattern 4 of `_update_question_in_section`.

On main Pattern 4 took the first unchecked line containing the resolution's first three words longer than three characters, as substrings, with no stopword list, and ticked it.

It is now `_best_word_match`. A word is significant if it has three or more characters and is not a stopword, with a trailing plural `s` folded. A resolution needs three significant words. A line matches when it carries at least three quarters of them as whole words, and it is taken only when exactly one line matches. Otherwise there is no match, and `_apply_resolutions` raises its existing "no question in the draft" error (#3585), which the review node turns into a halt. The chosen line is replaced in place, by position, not by `str.replace` on its first copy.

## Scope

No other file changed. No new `except` block and no new `error_message` halt site was added, so the fail-open baseline and the gate registry needed no entry.
