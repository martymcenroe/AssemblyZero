"""Branch-protection values every payload-building tool shares (#3222).

Standard 0016 (docs/standards/0016-pr-sentinel-system-architecture.md),
section 3, is the authority for these values; this module only holds them
once, so the tools that PUT a protection body cannot disagree with it or with
each other. The governance audit's test A07 fails a repo whose
`required_status_checks.strict` differs from the standard.

Import it the way the other `tools/_*.py` helpers are imported: with
`tools/` on `sys.path`, `from _branch_protection import ...`.
"""

from __future__ import annotations

# `required_status_checks.strict`: false means a pull request merges on its
# checks alone, without first being brought up to date with its base branch.
REQUIRED_STATUS_CHECKS_STRICT: bool = False
