"""The skip parser and the audit's Expires column, against real pytest runs.

#3250: under `-ra` (what tools/new_repo.py writes into every scaffolded repo)
with the `-v` the gate adds, pytest prints each skip twice: once on the
test's own line and once in the short summary. The parser appended both, and
the summary record is named `file:line`, which the documented node-id audit
entry cannot match. Under pytest's default console style the per-test line
also ends in a progress suffix ("[ 33%]") the inline pattern did not allow,
so only the `file:line` record was kept.

#3251: the audit's Expires column was parsed and never evaluated, so a lapsed
justification passed the gate forever.

Every test here runs a real pytest child process in tmp_path, through the
gate's own `run_pytest` or its `main`.
"""

from __future__ import annotations

import importlib.util
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from tools.test_gate.auditor import (
    find_audit_block,
    parse_audit_block,
    validate_audit,
)
from tools.test_gate.parser import (
    detect_critical_tests,
    ensure_verbose_flag,
    parse_skipped_tests,
    run_pytest,
)

_GATE_SCRIPT = Path(__file__).resolve().parents[3] / "tools" / "test-gate.py"

LONG_REASON = (
    "a reason long enough that pytest trims it to fit the eighty-column "
    "line it prints for each test, and then some more words"
)

SKIP_TESTS = f'''\
import pytest


@pytest.mark.skip(reason="waiting on the api fix")
def test_waits_on_api():
    pass


def test_platform():
    pytest.skip("not on this platform")


class TestGroup:
    @pytest.mark.skip(reason="{LONG_REASON}")
    def test_inside_class(self):
        pass


def test_runs():
    assert True
'''

MODULE_SKIP = '''\
import pytest

pytest.skip("whole module skipped at collection", allow_module_level=True)


def test_never_collected():
    pass
'''

NODE_IDS = {
    "tests/test_skips.py::test_waits_on_api",
    "tests/test_skips.py::test_platform",
    "tests/test_skips.py::TestGroup::test_inside_class",
}


def _audit_block(rows: list[tuple[str, str]]) -> str:
    """An audit block whose rows are (pattern, expires)."""
    lines = [
        "<!-- SKIPPED TEST AUDIT -->",
        "| Test | Status | Justification | Owner | Expires |",
        "|------|--------|---------------|-------|---------|",
    ]
    for pattern, expires in rows:
        lines.append(f"| {pattern} | VERIFIED | reviewed | owner | {expires} |")
    lines.append("<!-- END SKIPPED TEST AUDIT -->")
    return "\n".join(lines) + "\n"


@pytest.fixture
def scaffolded_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo with the scaffolder's pytest config, three skips and a collection skip.

    The gate runs pytest in the working directory, so the test moves there.
    COLUMNS fixes the line width pytest trims reasons to.
    """
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\naddopts = -ra --strict-markers\n", encoding="utf-8"
    )
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_skips.py").write_text(SKIP_TESTS, encoding="utf-8")
    (tests_dir / "test_module_skip.py").write_text(MODULE_SKIP, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "80")
    return tmp_path


def _run(extra: list[str]) -> str:
    code, stdout, stderr = run_pytest(
        ensure_verbose_flag(["-p", "no:cacheprovider", *extra]), timeout=120
    )
    assert code == 0, f"pytest failed (exit {code}):\n{stdout}\n{stderr}"
    return stdout


def _gate_main():
    spec = importlib.util.spec_from_file_location("test_gate_main_3250", _GATE_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.main


class TestOneRecordPerSkip3250:
    """Requirement 1 of #3250: one record per skip, named by its node id."""

    @pytest.mark.parametrize(
        "style",
        [[], ["-o", "console_output_style=classic"], ["-o", "console_output_style=count"]],
        ids=["progress", "classic", "count"],
    )
    def test_each_skip_is_one_record_named_by_node_id(self, scaffolded_repo, style):
        stdout = _run(style)
        # Both formats really are in the output (the premise of #3250).
        assert "tests/test_skips.py::test_waits_on_api SKIPPED" in stdout
        assert "SKIPPED [1] tests/test_skips.py:" in stdout

        records = parse_skipped_tests(stdout)
        names = [r["name"] for r in records]

        assert len(names) == len(set(names)), f"a skip was recorded twice: {names}"
        per_test = {n for n in names if "::" in n}
        assert per_test == NODE_IDS
        # The collection skip has no per-test line; it is kept, not dropped.
        rest = [n for n in names if "::" not in n]
        assert len(rest) == 1 and rest[0].startswith("tests/test_module_skip.py:")

    def test_summary_fills_line_number_and_untrimmed_reason(self, scaffolded_repo):
        stdout = _run([])
        records = {r["name"]: r for r in parse_skipped_tests(stdout)}
        for node_id in NODE_IDS:
            assert records[node_id]["line_number"] > 0, records[node_id]
        assert records["tests/test_skips.py::TestGroup::test_inside_class"]["reason"] == LONG_REASON
        assert records["tests/test_skips.py::test_platform"]["reason"] == "not on this platform"

    def test_gate_passes_a_repo_audited_by_node_id(self, scaffolded_repo, operator_alerts):
        """The consequence #3250 names: the gate refused a fully audited repo."""
        audit = scaffolded_repo / "audit.md"
        rows = [(n, "") for n in sorted(NODE_IDS)]
        rows.append(("tests/test_module_skip.py:*", ""))
        audit.write_text(_audit_block(rows), encoding="utf-8")

        code = _gate_main()(["--audit-file", str(audit), "-p", "no:cacheprovider"])

        assert code == 0
        assert operator_alerts == []


class TestExpiresIsEvaluated3251:
    """Requirements of #3251: a lapsed entry does not audit its skip; an
    unreadable date fails closed."""

    def _skipped(self, scaffolded_repo):
        return detect_critical_tests(parse_skipped_tests(_run([])))

    def test_lapsed_entry_leaves_its_skip_unaudited(self, scaffolded_repo, capsys):
        audit = parse_audit_block(
            _audit_block([("tests/test_skips.py*", "2020-01-01"), ("tests/test_module_skip.py*", "")])
        )
        skipped = self._skipped(scaffolded_repo)

        unaudited, _ = validate_audit(skipped, audit)

        assert {t["name"] for t in unaudited} == NODE_IDS
        assert "expired on 2020-01-01" in capsys.readouterr().err

    def test_current_and_undated_entries_still_audit(self, scaffolded_repo):
        future = (datetime.now().astimezone().date() + timedelta(days=30)).isoformat()
        audit = parse_audit_block(
            _audit_block([("tests/test_skips.py*", future), ("tests/test_module_skip.py*", "")])
        )
        unaudited, _ = validate_audit(self._skipped(scaffolded_repo), audit)
        assert unaudited == []

    def test_the_date_is_the_last_day_accepted(self):
        from tools.test_gate.auditor import entry_lapsed

        entry = parse_audit_block(_audit_block([("x", "2026-12-04")]))["entries"][0]
        assert entry_lapsed(entry, date(2026, 12, 4)) is False
        assert entry_lapsed(entry, date(2026, 12, 5)) is True

    def test_unreadable_date_refuses_the_block(self, scaffolded_repo, operator_alerts):
        audit = scaffolded_repo / "audit.md"
        audit.write_text(_audit_block([("tests/*", "next spring")]), encoding="utf-8")

        with pytest.raises(ValueError, match="not an ISO date"):
            find_audit_block("", audit_file=audit)

        assert len(operator_alerts) == 1
        assert "next spring" in operator_alerts[0]["cause"]

    def test_gate_fails_on_a_lapsed_audit(self, scaffolded_repo, operator_alerts):
        audit = scaffolded_repo / "audit.md"
        audit.write_text(
            _audit_block([("tests/test_skips.py*", "2020-01-01"), ("tests/test_module_skip.py*", "")]),
            encoding="utf-8",
        )

        code = _gate_main()(["--audit-file", str(audit), "-p", "no:cacheprovider"])

        assert code == 1
        assert any("unaudited" in a["what"] for a in operator_alerts)
