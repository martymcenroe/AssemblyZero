"""The requirements nodes count their tokens and say what they dropped.

#2976 (requirement 2): when the analysis answers ``is_consistent=true`` while
reporting conflicts, N0c says so. Requirement 1 (clean needs both) is already
met by ``analyze_requirements.py`` (``is_consistent is True and not
conflicts``, #4484) and is guarded by
``test_t1_a_conflict_quoted_in_full_beats_a_model_saying_true``.

#2978: N5 no longer adds ``docs/lld/lld-status.json`` to ``created_files``.
The approval cache lives in the repo's gitignored ``data/`` (#1970) and is
never committed.

#2981: best-of-N reports the tokens of every candidate it drew, the same
calls its cost covers.

#2984: the review node reports the reviewer's real token counts, summed over
the first call and any re-ask, in place of a literal ``0, 0``.
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.core.llm_provider import LLMCallResult
from assemblyzero.workflows.requirements.best_of_n import CandidateScore
from tests.unit.test_generate_draft_loud_failure import _Drafter
from tests.unit.test_generate_draft_loud_failure import _state as _draft_state
from tests.unit.test_lld_review_reads_template import APPROVED_TEMPLATE
from tests.unit.test_lld_writes_only_worktree import ROOT, _git, _repo
from tests.unit.test_requirements_gate_unreadable_findings import NAMED, _Provider
from tests.unit.test_review_loud_failure import _Reviewer, _verdict
from tests.unit.test_review_loud_failure import _state as _review_state

ar = importlib.import_module("assemblyzero.workflows.requirements.nodes.analyze_requirements")
fz = importlib.import_module("assemblyzero.workflows.requirements.nodes.finalize")
gd = importlib.import_module("assemblyzero.workflows.requirements.nodes.generate_draft")
rv = importlib.import_module("assemblyzero.workflows.requirements.nodes.review")

FINALIZE_SOURCE = Path(fz.__file__)


def _counted(response: str, input_tokens: int, output_tokens: int, success: bool = True):
    """A provider result carrying real token counts (LLMCallResult defaults them to 0)."""
    return LLMCallResult(
        success=success, response=response if success else "", raw_response=response,
        error_message=None if success else "rate limited (429)",
        provider="fake", model_used="fake-model", duration_ms=1, attempts=1,
        input_tokens=input_tokens, output_tokens=output_tokens,
    )


# --------------------------------------------------------------------------
# #2976: the gate says when the answer contradicts itself
# --------------------------------------------------------------------------

DISAGREEMENT = "answered is_consistent=true while reporting 1 conflict(s)"


@pytest.fixture
def gate(monkeypatch, tmp_path, capsys):
    """N0c with a stub provider; nothing is filed and nothing sleeps."""
    monkeypatch.setattr(
        "assemblyzero.speedrun.must_resolve.file_all_conflicts",
        lambda repo, issue, conflicts, **k: None,
    )
    monkeypatch.setattr(
        "assemblyzero.speedrun.prompt_telemetry.record_failures", lambda *a, **k: None,
    )
    monkeypatch.setattr("assemblyzero.speedrun.must_resolve.run_context", lambda: ("run-1", None))
    monkeypatch.setattr(ar, "_sleep", lambda seconds: None)

    def run(*answers):
        provider = _Provider(*answers)
        monkeypatch.setattr(
            "assemblyzero.core.llm_provider.get_provider", lambda spec, *a, **k: provider,
        )
        out = ar.analyze_requirements({
            "issue_title": "t", "issue_body": "some requirement text",
            "issue_number": 332, "target_repo": str(tmp_path),
        })
        return out, provider.calls, capsys.readouterr().out

    return run


class TestTheGateSaysWhenTheAnswerContradictsItself:
    def test_true_with_a_conflict_that_reproduces_is_said(self, gate):
        out, _, printed = gate({"is_consistent": True, "conflicts": [NAMED]})

        assert ar.REQUIREMENTS_CONFLICT_MARKER in out["error_message"]
        assert printed.count(DISAGREEMENT) == 1, printed

    def test_true_with_a_conflict_that_does_not_reproduce_is_said(self, gate):
        """The path that ends "internally consistent" said nothing of the first answer."""
        out, calls, printed = gate(
            {"is_consistent": True, "conflicts": [NAMED]},
            {"is_consistent": True, "conflicts": []},
        )

        assert out == {}
        assert calls == 2
        assert "no reported conflict reproduced" in printed
        assert printed.count(DISAGREEMENT) == 1, printed

    def test_a_clean_answer_says_no_disagreement(self, gate):
        out, _, printed = gate({"is_consistent": True, "conflicts": []})

        assert out == {}
        assert "is_consistent=true" not in printed

    def test_false_with_a_conflict_says_no_disagreement(self, gate):
        out, _, printed = gate({"is_consistent": False, "conflicts": [NAMED]})

        assert ar.REQUIREMENTS_CONFLICT_MARKER in out["error_message"]
        assert "is_consistent=true" not in printed


# --------------------------------------------------------------------------
# #2978: N5 never adds the approval cache to the commit
# --------------------------------------------------------------------------


@pytest.fixture
def _isolated_home(tmp_path, monkeypatch):
    """Halt snapshots and the workflow audit log stay in tmp_path (#3531)."""
    from assemblyzero.core import resume_contract, state_persistence
    from assemblyzero.workflows.testing import audit as testing_audit

    state_dir = tmp_path / "workflow_state"
    monkeypatch.setattr(state_persistence, "STATE_DIR", state_dir)
    monkeypatch.setattr(resume_contract, "STATE_DIR", state_dir)
    monkeypatch.setattr(testing_audit, "WORKFLOW_AUDIT_FILE", tmp_path / "workflow-audit.jsonl")


@pytest.mark.usefixtures("_isolated_home")
class TestFinalizeLeavesTheApprovalCacheOutOfTheCommit:
    def _state(self, target: Path) -> dict:
        from assemblyzero.core.llm_provider import MockProvider
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld", assemblyzero_root=str(ROOT),
            target_repo=str(target), issue_number=42, base_branch="main",
        )
        state["current_draft"] = MockProvider.DEFAULT_RESPONSES["lld"][0]
        state["lld_status"] = "APPROVED"
        state["verdict_count"] = 1
        state["open_questions_status"] = "NONE"
        audit = target.parent / "audit"
        audit.mkdir(exist_ok=True)
        state["audit_dir"] = str(audit)
        return state

    def test_a_stale_docs_lld_status_file_is_not_in_created_files(self, tmp_path, monkeypatch):
        """A base branch still carrying the pre-#1151 file puts a real one in
        the LLD worktree; it was appended to created_files and committed."""
        target = _repo(tmp_path / "target", with_origin=True)
        stale = target / "docs" / "lld" / "lld-status.json"
        stale.parent.mkdir(parents=True)
        stale.write_text("{}\n", encoding="utf-8")
        _git(target, "add", "docs/lld/lld-status.json")
        _git(target, "commit", "-qm", "the pre-#1151 cache")
        _git(target, "push", "-q", "origin", "main")
        monkeypatch.chdir(tmp_path)

        state = fz._save_lld_file(self._state(target))

        assert not state.get("error_message"), state.get("error_message")
        worktree = target / "data" / "worktrees" / "42-lld"
        in_worktree = worktree / "docs" / "lld" / "lld-status.json"
        assert in_worktree.exists(), "the harness did not reproduce the stale file"
        created = [Path(f).resolve() for f in state["created_files"]]
        assert in_worktree.resolve() not in created
        assert not any(p.name == "lld-status.json" for p in created), created
        lld = worktree / "docs" / "lld" / "active" / "LLD-042.md"
        assert lld.resolve() in created

    def test_finalize_names_no_lld_status_path_segment(self):
        """No string constant is the bare file name, the segment the removed
        path was built from; the cache's own path lives in requirements/audit.py."""
        tree = ast.parse(FINALIZE_SOURCE.read_text(encoding="utf-8"))
        segments = [
            node.lineno for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and node.value == "lld-status.json"
        ]
        assert segments == []


# --------------------------------------------------------------------------
# #2981: best-of-N counts every candidate's tokens
# --------------------------------------------------------------------------


def _not_clearing(index, draft, state, **kwargs):
    return CandidateScore(index=index, draft=draft, failures={"mechanical": ["one gap"]})


def _clearing(index, draft, state, **kwargs):
    return CandidateScore(index=index, draft=draft)


def _best_of_three(tmp_path: Path, score, *results) -> tuple[dict, _Drafter]:
    state = _draft_state(tmp_path, "lld", config_draft_candidates=3)
    drafter = _Drafter(*results)
    with patch.object(gd, "get_provider", return_value=drafter), \
         patch.object(gd, "score_candidate", side_effect=score):
        out = gd.generate_draft(state)
    return out, drafter


class TestBestOfNCountsEveryCandidate:
    def test_a_failed_last_candidate_does_not_replace_the_total(self, tmp_path):
        out, drafter = _best_of_three(
            tmp_path, _not_clearing,
            _counted("# Draft one\n", 1000, 300),
            _counted("# Draft two\n", 1100, 350),
            _counted("", 7, 0, success=False),
        )

        assert out["error_message"] == ""
        assert len(drafter.calls) == 3
        assert out["node_tokens"]["generate_draft"] == {
            "input": 1000 + 1100 + 7, "output": 300 + 350 + 0,
        }

    def test_three_successful_candidates_are_summed(self, tmp_path):
        out, drafter = _best_of_three(
            tmp_path, _not_clearing,
            _counted("# Draft one\n", 1000, 300),
            _counted("# Draft two\n", 1100, 350),
            _counted("# Draft three\n", 1200, 400),
        )

        assert out["error_message"] == ""
        assert len(drafter.calls) == 3
        assert out["node_tokens"]["generate_draft"] == {
            "input": 1000 + 1100 + 1200, "output": 300 + 350 + 400,
        }

    def test_kept_an_early_clear_counts_only_the_call_made(self, tmp_path):
        out, drafter = _best_of_three(
            tmp_path, _clearing,
            _counted("# Draft one\n", 1000, 300),
            _counted("# Draft two\n", 1100, 350),
            _counted("# Draft three\n", 1200, 400),
        )

        assert out["error_message"] == ""
        assert len(drafter.calls) == 1
        assert out["node_tokens"]["generate_draft"] == {"input": 1000, "output": 300}


# --------------------------------------------------------------------------
# #2984: the review node reports the reviewer's real tokens
# --------------------------------------------------------------------------


def _review(tmp_path: Path, *results) -> tuple[dict, _Reviewer]:
    reviewer = _Reviewer(*results)
    with patch.object(rv, "get_provider", return_value=reviewer):
        out = rv.review(_review_state(tmp_path))
    return out, reviewer


class TestReviewCountsItsTokens:
    def test_one_json_answer_is_counted(self, tmp_path):
        out, reviewer = _review(tmp_path, _counted(_verdict("APPROVED"), 1000, 200))

        assert out["error_message"] == ""
        assert reviewer.calls == 1
        assert out["node_tokens"]["review"] == {"input": 1000, "output": 200}

    def test_an_unreadable_answer_and_its_re_ask_are_summed(self, tmp_path):
        out, reviewer = _review(
            tmp_path,
            _counted("neither JSON nor the template", 1000, 50),
            _counted(_verdict("APPROVED"), 1300, 200),
        )

        assert out["error_message"] == ""
        assert reviewer.calls == 2
        assert out["node_tokens"]["review"] == {"input": 2300, "output": 250}

    def test_a_template_answer_counts_its_one_call(self, tmp_path):
        out, reviewer = _review(tmp_path, _counted(APPROVED_TEMPLATE, 900, 400))

        assert out["error_message"] == ""
        assert reviewer.calls == 1
        assert out["node_tokens"]["review"] == {"input": 900, "output": 400}

    def test_kept_the_helper_still_returns_the_feedback_mapping(self):
        """Design (b): the return type is unchanged; usage is an out-parameter."""
        reviewer = _Reviewer(_counted(_verdict("APPROVED"), 10, 2))
        usage: dict[str, int] = {}

        feedback = rv._invoke_reviewer_with_feedback_schema(
            reviewer, "draft", "system", usage=usage,
        )

        assert feedback["verdict"] == "APPROVED"
        assert usage == {"input": 10, "output": 2}

    def test_kept_a_rejected_pair_still_counts_both_calls(self):
        """Both answers unreadable: the helper raises, and the spend is still counted."""
        reviewer = _Reviewer(
            _counted("not this", 100, 10), _counted("nor this", 120, 12),
        )
        usage: dict[str, int] = {}

        with pytest.raises(rv.StructuredContractError):
            rv._invoke_reviewer_with_feedback_schema(
                reviewer, "draft", "system", usage=usage,
            )

        assert usage == {"input": 220, "output": 22}
