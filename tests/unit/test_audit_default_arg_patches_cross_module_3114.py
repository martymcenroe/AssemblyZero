"""The default-argument audit looks for omitting calls in every source file (#3114).

Before #3114 the audit asked "does any call omit the argument?" only of the
module that defines the capturing function. A function with an injectable
collaborator exists to be called from elsewhere, and the callers that omit the
collaborator are usually in another file, so a vacuous patch whose omitting call
sat in the next module was filed as a suspect under a sentence claiming every
call passes the argument, and the command exited 0.

Each tree below is real Python in tmp_path, parsed by the real tool; nothing is
patched but the module's own ROOT, SOURCE_DIRS, TEST_DIRS and REVIEWED.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import audit_default_arg_patches as audit_mod  # noqa: E402


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A miniature repo the audit can be pointed at."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "t").mkdir()
    monkeypatch.setattr(audit_mod, "ROOT", tmp_path)
    return tmp_path


def _write(tree, rel, body):
    path = tree / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


_DEFINING_MODULE = '''
def _default_runner(args):
    return "real"


def repo_slug(repo_root, runner=_default_runner):
    return runner(["git", "remote"])
'''

_TEST_FILE = '''
from unittest.mock import patch


def test_slug():
    with patch("pkg.mod._default_runner") as fake:
        fake.return_value = "stub"
'''


def _build(tree, other_body):
    """The defining module calls nothing; the only call is in `pkg/other.py`."""
    _write(tree, "pkg/mod.py", _DEFINING_MODULE)
    _write(tree, "pkg/other.py", other_body)
    _write(tree, "t/test_mod.py", _TEST_FILE)


_OMITS_BY_NAME = '''from pkg.mod import repo_slug


def caller(r):
    return repo_slug(r)
'''

_OMITS_BY_ATTRIBUTE = '''import pkg.mod as m


def caller(r):
    return m.repo_slug(r)
'''

_PASSES_BY_KEYWORD = '''from pkg.mod import repo_slug


def caller(r):
    return repo_slug(r, runner=print)
'''

_PASSES_BY_POSITION = '''from pkg.mod import repo_slug


def caller(r):
    return repo_slug(r, print)
'''


def _point_main_at(monkeypatch):
    monkeypatch.setattr(audit_mod, "SOURCE_DIRS", ("pkg",))
    monkeypatch.setattr(audit_mod, "TEST_DIRS", ("t",))


class TestAnOmittingCallInAnotherModuleIsAFinding:
    def test_a_by_name_call_in_another_file_is_a_finding(self, tree):
        _build(tree, _OMITS_BY_NAME)
        findings, suspects = audit_mod.audit(("pkg",), ("t",))
        assert len(findings) == 1, (findings, suspects)
        assert suspects == []
        frozen = findings[0]["frozen_call_sites"]
        assert len(frozen) == 1
        assert frozen[0]["file"] == "pkg/other.py"
        assert frozen[0]["function"] == "repo_slug"
        assert frozen[0]["parameter"] == "runner"
        assert frozen[0]["lines"] == [5]

    def test_an_attribute_call_in_another_file_is_a_finding(self, tree):
        _build(tree, _OMITS_BY_ATTRIBUTE)
        findings, suspects = audit_mod.audit(("pkg",), ("t",))
        assert len(findings) == 1, (findings, suspects)
        frozen = findings[0]["frozen_call_sites"]
        assert [(e["file"], e["lines"]) for e in frozen] == [("pkg/other.py", [5])]

    @pytest.mark.parametrize(
        "other_body", [_PASSES_BY_KEYWORD, _PASSES_BY_POSITION],
        ids=["keyword", "two-positionals"],
    )
    def test_a_call_in_another_file_that_passes_it_stays_a_suspect(
        self, tree, other_body
    ):
        _build(tree, other_body)
        findings, suspects = audit_mod.audit(("pkg",), ("t",))
        assert findings == []
        assert len(suspects) == 1
        assert suspects[0]["frozen_call_sites"] == []
        assert "reviewed" not in suspects[0]

    def test_the_command_exits_non_zero_and_names_the_calling_file(
        self, tree, monkeypatch, capsys
    ):
        _build(tree, _OMITS_BY_NAME)
        _point_main_at(monkeypatch)
        assert audit_mod.main([]) == 1
        out = capsys.readouterr().out
        assert "VACUOUS" in out
        assert "pkg/other.py" in out


class TestTheSuspectsHeadingSaysWhatWasMeasured:
    def test_it_names_the_scanned_directories_not_every_call(
        self, tree, monkeypatch, capsys
    ):
        _build(tree, _PASSES_BY_KEYWORD)
        _point_main_at(monkeypatch)
        assert audit_mod.main(["--suspects"]) == 0
        out = capsys.readouterr().out
        assert "every call passes the argument explicitly." not in out
        assert "source directories (pkg)" in out
        assert "test directories (t) are not counted" in out


class TestAReviewedFindingIsListedNotDropped:
    KEY = ("t/test_mod.py", "pkg.mod._default_runner")

    def test_a_reviewed_finding_is_a_suspect_carrying_its_reason(
        self, tree, monkeypatch
    ):
        _build(tree, _OMITS_BY_NAME)
        monkeypatch.setattr(audit_mod, "REVIEWED", {self.KEY: "covered elsewhere"})
        findings, suspects = audit_mod.audit(("pkg",), ("t",))
        assert findings == []
        assert len(suspects) == 1
        assert suspects[0]["reviewed"] == "covered elsewhere"
        assert suspects[0]["frozen_call_sites"]

    def test_the_command_exits_zero_and_prints_the_reason(
        self, tree, monkeypatch, capsys
    ):
        _build(tree, _OMITS_BY_NAME)
        _point_main_at(monkeypatch)
        monkeypatch.setattr(audit_mod, "REVIEWED", {self.KEY: "covered elsewhere"})
        assert audit_mod.main(["--suspects"]) == 0
        out = capsys.readouterr().out
        assert "covered elsewhere" in out


class TestEveryReviewedEntryHasALiveFindingBehindIt:
    def test_no_stale_reviewed_entry_on_the_live_tree(self):
        _findings, suspects = audit_mod.audit()
        reviewed = {
            (s["test_file"], s["patch_target"]): s
            for s in suspects
            if "reviewed" in s
        }
        for key in audit_mod.REVIEWED:
            assert key in reviewed, f"REVIEWED entry with no live finding: {key}"
            assert reviewed[key]["frozen_call_sites"], key
