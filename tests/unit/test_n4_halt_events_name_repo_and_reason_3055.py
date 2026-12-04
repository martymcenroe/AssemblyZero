"""#3055: every N4 ``workflow.halt_and_plan`` names its repo and its own reason.

Ten emits in ``orchestrator.py`` sent ``repo=""`` and the one reason
``max_retries_exceeded``, including the non-retryable path that never retried
and the loop's fall-through. ``retry.strike_one`` took its repo from four
``.parent`` hops off the audit directory. The function holds ``repo_root``.

What is now true: each halt's ``repo`` is ``str(repo_root)`` (``""`` when there
is none), each carries the reason of the site that halted, and the strike's
repo is ``repo_root`` too, never a path taken from ``audit_dir``.

The sink is the thing observed: ``orchestrator.emit`` is replaced by a
recorder, as ``test_telemetry_events.py`` does. The model is the ``FakeModel``
seam the N4 tests already use; everything else (git, files, the write that
fails, the context that is too large) is real.
"""

from __future__ import annotations

import ast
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

ISSUE = 7
VALID = "```python\ndef value():\n    return 1\n\n\ndef double():\n    return value() * 2\n```"
HALT = "workflow.halt_and_plan"
ORCHESTRATOR = Path(orchestrator.__file__)


class FakeModel:
    """Stands in for ``call_claude_for_file``: queued replies, then VALID."""

    def __init__(self) -> None:
        self.replies: list = []
        self.calls: list[dict] = []

    def __call__(self, prompt="", file_path="", seat=None, system_prompt="", **kw):
        self.calls.append({"prompt": prompt, "file_path": file_path, "seat": seat})
        if self.replies:
            reply = self.replies.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            return reply
        return VALID, ""


@pytest.fixture(autouse=True)
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(orchestrator, "call_claude_for_file", fake)

    def refuse(*_a, **_k):
        raise AssertionError("a real model transport was reached")

    monkeypatch.setattr(claude_client, "get_provider", refuse)
    monkeypatch.setattr(orchestrator, "record_iteration_cost", lambda state: 0)
    monkeypatch.setattr(orchestrator, "get_cumulative_cost", lambda: 0.0)
    return fake


@pytest.fixture(autouse=True)
def events(monkeypatch):
    """Every event N4 emits, as (event_type, repo, metadata)."""
    sink: list[tuple[str, str, dict]] = []

    def record(event_type, repo="", metadata=None, **_kw):
        sink.append((event_type, repo, dict(metadata or {})))

    monkeypatch.setattr(orchestrator, "emit", record)
    return sink


def _git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    return root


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


def _generate(repo_root, max_retries: int = 1, **kw):
    return orchestrator.generate_file_with_retry(
        filepath="src/pkg/widget.py", base_prompt="write it",
        max_retries=max_retries, repo_root=repo_root, **kw,
    )


# Each scenario reaches one halt site for real and returns nothing; the halt
# raises ImplementationError. ``root`` is a git repository; ``repo_root`` is
# what the function under test is given (``root`` or None).


def _non_retryable(root, model, repo_root):
    model.replies = [("", "invalid api key", False)]  # #3036: the verdict is a value
    _generate(repo_root)


def _retry_gate(root, model, repo_root):
    model.replies = [("", "HTTP 529 overloaded")]
    _generate(repo_root, max_retries=1)


def _summary(root, model, repo_root):
    model.replies = [("Here's a summary of what I did.", "")]
    _generate(repo_root)


def _no_code_block(root, model, repo_root):
    model.replies = [("there is no code in this answer", "")]
    _generate(repo_root)


def _validation(root, model, repo_root):
    model.replies = [("```python\ndef broken(:\n    pass\n```", "")]
    _generate(repo_root)


def _fell_through(root, model, repo_root):
    _generate(repo_root, max_retries=0)


def _edit_script(root, model, repo_root):
    model.replies = [("no edit blocks in this answer", "")] * orchestrator.MAX_FILE_RETRIES
    orchestrator.edit_large_file(
        "src/pkg/big.py", "x = 1\n" * 50, "", repo_root=repo_root,
    )


def _modify_missing(root, model, repo_root):
    _write(root, "src/pkg/widget.py", "def value():\n    return 0\n")
    orchestrator.implement_code(_state(root, [
        {"path": "src/pkg/widget.py", "change_type": "Delete"},
        {"path": "src/pkg/widget.py", "change_type": "Modify"},
    ]))


def _context_too_large(root, model, repo_root):
    # ~4 characters a token (context.estimate_context_tokens): over 180,000.
    lld = "## 2.1 Files\n" + ("x" * 800_000)
    orchestrator.implement_code(_state(
        root, [{"path": "src/pkg/widget.py", "change_type": "Add"}], lld_content=lld,
    ))


def _write_fails(root, model, repo_root):
    # The atomic write's temp path is a directory, so writing it fails.
    (root / "src" / "pkg" / "widget.py.tmp").mkdir(parents=True)
    orchestrator.implement_code(_state(
        root, [{"path": "src/pkg/widget.py", "change_type": "Add"}],
    ))


SITES = {
    "non_retryable_api_error": _non_retryable,
    "retry_gate_halt": _retry_gate,
    "summary_response": _summary,
    "no_code_block": _no_code_block,
    "validation_failed": _validation,
    "loop_fell_through": _fell_through,
    "edit_script_failed": _edit_script,
    "modify_target_missing": _modify_missing,
    "context_too_large": _context_too_large,
    "write_failed": _write_fails,
}
#: The sites that take ``repo_root`` as an optional parameter (the others are
#: in ``implement_code``, which always has one).
OPTIONAL_REPO_ROOT = (
    "non_retryable_api_error", "retry_gate_halt", "summary_response",
    "no_code_block", "validation_failed", "loop_fell_through", "edit_script_failed",
)


def _halts(events):
    return [e for e in events if e[0] == HALT]


def _run(name, root, model, events, repo_root):
    with pytest.raises(ImplementationError):
        SITES[name](root, model, repo_root)
    halts = _halts(events)
    assert len(halts) == 1, halts
    return halts[0]


@pytest.mark.parametrize("reason", list(SITES))
def test_each_halt_names_the_repo_and_its_own_reason(reason, tmp_path, model, events):
    root = _git_repo(tmp_path / "target")

    _event, repo, metadata = _run(reason, root, model, events, root)

    assert repo == str(root)
    assert metadata["reason"] == reason
    assert metadata["filepath"].startswith("src/pkg/")


@pytest.mark.parametrize("reason", OPTIONAL_REPO_ROOT)
def test_with_no_repo_root_the_repo_is_empty(reason, tmp_path, model, events):
    root = _git_repo(tmp_path / "target")

    _event, repo, metadata = _run(reason, root, model, events, None)

    assert repo == ""
    assert metadata["reason"] == reason


def test_the_ten_reasons_are_ten_and_none_is_the_old_label(tmp_path, monkeypatch, events):
    seen = []
    for n, name in enumerate(SITES):
        fake = FakeModel()
        monkeypatch.setattr(orchestrator, "call_claude_for_file", fake)
        root = _git_repo(tmp_path / f"target-{n}")
        events.clear()
        _event, _repo, metadata = _run(name, root, fake, events, root)
        seen.append(metadata["reason"])

    assert len(set(seen)) == 10
    assert "max_retries_exceeded" not in seen


class TestStrikeOneNamesTheRepo:
    """The first retry's event: ``repo_root``, never four parents of audit_dir."""

    def _strike(self, tmp_path, model, events, repo_root):
        # Four levels under tmp_path: the old arithmetic lands on tmp_path.
        audit_dir = tmp_path / "runs" / "a" / "b" / "c"
        model.replies = [("Here's a summary of what I did.", "")]
        _code, ok = _generate(repo_root, max_retries=2, audit_dir=audit_dir)
        assert ok
        strikes = [e for e in events if e[0] == "retry.strike_one"]
        assert len(strikes) == 1, events
        return strikes[0]

    def test_the_repo_root_is_the_repo(self, tmp_path, model, events):
        _event, repo, metadata = self._strike(tmp_path, model, events, tmp_path)

        assert repo == str(tmp_path)
        assert metadata["filepath"] == "src/pkg/widget.py"

    def test_a_repo_root_elsewhere_is_not_replaced_by_the_audit_path(self, tmp_path, model, events):
        target = tmp_path / "target"

        _event, repo, _metadata = self._strike(tmp_path, model, events, target)

        assert repo == str(target)

    def test_no_repo_root_is_empty_not_a_path_from_audit_dir(self, tmp_path, model, events):
        _event, repo, _metadata = self._strike(tmp_path, model, events, None)

        assert repo == ""


class TestTheSourceHasNoOldShape:
    """Fails fast when a halt is added with ``repo=""`` or the old label."""

    def _halt_calls(self):
        tree = ast.parse(ORCHESTRATOR.read_text(encoding="utf-8"))
        calls = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "emit"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value == HALT
            ):
                calls.append(node)
        return calls

    def test_no_halt_emit_sends_an_empty_repo_constant(self):
        calls = self._halt_calls()

        assert len(calls) >= 10
        for call in calls:
            repo = {kw.arg: kw.value for kw in call.keywords}.get("repo")
            assert repo is not None, f"line {call.lineno}: no repo="
            assert not isinstance(repo, ast.Constant), (
                f"line {call.lineno}: repo is the constant {repo.value!r}"
            )

    def test_every_halt_emit_has_its_own_reason(self):
        reasons = []
        for call in self._halt_calls():
            metadata = {kw.arg: kw.value for kw in call.keywords}["metadata"]
            assert isinstance(metadata, ast.Dict)
            for key, value in zip(metadata.keys, metadata.values):
                if isinstance(key, ast.Constant) and key.value == "reason":
                    assert isinstance(value, ast.Constant)
                    reasons.append(value.value)

        assert "max_retries_exceeded" not in reasons
        assert len(reasons) == len(set(reasons)) == len(self._halt_calls())

    def test_no_repo_is_taken_from_the_audit_path(self):
        assert "audit_dir.parent" not in ORCHESTRATOR.read_text(encoding="utf-8")
