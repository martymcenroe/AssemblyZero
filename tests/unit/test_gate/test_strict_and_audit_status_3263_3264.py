"""The gate's --strict flag and the audit block its failure message prints.

#3263: `tools/test-gate.py` advertised and parsed a `--strict` flag that
nothing read, and because the parser consumed it, pytest's own `--strict`
never reached pytest. The flag is gone from the gate; bare `--strict` is a
pytest argument and is forwarded like any other.

#3264: when no audit block was found, the gate printed a paste-ready block
with every skip already marked VERIFIED, so pasting it passed the review the
gate exists to demand. The printed Status is now UNVERIFIED, the value the
validator refuses for a critical skip, so the pasted block fails until a
person writes VERIFIED or EXPECTED.

Every test here runs the gate's own `main` against a real pytest child
process in tmp_path.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from tools.test_gate.auditor import parse_audit_block

_GATE_SCRIPT = Path(__file__).resolve().parents[3] / "tools" / "test-gate.py"

_START = "<!-- SKIPPED TEST AUDIT -->"
_END = "<!-- END SKIPPED TEST AUDIT -->"

UNREGISTERED_MARKER_TEST = '''\
import pytest


@pytest.mark.not_a_registered_marker
def test_marked():
    assert True
'''

SKIPS = '''\
import pytest


@pytest.mark.skip(reason="token service not deployed")
def test_auth_token_refresh():
    pass


@pytest.mark.skip(reason="slow on this runner")
def test_render_report():
    pass


def test_runs():
    assert True
'''

CRITICAL = "tests/test_skips.py::test_auth_token_refresh"
ORDINARY = "tests/test_skips.py::test_render_report"


def _gate_module():
    spec = importlib.util.spec_from_file_location("test_gate_main_3263", _GATE_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty repo the gate runs pytest in; the test moves into it."""
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "120")
    return tmp_path


class TestStrictIsPytests3263:
    """#3263: --strict belongs to pytest, and reaches it."""

    def test_parser_forwards_bare_strict(self):
        parsed = _gate_module()._parse_gate_args(["--strict", "tests/"])
        assert parsed[0] == ["--strict", "tests/"]

    def test_usage_no_longer_offers_a_gate_strict_flag(self):
        assert "[--strict]" not in _gate_module().__doc__

    def test_strict_reaches_the_pytest_child(self, repo, capsys):
        """With --strict forwarded, pytest refuses the unregistered marker.

        When the gate swallowed --strict, pytest only warned and the gate
        returned 0.
        """
        (repo / "tests" / "test_marked.py").write_text(
            UNREGISTERED_MARKER_TEST, encoding="utf-8"
        )

        code = _gate_module().main(["--strict", "-p", "no:cacheprovider"])

        out = capsys.readouterr().out
        assert code != 0, out
        assert "not_a_registered_marker" in out
        assert "not found in `markers` configuration option" in out

    def test_without_strict_the_same_suite_passes(self, repo, capsys):
        """The control: the marker alone does not fail the run."""
        (repo / "tests" / "test_marked.py").write_text(
            UNREGISTERED_MARKER_TEST, encoding="utf-8"
        )

        code = _gate_module().main(["-p", "no:cacheprovider"])

        assert code == 0, capsys.readouterr().out


def _printed_block(stderr: str) -> str:
    """The audit block the gate's failure message printed, as a person would paste it."""
    lines = stderr.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == _START)
    end = next(i for i, line in enumerate(lines) if line.strip() == _END)
    return "\n".join(line.strip() for line in lines[start : end + 1]) + "\n"


class TestPrintedBlockIsNotAVerdict3264:
    """#3264: pasting the printed block does not pass the review it asks for."""

    @pytest.fixture
    def pasted(self, repo, capsys) -> Path:
        """Run the gate with no audit, paste the block it prints into .skip-audit.md."""
        (repo / "tests" / "test_skips.py").write_text(SKIPS, encoding="utf-8")

        code = _gate_module().main(["-p", "no:cacheprovider"])

        err = capsys.readouterr().err
        assert code == 1, err
        assert "No SKIPPED TEST AUDIT block found" in err
        audit = repo / ".skip-audit.md"
        audit.write_text(_printed_block(err), encoding="utf-8")
        return audit

    def test_printed_block_marks_no_skip_verified(self, pasted):
        entries = parse_audit_block(pasted.read_text(encoding="utf-8"))["entries"]

        assert {e["test_pattern"] for e in entries} == {CRITICAL, ORDINARY}
        assert {e["status"] for e in entries} == {"UNVERIFIED"}

    def test_pasted_block_fails_the_gate_on_the_critical_skip(self, pasted, capsys):
        code = _gate_module().main(["-p", "no:cacheprovider"])

        err = capsys.readouterr().err
        assert code == 1, err
        assert "Unverified critical skipped tests" in err
        assert f"{CRITICAL} [CRITICAL]" in err
        assert ORDINARY not in err.split("Unverified critical skipped tests", 1)[1]

    @pytest.mark.parametrize("verdict", ["VERIFIED", "EXPECTED"])
    def test_gate_passes_once_a_person_writes_the_verdict(self, pasted, capsys, verdict):
        text = pasted.read_text(encoding="utf-8")
        reviewed = text.replace(
            f"| {CRITICAL} | UNVERIFIED |", f"| {CRITICAL} | {verdict} |"
        )
        assert reviewed != text
        pasted.write_text(reviewed, encoding="utf-8")

        code = _gate_module().main(["-p", "no:cacheprovider"])

        err = capsys.readouterr().err
        assert code == 0, err
        assert "Test gate passed: 2 skip(s) audited" in err
