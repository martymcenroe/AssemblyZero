"""One closing line and one exit code for every fleet tool that classifies repositories (#3124).

The scheme is the one `tools/check_requirements.py` documents, written out:

    0  clean          -- every repository was determined and none failed
    1  found          -- at least one determined repository failed, and none
                         was left undetermined
    2  not determined -- at least one repository could not be checked, so the
                         run verified less than it lists

A run with both a failed and an undetermined repository exits 2. A deferred
item (expected; tried again on the next run) is counted in the closing line
and never changes the exit code. A run that checked nothing exits 0.

The helper only counts. It holds no `except`, sends no alert and does no I/O:
each caller already prints its own detail and alerts the operator.
"""

from __future__ import annotations

from dataclasses import dataclass

EXIT_CLEAN = 0
EXIT_FOUND = 1
EXIT_NOT_DETERMINED = 2


@dataclass(frozen=True)
class FleetOutcome:
    """The end-of-run tally of a fleet tool: every repository accounted for."""

    checked: int
    failed: int
    not_determined: int
    deferred: int = 0
    noun: str = "repos"

    def __post_init__(self) -> None:
        counts = (
            f"checked={self.checked}, failed={self.failed}, "
            f"not_determined={self.not_determined}, deferred={self.deferred}"
        )
        if min(self.checked, self.failed, self.not_determined, self.deferred) < 0:
            raise ValueError(f"FleetOutcome count is negative: {counts}")
        if self.failed + self.not_determined + self.deferred > self.checked:
            raise ValueError(
                f"FleetOutcome counts more outcomes than items checked: {counts}"
            )

    @property
    def passed(self) -> int:
        return self.checked - self.failed - self.not_determined - self.deferred

    def exit_code(self) -> int:
        if self.not_determined:
            return EXIT_NOT_DETERMINED
        if self.failed:
            return EXIT_FOUND
        return EXIT_CLEAN

    def closing_line(self) -> str:
        line = (
            f"{self.checked} {self.noun} checked: {self.passed} passed, "
            f"{self.failed} failed, {self.not_determined} not determined"
        )
        if self.deferred:
            line += f", {self.deferred} deferred"
        return line + "."
