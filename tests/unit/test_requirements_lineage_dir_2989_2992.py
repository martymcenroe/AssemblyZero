"""The LLD mechanical validator and Ponder write their audit records (#2992),
and the mitigation filter compares against the real function list (#2989).

#2992: both nodes read ``lineage_path``, which nothing in a real run sets;
``load_input`` sets ``audit_dir``. So #334's validation-error files and
Ponder's applied-fixes record were never written, and the skip was silent.
The draft number they recorded was ``draft_number``, which is 1 forever;
``generate_draft`` keeps ``draft_count``.

#2989: ``trace_mitigations_to_functions`` called ``should_warn_missing_function``
inside ``if not matched_functions:`` and passed that empty list, so the
function's comparison could never find anything, and it computed an
``is_approach`` it threw away.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

from assemblyzero.workflows.requirements.nodes import ponder as ponder_module
from assemblyzero.workflows.requirements.nodes import validate_mechanical as vm
from assemblyzero.workflows.requirements.nodes.load_input import load_input
from assemblyzero.workflows.requirements.nodes.ponder import ponder_stibbons_node
from assemblyzero.workflows.requirements.state import create_initial_state

# Trailing whitespace is a Ponder fix that needs no issue number in context.
FIXABLE_DRAFT = "# Feature   \n\nContent   \n"


def _state_from_load_input(tmp_path: Path) -> dict:
    """The state a brief-mode run has after N0, built by the production code."""
    repo = tmp_path / "repo"
    repo.mkdir()
    brief = repo / "idea.md"
    brief.write_text("# Idea\n\nA small idea.\n", encoding="utf-8")
    state = dict(create_initial_state(
        workflow_type="issue",
        assemblyzero_root=str(repo),
        target_repo=str(repo),
        brief_file=str(brief),
    ))
    state.update(load_input(state))
    assert state["error_message"] == ""
    assert state["audit_dir"], "load_input set no audit_dir"
    assert state["lineage_path"] == ""
    return state


def _error_files(folder: Path) -> list[Path]:
    return sorted(folder.glob("validation-errors-draft*.md"))


def _warnings(caplog, logger_name: str) -> list[logging.LogRecord]:
    return [
        r for r in caplog.records
        if r.name == logger_name and r.levelno == logging.WARNING
    ]


class TestValidatorWritesToTheRunsDirectory2992:
    def test_a_blocked_draft_writes_its_errors_into_audit_dir(self, tmp_path):
        state = _state_from_load_input(tmp_path)
        state["current_draft"] = ""

        result = vm._validate_lld_mechanical_inner(state)

        assert result["validation_errors"] == ["LLD content is empty"]
        written = _error_files(Path(state["audit_dir"]))
        assert len(written) == 1, written
        assert "LLD content is empty" in written[0].read_text(encoding="utf-8")

    def test_lineage_path_alone_still_writes(self, tmp_path):
        lineage = tmp_path / "lineage"
        state = {"current_draft": "", "issue_number": 7, "lineage_path": str(lineage)}

        vm._validate_lld_mechanical_inner(state)

        assert len(_error_files(lineage)) == 1

    def test_the_file_is_named_for_the_live_draft_count(self, tmp_path):
        """`create_initial_state` gives `draft_number` 1 and nothing moves it;
        `draft_count` is the counter `generate_draft` keeps."""
        lineage = tmp_path / "lineage"
        state = {
            "current_draft": "", "issue_number": 7, "lineage_path": str(lineage),
            "draft_count": 3, "draft_number": 1,
        }

        vm._validate_lld_mechanical_inner(state)

        names = [p.name for p in _error_files(lineage)]
        assert len(names) == 1 and names[0].startswith("validation-errors-draft003-"), names

    def test_no_draft_keys_names_draft_one(self, tmp_path):
        lineage = tmp_path / "lineage"
        state = {"current_draft": "", "issue_number": 7, "lineage_path": str(lineage)}

        vm._validate_lld_mechanical_inner(state)

        names = [p.name for p in _error_files(lineage)]
        assert len(names) == 1 and names[0].startswith("validation-errors-draft001-"), names

    def test_no_directory_key_is_one_warning_and_no_file(self, tmp_path, caplog, monkeypatch):
        monkeypatch.chdir(tmp_path)
        state = {"current_draft": "", "issue_number": 7}

        with caplog.at_level(logging.WARNING, logger=vm.logger.name):
            vm._validate_lld_mechanical_inner(state)

        assert list(tmp_path.rglob("validation-errors-draft*.md")) == []
        warned = _warnings(caplog, vm.logger.name)
        assert len(warned) == 1, [r.getMessage() for r in warned]
        line = warned[0].getMessage()
        for part in ("#7", "lineage_path", "audit_dir"):
            assert part in line, line


class TestPonderWritesToTheRunsDirectory2992:
    def test_a_fixed_draft_writes_its_record_into_audit_dir(self, tmp_path):
        state = _state_from_load_input(tmp_path)
        state["current_draft"] = FIXABLE_DRAFT

        result = ponder_stibbons_node(state)

        assert "error_message" not in result
        assert result["current_draft"] != FIXABLE_DRAFT
        written = sorted(Path(state["audit_dir"]).glob("*-ponder-fixes.md"))
        assert len(written) == 1, written
        assert "Draft number: 1" in written[0].read_text(encoding="utf-8")

    def test_lineage_path_alone_still_writes(self, tmp_path):
        lineage = tmp_path / "lineage"
        state = {"current_draft": FIXABLE_DRAFT, "lineage_path": str(lineage), "iteration_count": 0}

        ponder_stibbons_node(state)

        assert len(sorted(lineage.glob("*-ponder-fixes.md"))) == 1

    def test_the_record_names_the_live_draft_count(self, tmp_path):
        lineage = tmp_path / "lineage"
        state = {
            "current_draft": FIXABLE_DRAFT, "lineage_path": str(lineage),
            "iteration_count": 0, "draft_count": 2, "draft_number": 1,
        }

        ponder_stibbons_node(state)

        (record,) = sorted(lineage.glob("*-ponder-fixes.md"))
        assert "Draft number: 2" in record.read_text(encoding="utf-8")

    def test_no_directory_key_is_one_warning_and_no_file(self, tmp_path, caplog, monkeypatch):
        monkeypatch.chdir(tmp_path)
        state = {"current_draft": FIXABLE_DRAFT, "issue_number": 7, "iteration_count": 0}

        with caplog.at_level(logging.WARNING, logger=ponder_module.logger.name):
            result = ponder_stibbons_node(state)

        assert "error_message" not in result
        assert list(tmp_path.rglob("*-ponder-fixes.md")) == []
        warned = _warnings(caplog, ponder_module.logger.name)
        assert len(warned) == 1, [r.getMessage() for r in warned]
        line = warned[0].getMessage()
        for part in ("#7", "lineage_path", "audit_dir"):
            assert part in line, line


class TestMitigationFilterUsesTheFunctionList2989:
    def test_an_explicit_reference_found_in_the_function_list_is_not_warned(self):
        """`go` is under three letters, so it is never a keyword; the only
        keyword, `retry`, matches no function. The explicit reference `go()`
        is part of `go_home`, which Section 2.4 lists."""
        assert vm.extract_keywords("Retry with `go()`") == ["retry"]

        warnings = vm.trace_mitigations_to_functions(["Retry with `go()`"], ["go_home"])

        assert warnings == []

    def test_an_explicit_reference_missing_from_the_list_still_warns(self):
        warnings = vm.trace_mitigations_to_functions(
            ["Call `track_token_count()` to implement rate limiting"],
            ["do_something", "validate_input"],
        )
        assert len(warnings) == 1

    def test_should_warn_computes_no_discarded_is_approach(self):
        tree = ast.parse(Path(vm.__file__).read_text(encoding="utf-8"))
        (func,) = [
            n for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name == "should_warn_missing_function"
        ]
        assigned = [
            n.lineno for n in ast.walk(func)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id == "is_approach"
        ]
        assert assigned == []
