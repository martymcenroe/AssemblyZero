"""N4's batch system prompt, its request-size guards, and the mock's path.

#3057: the batch call asked for several files under the system prompt that
says "You will be given a file", and passed the first file's path as an
argument that describes one file. It now carries a batch system prompt (the
same stable body, a several-files opening) and no ``file_path``.

#3058: both size guards measured only part of what is sent. The token halt
counted the LLD and the completed files, not the system prompt that holds the
LLD, the tests and the repo tree; the character guard measured only the
per-file message. The halt now counts the system prompt, and the guard also
measures the whole request against ``CODE_GEN_REQUEST_CAP``.

#3060: ``_mock_implement_code`` recorded ``completed_files`` under the literal
text ``issue_{issue_number}_impl.py``. It now records the path it wrote.

No test makes a model call: ``orchestrator.call_claude_for_file`` is replaced
by a recording fake, and the provider gate behind it refuses.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from assemblyzero.workflows.testing.nodes.implementation import (
    claude_client,
    orchestrator,
)
from assemblyzero.workflows.testing.nodes.implementation.claude_client import (
    ImplementationError,
)
from assemblyzero.workflows.testing.nodes.implementation.context import (
    estimate_context_tokens,
)
from assemblyzero.workflows.testing.nodes.implementation.prompts import (
    build_single_file_prompt,
    build_stable_system_prompt,
)

ISSUE = 7
VALID = "```python\ndef value():\n    return 1\n\n\ndef double():\n    return value() * 2\n```"  # five lines or more (#3049)
SINGLE_OPENING = (
    "You are a file generator. You will be given a file to implement from an "
    "LLD specification."
)


class RecordingModel:
    """Stands in for ``call_claude_for_file``: queued replies, then VALID.

    Unlike the loud-failure file's fake, it records the system prompt too.
    """

    def __init__(self) -> None:
        self.replies: list = []
        self.calls: list[dict] = []

    def __call__(self, prompt="", file_path="", seat=None, system_prompt="", **kw):
        self.calls.append({
            "prompt": prompt,
            "file_path": file_path,
            "seat": seat,
            "system_prompt": system_prompt,
        })
        if self.replies:
            return self.replies.pop(0)
        return VALID, ""


@pytest.fixture(autouse=True)
def model(monkeypatch):
    fake = RecordingModel()
    monkeypatch.setattr(orchestrator, "call_claude_for_file", fake)

    def refuse(*_a, **_k):
        raise AssertionError("a real model transport was reached")

    monkeypatch.setattr(claude_client, "get_provider", refuse)
    monkeypatch.setattr(orchestrator, "record_iteration_cost", lambda state: 0)
    monkeypatch.setattr(orchestrator, "get_cumulative_cost", lambda: 0.0)
    return fake


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    return tmp_path


def _write(repo: Path, rel: str, text: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _state(repo: Path, files: list[dict], **overrides) -> dict:
    state = {
        "repo_root": str(repo),
        "issue_number": ISSUE,
        "lld_content": "## 2.1 Files\n",
        "files_to_modify": files,
        "test_files": [],
        "iteration_count": 0,
        "audit_dir": str(repo / "no-audit"),
    }
    state.update(overrides)
    return state


def _calls_for(model: RecordingModel, path: str) -> list[dict]:
    return [call for call in model.calls if call["file_path"] == path]


def _small(path: str) -> dict:
    """An Add spec that routes to SMALL_SEAT (1 to 49 lines), so it batches."""
    return {"path": path, "change_type": "Add", "description": "a small helper module", "estimated_line_count": 10}


def _code_seat(path: str, description: str = "a helper module") -> dict:
    """An Add spec of no estimate: it routes to CODE_SEAT and does not batch."""
    return {"path": path, "change_type": "Add", "description": description, "estimated_line_count": 0}


# ---------------------------------------------------------------------------
# #3057: the batch call's system prompt and arguments
# ---------------------------------------------------------------------------


class TestBatchSystemPrompt3057:
    def test_a_batch_prompt_asks_for_several_files_and_keeps_the_lld(self):
        prompt = build_stable_system_prompt(lld_content="LLD BODY", batch=True)

        assert "SEVERAL" in prompt
        assert "=== FILE:" in prompt
        assert "You will be given a file to implement" not in prompt
        assert "LLD BODY" in prompt

    def test_b_the_single_file_prompt_is_unchanged(self):
        default = build_stable_system_prompt(lld_content="LLD BODY")
        explicit = build_stable_system_prompt(lld_content="LLD BODY", batch=False)

        assert default == explicit
        assert default.startswith(SINGLE_OPENING + "\n\n## LLD Specification\n\nLLD BODY\n")
        assert "SEVERAL" not in default

    def test_c_the_stable_body_is_the_same_for_both(self):
        kwargs = {
            "lld_content": "LLD BODY",
            "repo_structure": "src/\n  pkg/",
            "path_enforcement_section": "## Allowed Paths\n- src/pkg/a.py\n",
            "test_content": "def test_x():\n    assert True\n",
            "context_content": "CONTEXT BODY",
        }
        single = build_stable_system_prompt(**kwargs)
        batch = build_stable_system_prompt(**kwargs, batch=True)

        assert single.split("\n", 1)[1] == batch.split("\n", 1)[1]
        assert single.split("\n", 1)[0] != batch.split("\n", 1)[0]

    def test_d_the_batch_call_carries_the_batch_prompt_and_no_file_path(self, repo, model):
        model.replies = [(
            f"=== FILE: src/pkg/a.py ===\n{VALID}\n=== FILE: src/pkg/b.py ===\n{VALID}\n",
            "",
        )]

        orchestrator.implement_code(
            _state(repo, [_small("src/pkg/a.py"), _small("src/pkg/b.py")])
        )

        first = model.calls[0]
        assert "=== FILE: src/pkg/a.py ===" in first["prompt"]
        assert "SEVERAL" in first["system_prompt"]
        assert first["file_path"] == ""

    def test_e_the_per_file_call_keeps_the_single_file_prompt(self, repo, model):
        orchestrator.implement_code(_state(repo, [_code_seat("src/pkg/a.py")]))

        calls = _calls_for(model, "src/pkg/a.py")
        assert calls
        assert calls[0]["system_prompt"].startswith(SINGLE_OPENING)
        assert "SEVERAL" not in calls[0]["system_prompt"]

    def test_f_an_unparseable_batch_falls_back_to_single_file_calls(self, repo, model):
        model.replies = [("one file, no markers at all", "")]

        orchestrator.implement_code(
            _state(repo, [_small("src/pkg/a.py"), _small("src/pkg/b.py")])
        )

        later = model.calls[1:]
        assert {call["file_path"] for call in later} >= {"src/pkg/a.py", "src/pkg/b.py"}
        for call in later:
            assert call["system_prompt"].startswith(SINGLE_OPENING)
        assert (repo / "src" / "pkg" / "a.py").exists()
        assert (repo / "src" / "pkg" / "b.py").exists()


# ---------------------------------------------------------------------------
# #3058: the token halt and the character guard measure the request
# ---------------------------------------------------------------------------


class TestEstimateCountsSystemPrompt3058:
    def test_g_the_system_prompt_replaces_the_lld_term(self):
        assert estimate_context_tokens("a" * 400, [], "b" * 4000) == 1000
        assert estimate_context_tokens("a" * 400, []) == 100

    def test_g_completed_files_add_the_same_term_as_before(self):
        completed = [("p.py", "c" * 146)]

        assert estimate_context_tokens("a" * 400, completed) == (400 + 4 + 146 + 50) // 4
        assert estimate_context_tokens("a" * 400, completed, "b" * 4000) == (4000 + 4 + 146 + 50) // 4


class TestRequestGuard3058:
    def _pruned(self, repo: Path, spec: dict) -> str:
        return build_single_file_prompt(
            filepath=spec["path"],
            file_spec=spec,
            completed_files=[],
            repo_root=repo,
            previous_error="",
        )

    def test_h_a_large_system_prompt_prunes_the_message(self, repo, model, capsys):
        # 620,000 characters: about 155,000 tokens, over the 150,000 warning
        # and under the 180,000 halt; the per-file message stays small.
        lld = "## 2.1 Files\n" + ("x" * 620_000)
        first, second = _code_seat("src/pkg/a.py"), _code_seat("src/pkg/b.py")

        orchestrator.implement_code(_state(repo, [first, second], lld_content=lld))

        out = capsys.readouterr().out
        assert "[PRUNE]" in out
        sent = _calls_for(model, "src/pkg/b.py")[0]
        assert len(sent["prompt"]) < orchestrator.CODE_GEN_PROMPT_CAP
        assert "## Previously Implemented Files" not in sent["prompt"]
        assert sent["prompt"] == self._pruned(repo, second)

    def test_i_a_message_over_the_old_cap_still_prunes(self, repo, model, capsys):
        first = _code_seat("src/pkg/a.py")
        second = _code_seat("src/pkg/b.py", description="d" * 70_000)

        orchestrator.implement_code(_state(repo, [first, second]))

        out = capsys.readouterr().out
        assert "[PRUNE]" in out
        sent = _calls_for(model, "src/pkg/b.py")[0]
        assert sent["prompt"] == self._pruned(repo, second)

    def test_j_a_small_request_prunes_nothing(self, repo, model, capsys):
        first, second = _code_seat("src/pkg/a.py"), _code_seat("src/pkg/b.py")

        orchestrator.implement_code(_state(repo, [first, second]))

        out = capsys.readouterr().out
        assert "[PRUNE]" not in out
        sent = _calls_for(model, "src/pkg/b.py")[0]
        assert "## Previously Implemented Files" in sent["prompt"]
        assert "src/pkg/a.py" in sent["prompt"]

    def test_k_the_token_halt_counts_the_test_content(self, repo, model, capsys):
        # About 760,000 characters of tests: 190,000 tokens once the system
        # prompt is counted, with an LLD of a dozen characters.
        line = "# " + ("t" * 77) + "\n"
        big = _write(
            repo, "tests/test_big.py",
            "def test_value():\n    assert True\n\n" + line * 9_500,
        )
        assert len(big.read_text(encoding="utf-8")) > 760_000

        with pytest.raises(ImplementationError, match="Context too large"):
            orchestrator.implement_code(
                _state(repo, [_code_seat("src/pkg/a.py")], test_files=[str(big)])
            )

        assert model.calls == []

    def test_m_a_request_still_over_the_cap_warns_and_goes_on(self, repo, model, capsys):
        lld = "## 2.1 Files\n" + ("x" * 620_000)
        first, second = _code_seat("src/pkg/a.py"), _code_seat("src/pkg/b.py")

        orchestrator.implement_code(_state(repo, [first, second], lld_content=lld))

        out = capsys.readouterr().out
        sent = _calls_for(model, "src/pkg/b.py")[0]
        size = f"{len(sent['system_prompt']):,}"
        warns = [
            ln for ln in out.splitlines()
            if "[WARN]" in ln and "system prompt" in ln and size in ln
        ]
        assert warns, out[-2000:]
        assert (repo / "src" / "pkg" / "b.py").exists()


# ---------------------------------------------------------------------------
# #3060: the mock records the path it wrote
# ---------------------------------------------------------------------------


class TestMockCompletedPath3060:
    def test_n_completed_files_names_the_written_path(self, tmp_path):
        (tmp_path / "assemblyzero").mkdir()

        result = orchestrator._mock_implement_code(
            {"repo_root": str(tmp_path), "issue_number": 42}
        )

        path = result["completed_files"][0][0]
        assert path == "assemblyzero/issue_42_impl.py"
        assert "{" not in path and "}" not in path
        written = Path(result["implementation_files"][0])
        assert path == written.relative_to(tmp_path).as_posix()

    def test_o_completed_files_holds_the_written_content(self, tmp_path):
        result = orchestrator._mock_implement_code(
            {"repo_root": str(tmp_path), "issue_number": 42}
        )

        content = result["completed_files"][0][1]
        written = Path(result["implementation_files"][0])
        assert content == written.read_text(encoding="utf-8")
        assert "Issue #42" in content

    def test_p_an_absent_issue_number_falls_to_42(self, tmp_path):
        result = orchestrator._mock_implement_code({"repo_root": str(tmp_path)})

        assert result["completed_files"][0][0] == "assemblyzero/issue_42_impl.py"
        assert (tmp_path / "assemblyzero" / "issue_42_impl.py").exists()
