"""Node implementations for TDD Testing Workflow.

Issue #101: Test Plan Reviewer
Issue #102: TDD Initialization
Issue #93: N8 Documentation Node
Issue #147: Implementation Completeness Gate (N4b)
Issue #180: N9 Cleanup Node

Nodes:
- N0: load_lld - Load LLD and extract test plan
- N1: review_test_plan - Gemini reviews test plan coverage
- N2: scaffold_tests - Generate executable test stubs
- N3: verify_red_phase - Verify all tests fail
- N4: implement_code - Claude generates implementation
- N4b: completeness_gate - Verify implementation completeness
- N5: verify_green_phase - Verify all tests pass
- N6: e2e_validation - Run E2E tests in sandbox
- N7: finalize - Generate reports and complete
- N8: document - Auto-generate documentation artifacts
- N9: cleanup - Post-implementation cleanup (worktree, lineage, summary)
"""

from assemblyzero.workflows.testing.nodes.cleanup import (
    cleanup,
    route_after_cleanup,
    route_after_document,
    stop_after_document,
)
from assemblyzero.workflows.testing.nodes.completeness_gate import (
    completeness_gate,
)
from assemblyzero.workflows.testing.nodes.document import document
from assemblyzero.workflows.testing.nodes.e2e_validation import e2e_validation
from assemblyzero.workflows.testing.nodes.finalize import finalize
from assemblyzero.workflows.testing.nodes.implement_code import (
    implement_code,
    implement_code_under_profile,
)
from assemblyzero.workflows.testing.nodes.mechanical_hooks import mechanical_hooks
from assemblyzero.workflows.testing.nodes.load_lld import load_lld
from assemblyzero.workflows.testing.nodes.review_test_plan import review_test_plan
from assemblyzero.workflows.testing.nodes.scaffold_tests import scaffold_tests
# #2787: `validate_commit_message` was re-exported here from #190 until
# 2026-09-04. No graph ever declared it as a node -- all four were built and
# their nodes enumerated -- and the code that actually opens the PR
# (orchestrator/stages.py:1814) computes `Closes #N` from `issue_number`
# itself, which is the repair #2787 asked for. This re-export is why the
# reachability probe counted the module live: it measures whether a module is
# IMPORTABLE from a built graph, not whether any node calls it. See #2791.
from assemblyzero.workflows.testing.nodes.verify_phases import (
    verify_final_suite,
    verify_green_phase,
    verify_red_phase,
)

__all__ = [
    "load_lld",
    "review_test_plan",
    "scaffold_tests",
    "verify_red_phase",
    "implement_code",
    "implement_code_under_profile",
    "completeness_gate",
    "mechanical_hooks",
    "verify_green_phase",
    "verify_final_suite",
    "e2e_validation",
    "finalize",
    "document",
    "cleanup",
    "route_after_cleanup",
    "route_after_document",
    "stop_after_document",
]