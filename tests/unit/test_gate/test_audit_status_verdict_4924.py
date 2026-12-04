"""#4924: a critical skip passes the gate only on a VERIFIED or EXPECTED Status.

``validate_audit`` counted a critical skip as unverified only when its Status
was the literal ``UNVERIFIED``, so ``TODO``, a typo such as ``VERIFED`` or any
other word passed it. Each test runs the gate's ``main`` on a real pytest run
in ``tmp_path`` with one critical skip and one ordinary skip.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from tools.test_gate.auditor import parse_audit_block

_GATE_SCRIPT = Path(__file__).resolve().parents[3] / "tools" / "test-gate.py"

SKIPS = '''\
import pytest


@pytest.mark.skip(reason="login service not deployed")
def test_auth_login():
    pass


@pytest.mark.skip(reason="slow on this runner")
def test_render_report():
    pass


def test_runs():
    assert True
'''

CRITICAL = "tests/test_x.py::test_auth_login"
ORDINARY = "tests/test_x.py::test_render_report"


def _gate_main(args: list[str]) -> int:
    spec = importlib.util.spec_from_file_location("test_gate_main_4924", _GATE_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.main(args)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(SKIPS, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "120")
    return tmp_path


def _write_audit(repo: Path, critical_status: str, ordinary_status: str = "EXPECTED") -> None:
    (repo / ".skip-audit.md").write_text(
        "<!-- SKIPPED TEST AUDIT -->\n"
        "| Test | Status | Justification | Owner | Expires |\n"
        "|------|--------|---------------|-------|---------|\n"
        f"| {CRITICAL} | {critical_status} | reviewed | ops | |\n"
        f"| {ORDINARY} | {ordinary_status} | reviewed | ops | |\n"
        "<!-- END SKIPPED TEST AUDIT -->\n",
        encoding="utf-8",
    )


class TestNonVerdictStatusFailsACriticalSkip:
    """R1 and R2: a word that is not a verdict fails the gate and is named."""

    @pytest.mark.parametrize("status", ["TODO", "VERIFED"])
    def test_gate_returns_1_and_names_the_test_and_the_word(self, repo, capsys, status):
        _write_audit(repo, status)

        code = _gate_main(["-p", "no:cacheprovider"])

        err = capsys.readouterr().err
        assert code == 1, err
        assert "Unverified critical skipped tests" in err
        assert f"{CRITICAL} [CRITICAL]" in err
        assert repr(status) in err

    def test_a_blank_status_parses_and_fails_the_gate(self, repo, capsys):
        """The issue said a blank Status is refused by the parser; it is not:
        the row parses with Status '' and, on main, passed the critical skip."""
        _write_audit(repo, "")
        block = (repo / ".skip-audit.md").read_text(encoding="utf-8")
        statuses = {e["test_pattern"]: e["status"] for e in parse_audit_block(block)["entries"]}
        assert statuses[CRITICAL] == ""

        code = _gate_main(["-p", "no:cacheprovider"])

        err = capsys.readouterr().err
        assert code == 1, err
        assert f"{CRITICAL} [CRITICAL]" in err
        assert "Status ''" in err

    def test_unverified_still_fails(self, repo, capsys):
        _write_audit(repo, "UNVERIFIED")

        code = _gate_main(["-p", "no:cacheprovider"])

        err = capsys.readouterr().err
        assert code == 1, err
        assert f"{CRITICAL} [CRITICAL]" in err


class TestVerdictsStillPass:
    """R3: VERIFIED and EXPECTED pass; a non-critical skip's Status is not adjudicated."""

    @pytest.mark.parametrize("status", ["VERIFIED", "EXPECTED"])
    def test_verdict_passes(self, repo, capsys, status):
        _write_audit(repo, status)

        code = _gate_main(["-p", "no:cacheprovider"])

        err = capsys.readouterr().err
        assert code == 0, err
        assert "Test gate passed: 2 skip(s) audited" in err

    def test_non_critical_status_is_not_adjudicated(self, repo, capsys):
        _write_audit(repo, "VERIFIED", ordinary_status="TODO")

        code = _gate_main(["-p", "no:cacheprovider"])

        err = capsys.readouterr().err
        assert code == 0, err
        assert "Test gate passed: 2 skip(s) audited" in err
