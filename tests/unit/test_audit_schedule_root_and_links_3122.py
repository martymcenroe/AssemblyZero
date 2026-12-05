"""#3122: the audit-schedule gate takes --root and fails when its matrix and the index's links disagree.

`tools/audit_schedule_check.py` read `docs/` relative to the working
directory and had no `--root`, and nothing compared the audits its frequency
matrix parse found with the audits the index links to, so a row the parse
dropped vanished silently. `main` now takes `--root` (default: the working
directory) and, before any audit file is read, compares the matrix's audit
numbers (every parsed row, mapped to the project's numbering) with the audit
files the index links to in its own folder; a difference exits 1 with
`ERROR:` and one alert saying the check did not run.

Real files in tmp_path and the real `main()` in process; the autouse
`operator_alerts` fixture records alerts. The live index is read relative to
this file, never the working directory.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import tools.audit_schedule_check as sched_mod

REPO_ROOT = Path(__file__).resolve().parents[2]


def _write_tree(
    root: Path,
    matrix_rows: list[str],
    link_numbers: list[str],
    audit_numbers: list[str],
    index_number: str = "0800",
) -> Path:
    """Write docs/audits/<index>-audit-index.md and one audit file per number, run today."""
    audits = root / "docs" / "audits"
    audits.mkdir(parents=True)
    links = "\n".join(f"- [{n} - Sample]({n}-audit-sample.md)" for n in link_numbers)
    index = (
        "# Audit Index\n\n"
        "## 5. Frequency Matrix\n\n"
        "### 5.1 By Frequency\n\n"
        "| Frequency | Audits |\n"
        "|-----------|--------|\n"
        + "\n".join(matrix_rows)
        + "\n\n### 5.2 Calendar View\n\n"
        "## 10. Audits\n\n"
        f"{links}\n"
    )
    (audits / f"{index_number}-audit-index.md").write_text(index, encoding="utf-8")
    record = (
        "# Audit\n\n## 5. Audit Record\n\n| Date | Auditor |\n|------|--------|\n"
        f"| {datetime.now(UTC).astimezone().date().isoformat()} | bot |\n"
    )
    for n in audit_numbers:
        (audits / f"{n}-audit-sample.md").write_text(record, encoding="utf-8")
    return root


class TestRoot:
    def test_g_root_names_the_tree_whatever_the_working_directory(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        repo = _write_tree(tmp_path / "repo", ["| **Weekly** | 0816 |"], ["0816"], ["0816"])
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        monkeypatch.chdir(cwd)

        rc = sched_mod.main(["--root", str(repo)])

        assert rc == 0
        assert "AUDIT SCHEDULE CHECK PASSED" in capsys.readouterr().out
        assert operator_alerts == []

    def test_h_root_without_docs_exits_1_naming_it(self, tmp_path, capsys, operator_alerts):
        empty = tmp_path / "empty"
        empty.mkdir()

        rc = sched_mod.main(["--root", str(empty)])

        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "docs/" in operator_alerts[0]["cause"]
        assert str(empty) in operator_alerts[0]["cause"]

    def test_i_no_arguments_reads_the_working_directory(self, monkeypatch, tmp_path, operator_alerts):
        repo = _write_tree(tmp_path / "repo", ["| **Weekly** | 0816 |"], ["0816"], ["0816"])
        monkeypatch.chdir(repo)

        assert sched_mod.main() == 0
        assert sched_mod.main([]) == 0
        assert operator_alerts == []


class TestMatrixAgainstLinks:
    def test_j_row_the_parse_drops_fails_the_gate(self, tmp_path, capsys, operator_alerts):
        repo = _write_tree(
            tmp_path / "repo",
            ["| **Weekly** | 0816 |", "| **Monthly** | | 0828 |"],
            ["0816", "0828"],
            ["0816", "0828"],
        )

        rc = sched_mod.main(["--root", str(repo)])

        err = capsys.readouterr().err
        assert rc == 1
        assert "ERROR:" in err
        assert "0828" in err
        assert "0800-audit-index.md" in err
        assert len(operator_alerts) == 1
        assert operator_alerts[0]["where"] == "tools/audit_schedule_check.py:main"
        assert "did not run" in operator_alerts[0]["consequence"]

    def test_j2_matrix_audit_the_index_does_not_link_fails_the_gate(self, tmp_path, capsys, operator_alerts):
        repo = _write_tree(
            tmp_path / "repo",
            ["| **Weekly** | 0816, 0828 |"],
            ["0816"],
            ["0816", "0828"],
        )

        rc = sched_mod.main(["--root", str(repo)])

        err = capsys.readouterr().err
        assert rc == 1
        assert "0828" in err
        assert len(operator_alerts) == 1

    def test_k_live_index_matrix_and_links_agree(self):
        index_path, index_base, pad_len = sched_mod.detect_audit_index(REPO_ROOT / "docs")
        assert index_path == REPO_ROOT / "docs" / "audits" / "0800-audit-index.md"
        content = index_path.read_text(encoding="utf-8")
        matrix = {
            sched_mod.to_project_number(n, index_base, pad_len)
            for n in sched_mod.matrix_audit_numbers(content)
        }
        linked = sched_mod.linked_audit_numbers(content, index_path.stem.split("-")[0])
        assert sorted(matrix - linked) == []
        assert sorted(linked - matrix) == []
        assert len(matrix) == 41

    def test_l_five_digit_index_maps_matrix_numbers_before_comparing(self, tmp_path, capsys, operator_alerts):
        repo = _write_tree(
            tmp_path / "repo",
            ["| **Weekly** | 0816 |"],
            ["10816"],
            ["10816"],
            index_number="10800",
        )

        rc = sched_mod.main(["--root", str(repo)])

        assert rc == 0, capsys.readouterr().err
        assert operator_alerts == []
