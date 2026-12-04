"""A file is scoped with the same repo_root it was chosen with (#3053).

N4 chooses the files to revise with `is_attributed(..., repo_root)`, which
attributes a failure raised inside a test body by the names that test uses
(#2861). The two calls that then scope each chosen file's prompt,
`try_edit_script_fix` and `edit_large_file` (#4683), called
`failures_for_file` without `repo_root`, so for exactly that failure the frame
rule found nothing and the file was sent the whole corpus.

The repository is a real temporary tree: a test whose assertion raises in its
own body after constructing `WindowsCollector({})`, the planned file that
defines it, and a second failure raised in a different planned file. The
model call is replaced at `orchestrator.call_claude_for_file` and records the
prompt the real `build_code_edit_script_prompt` built.
"""

from __future__ import annotations

import pytest

from assemblyzero.workflows.testing.nodes.implementation import (
    claude_client,
    orchestrator,
)
from assemblyzero.workflows.testing.nodes.implementation.edit_script_fix import (
    failures_for_file,
    is_attributed,
)

TARGET = "src/boostgauge/collectors/windows.py"

OWN_BLOCK = """\
test_req_7
    tests/test_issue_4.py:100: in test_req_7
    assert len(calls) == 1
    E   assert 0 == 1
    E    +  where 0 = len([])"""

#: Raised in a different planned file; the target has no part in it.
UNRELATED_BLOCK = """\
test_snapshot
    src/boostgauge/collector.py:40: in snapshot
    raise RuntimeError("UNRELATED-BLOCK-MARKER")
    E   RuntimeError: UNRELATED-BLOCK-MARKER"""

CORPUS = OWN_BLOCK + "\n\n" + UNRELATED_BLOCK + "\n"

TEST_FILE = '''\
from boostgauge.collector import *  # noqa: F401, F403


def test_req_7(monkeypatch):
    import ctypes
    calls = []
    def mock_query(*args):
        calls.append(1)
        return 0
    monkeypatch.setattr(ctypes.windll.ntdll, "NtQuerySystemInformation", mock_query)
    collector = WindowsCollector({})
    collector.collect()
    assert len(calls) == 1
'''

WINDOWS_PY = '''\
class WindowsCollector:
    def collect(self):
        return self._sweep()

    def _sweep(self):
        return (0, 0, 0, 0)
'''

COLLECTOR_PY = '''\
class DataCollector:
    def snapshot(self):
        raise RuntimeError("UNRELATED-BLOCK-MARKER")
'''

GOOD_EDIT_SCRIPT = """<<<<<<< SEARCH
    def _sweep(self):
        return (0, 0, 0, 0)
=======
    def _sweep(self):
        return (1, 0, 0, 0)
>>>>>>> REPLACE"""


class RecordingModel:
    """Stands in for ``call_claude_for_file``: records each prompt, sends the patch."""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def __call__(self, prompt="", file_path=None, seat=None, system_prompt="", **_kw):
        self.prompts.append(prompt)
        return GOOD_EDIT_SCRIPT, ""


@pytest.fixture(autouse=True)
def no_transport(monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("a real model transport was reached")

    monkeypatch.setattr(claude_client, "get_provider", refuse)


@pytest.fixture
def model(monkeypatch):
    recorder = RecordingModel()
    monkeypatch.setattr(orchestrator, "call_claude_for_file", recorder)
    return recorder


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "boostgauge" / "collectors").mkdir(parents=True)
    (tmp_path / "tests" / "test_issue_4.py").write_text(TEST_FILE, encoding="utf-8")
    (tmp_path / "src" / "boostgauge" / "collectors" / "windows.py").write_text(
        WINDOWS_PY, encoding="utf-8"
    )
    (tmp_path / "src" / "boostgauge" / "collector.py").write_text(
        COLLECTOR_PY, encoding="utf-8"
    )
    return tmp_path


def _scoped_section(scoped: str) -> str:
    return "## FAILING TESTS TO FIX\n\n```\n" + scoped.strip() + "\n```"


class TestTheEditScriptFixIsScopedWithRepoRoot:
    def test_the_prompt_holds_this_files_block_and_not_the_other(self, repo, model):
        outcome = orchestrator.try_edit_script_fix(
            filepath=TARGET, existing_content=WINDOWS_PY,
            failure_context=CORPUS, repo_root=repo,
        )
        assert outcome.ok is True
        assert len(model.prompts) == 1
        assert "tests/test_issue_4.py:100: in test_req_7" in model.prompts[0]
        assert "E   assert 0 == 1" in model.prompts[0]
        assert "UNRELATED-BLOCK-MARKER" not in model.prompts[0]

    def test_without_repo_root_the_whole_corpus_is_still_sent(self, model):
        """The documented fallback survives for a caller with no tree."""
        orchestrator.try_edit_script_fix(
            filepath=TARGET, existing_content=WINDOWS_PY, failure_context=CORPUS,
        )
        assert "test_req_7" in model.prompts[0]
        assert "UNRELATED-BLOCK-MARKER" in model.prompts[0]


class TestTheLargeFileEditIsScopedWithRepoRoot:
    def test_the_first_prompt_holds_this_files_block_and_not_the_other(self, repo, model):
        outcome = orchestrator.edit_large_file(
            filepath=TARGET, existing_content=WINDOWS_PY, failure_context=CORPUS,
            audit_dir=None, repo_root=repo,
        )
        assert outcome.ok is True
        assert "tests/test_issue_4.py:100: in test_req_7" in model.prompts[0]
        assert "UNRELATED-BLOCK-MARKER" not in model.prompts[0]

    def test_a_first_draft_builds_no_scope(self, repo, model):
        """No failure_context: the draft prompt is used and no corpus is scoped."""
        outcome = orchestrator.edit_large_file(
            filepath=TARGET, existing_content=WINDOWS_PY, failure_context="",
            description="count each sweep", audit_dir=None, repo_root=repo,
        )
        assert outcome.ok is True
        assert "FAILING TESTS TO FIX" not in model.prompts[0]
        assert "UNRELATED-BLOCK-MARKER" not in model.prompts[0]


class TestTheChoosingAndTheScopingAgree:
    def test_the_file_chosen_is_sent_exactly_its_scoped_blocks(self, repo, model):
        assert is_attributed(CORPUS, TARGET, repo)
        scoped = failures_for_file(CORPUS, TARGET, repo)
        assert scoped != CORPUS
        orchestrator.try_edit_script_fix(
            filepath=TARGET, existing_content=WINDOWS_PY,
            failure_context=CORPUS, repo_root=repo,
        )
        assert _scoped_section(scoped) in model.prompts[0]
