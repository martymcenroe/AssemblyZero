"""#3121: two fleet audits document and default their TSV under data/, never /tmp.

`tools/audit_tracked_log_writers.py` and `tools/audit_fleet_rulesets.py`
named `--output /tmp/<name>.tsv` as their usage example, and both defaulted
`--output` to a bare file name, so the TSV landed in whatever directory the
tool was started from. Each now documents `data/scratch-YYYY-MM-DD-<name>/`
and defaults to `<its own checkout>/data/scratch-<today>-<topic>/`, creating
the folder.

Real files, a real `git init` repository and the real `main()` in process.
Only `REPO_ROOT` / `_REPO_ROOT` is patched, and for the rulesets tool its two
GitHub boundary functions, as tests/unit/test_remaining_audits_loud_failure_4650.py
does. Nothing reaches GitHub.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import tools.audit_fleet_rulesets as rulesets_mod

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(f"tool_{name}_3121", TOOLS_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


writers_mod = _load_tool("audit_tracked_log_writers")


def _output_usage_targets(doc: str) -> list[str]:
    """The path after `--output` on every usage line of a docstring."""
    targets = []
    for line in doc.splitlines():
        words = line.split()
        if "--output" in words:
            targets.append(words[words.index("--output") + 1])
    return targets


def _scratch_folder(topic: str) -> str:
    return f"scratch-{datetime.now(UTC).astimezone().date().isoformat()}-{topic}"


def _git_repo_with_one_plain_module(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    (path / "plain.py").write_text("VALUE = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "plain.py"], cwd=path, check=True)
    return path


class TestUsageExamplesNameData:
    def test_a_docstrings_name_no_tmp_and_output_examples_under_data_scratch(self):
        for mod in (writers_mod, rulesets_mod):
            assert "/tmp" not in mod.__doc__, mod.__name__
            targets = _output_usage_targets(mod.__doc__)
            assert targets, f"{mod.__name__} documents no --output example"
            for target in targets:
                assert target.startswith("data/scratch-"), (mod.__name__, target)

    def test_b_no_tool_documents_output_under_tmp(self):
        hits = [
            p.name
            for p in sorted(TOOLS_DIR.glob("*.py"))
            if "--output /tmp" in p.read_text(encoding="utf-8")
        ]
        assert hits == []


class TestDefaultOutputUnderData:
    def test_c_default_output_is_absolute_under_the_checkouts_data(self, monkeypatch, tmp_path):
        monkeypatch.setattr(writers_mod, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(rulesets_mod, "_REPO_ROOT", tmp_path)
        cases = (
            (writers_mod.default_output(), "tracked-log-writers", "audit_tracked_log_writers_results.tsv"),
            (rulesets_mod.default_output(), "fleet-rulesets", "audit_fleet_rulesets_results.tsv"),
        )
        for out, topic, name in cases:
            assert out.is_absolute()
            assert out == tmp_path / "data" / _scratch_folder(topic) / name

    def test_d_tracked_writers_writes_its_tsv_under_its_own_data_not_cwd(
        self, monkeypatch, tmp_path, operator_alerts
    ):
        repo = _git_repo_with_one_plain_module(tmp_path / "repo")
        home = tmp_path / "home"
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        monkeypatch.setattr(writers_mod, "REPO_ROOT", home)
        monkeypatch.chdir(cwd)

        rc = writers_mod.main(["--root", str(repo)])

        assert rc == 0
        tsv = home / "data" / _scratch_folder("tracked-log-writers") / "audit_tracked_log_writers_results.tsv"
        assert tsv.is_file()
        assert tsv.read_text(encoding="utf-8").startswith(writers_mod.TSV_HEADER)
        assert list(cwd.iterdir()) == []
        assert not (repo / "data").exists()
        assert operator_alerts == []

    def test_e_rulesets_writes_its_tsv_under_its_own_data_not_cwd(
        self, monkeypatch, tmp_path, operator_alerts
    ):
        home = tmp_path / "home"
        cwd = tmp_path / "cwd"
        cwd.mkdir()
        monkeypatch.setattr(rulesets_mod, "_REPO_ROOT", home)
        monkeypatch.chdir(cwd)
        monkeypatch.setattr(
            rulesets_mod,
            "list_user_repos",
            lambda: [{"name": "repo-a", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}],
        )
        monkeypatch.setattr(rulesets_mod, "list_ruleset_summaries", lambda _name: ([], None))

        rc = rulesets_mod.main([])

        assert rc == 0
        tsv = home / "data" / _scratch_folder("fleet-rulesets") / "audit_fleet_rulesets_results.tsv"
        assert tsv.is_file()
        assert "repo-a" in tsv.read_text(encoding="utf-8")
        assert list(cwd.iterdir()) == []
        assert operator_alerts == []

    def test_f_explicit_output_in_missing_folders_is_created(self, tmp_path, operator_alerts):
        repo = _git_repo_with_one_plain_module(tmp_path / "repo")
        out = tmp_path / "out" / "nested" / "writers.tsv"

        rc = writers_mod.main(["--root", str(repo), "--output", str(out)])

        assert rc == 0
        assert out.is_file()
        assert operator_alerts == []
