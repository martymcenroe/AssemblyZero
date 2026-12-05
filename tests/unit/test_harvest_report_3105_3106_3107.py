"""Regression tests for tools/assemblyzero-harvest.py: #3105, #3106, #3107.

- #3105: a tool file that names its project is ranked medium with the
  project-specific qualifier, even when it also says ``for <project>``.
- #3106: the report stamps the AssemblyZero commit it compared against,
  read with ``git rev-parse HEAD``, in place of a typed version literal.
- #3107: a completed scan exits 0 whether or not it found candidates, and
  the docstring and ``--help`` both say so.

Every test uses a tmp AssemblyZero root that is its own git repository and a
tmp child project named ``widgetco``. ``main()`` runs in-process: the
conftest ``operator_alerts`` fixture records alerts for in-process code only,
so a child process that reached an error path would send a real alert. The
one child process is ``--help``, which argparse answers before ``main``'s
``try``.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
TOOL_PATH = TOOLS_DIR / "assemblyzero-harvest.py"

DEPLOY_SH = "# Deploy the artifact for widgetco.\nTARGET=/srv/widgetco/releases\n"


def _load_hyphenated(module_name: str, path: Path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


harvest_mod = _load_hyphenated("az_harvest_3105_test", TOOL_PATH)


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=30,
    )
    return result.stdout.strip()


def _build_az_root(tmp_path: Path, child_tools: dict[str, str] | None, name: str = "widgetco") -> tuple[Path, Path, str]:
    """Write a tmp AssemblyZero root (a git repo with one commit) and a child project.

    ``child_tools`` maps file names to contents under the child's
    ``.claude/tools/``; ``None`` leaves the child with no ``.claude/`` at all.
    Returns the root, the registry path and the root's HEAD sha.
    """
    root = tmp_path / "az"
    for sub in ("commands", "tools", "templates"):
        (root / ".claude" / sub).mkdir(parents=True)
    _git(root, "init", "-q")
    _git(
        root,
        "-c", "user.email=t@example.invalid",
        "-c", "user.name=t",
        "commit", "-q", "--allow-empty", "-m", "init",
    )
    sha = _git(root, "rev-parse", "HEAD")

    child = tmp_path / name
    child.mkdir()
    if child_tools is not None:
        tools_dir = child / ".claude" / "tools"
        tools_dir.mkdir(parents=True)
        for filename, content in child_tools.items():
            (tools_dir / filename).write_text(content, encoding="utf-8")

    registry = root / ".claude" / "project-registry.json"
    registry.write_text(
        json.dumps({"children": [{"name": name, "path": str(child), "status": "active"}]}),
        encoding="utf-8",
    )
    return root, registry, sha


def _run_main(monkeypatch, capsys, root: Path, registry: Path, *argv: str) -> tuple[int | str | None, str, str]:
    monkeypatch.setattr(harvest_mod, "ASSEMBLYZERO_ROOT", root)
    monkeypatch.setattr(harvest_mod, "REGISTRY_PATH", registry)
    monkeypatch.setattr(sys, "argv", ["assemblyzero-harvest.py", *argv])
    with pytest.raises(SystemExit) as exc:
        harvest_mod.main()
    captured = capsys.readouterr()
    return exc.value.code, captured.out, captured.err


class TestGenericRanking3105:
    """#3105: naming the project anywhere ranks the tool medium."""

    def test_a_lowercase_name_with_for_phrase_is_medium(self, tmp_path):
        tools_dir = tmp_path / "widgetco" / ".claude" / "tools"
        tools_dir.mkdir(parents=True)
        (tools_dir / "deploy.sh").write_text(DEPLOY_SH, encoding="utf-8")

        candidates = harvest_mod.scan_project_tools(tmp_path / "widgetco", "widgetco", set())

        assert len(candidates) == 1
        assert candidates[0].priority == "medium"
        assert candidates[0].reason.endswith("(contains widgetco-specific references)")

    def test_b_file_naming_no_project_is_high(self, tmp_path):
        tools_dir = tmp_path / "widgetco" / ".claude" / "tools"
        tools_dir.mkdir(parents=True)
        (tools_dir / "lint.sh").write_text("# Lint every shell script.\nshellcheck ./*.sh\n", encoding="utf-8")

        candidates = harvest_mod.scan_project_tools(tmp_path / "widgetco", "widgetco", set())

        assert len(candidates) == 1
        assert candidates[0].priority == "high"
        assert "specific references" not in candidates[0].reason

    def test_b_mixed_case_name_with_for_phrase_is_medium(self, tmp_path):
        tools_dir = tmp_path / "Widgetco" / ".claude" / "tools"
        tools_dir.mkdir(parents=True)
        (tools_dir / "deploy.sh").write_text(
            "# Deploy the artifact for Widgetco.\nTARGET=/srv/Widgetco/releases\n", encoding="utf-8"
        )

        candidates = harvest_mod.scan_project_tools(tmp_path / "Widgetco", "Widgetco", set())

        assert len(candidates) == 1
        assert candidates[0].priority == "medium"
        assert candidates[0].reason.endswith("(contains Widgetco-specific references)")

    def test_c_main_ranks_project_specific_tool_medium(self, monkeypatch, tmp_path, capsys, operator_alerts):
        root, registry, _sha = _build_az_root(tmp_path, {"deploy.sh": DEPLOY_SH})

        code, out, _err = _run_main(monkeypatch, capsys, root, registry)

        assert operator_alerts == []
        assert code == 0
        assert "## Medium Priority (Consider Promotion)" in out
        medium_lines = [line for line in out.splitlines() if "`deploy.sh`" in line]
        assert len(medium_lines) == 1
        assert "widgetco-specific references" in medium_lines[0]
        assert "## High Priority" not in out


class TestCommitStamp3106:
    """#3106: the report stamps the AssemblyZero commit, read from git."""

    def test_d_helper_reads_head(self, tmp_path):
        root, _registry, sha = _build_az_root(tmp_path, {})

        assert harvest_mod.read_assemblyzero_commit(root) == sha

    def test_d_helper_raises_outside_a_repository(self, monkeypatch, tmp_path):
        plain = tmp_path / "plain"
        plain.mkdir()
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))

        with pytest.raises(RuntimeError) as exc:
            harvest_mod.read_assemblyzero_commit(plain)

        assert str(plain) in str(exc.value)

    def test_e_markdown_stamps_commit(self, monkeypatch, tmp_path, capsys, operator_alerts):
        root, registry, sha = _build_az_root(tmp_path, {"deploy.sh": DEPLOY_SH})

        code, out, _err = _run_main(monkeypatch, capsys, root, registry)

        assert operator_alerts == []
        assert code == 0
        assert f"**AssemblyZero Commit:** {sha}" in out
        assert "AssemblyZero Version" not in out

    def test_e_json_stamps_commit(self, monkeypatch, tmp_path, capsys, operator_alerts):
        root, registry, sha = _build_az_root(tmp_path, {"deploy.sh": DEPLOY_SH})

        code, out, _err = _run_main(monkeypatch, capsys, root, registry, "--format", "json")

        assert operator_alerts == []
        assert code == 0
        data = json.loads(out)
        assert data["assemblyzero_commit"] == sha
        assert "assemblyzero_version" not in data


class TestExitStatus3107:
    """#3107: a completed scan exits 0; the convention is documented."""

    def test_f_scan_with_candidates_exits_0(self, monkeypatch, tmp_path, capsys, operator_alerts):
        root, registry, _sha = _build_az_root(tmp_path, {"deploy.sh": DEPLOY_SH})

        code, out, _err = _run_main(monkeypatch, capsys, root, registry)

        assert operator_alerts == []
        assert code == 0
        assert out.startswith("# AssemblyZero Harvest Report")
        assert "`deploy.sh`" in out

    def test_g_scan_without_candidates_exits_0(self, monkeypatch, tmp_path, capsys, operator_alerts):
        root, registry, _sha = _build_az_root(tmp_path, None)

        code, out, _err = _run_main(monkeypatch, capsys, root, registry)

        assert operator_alerts == []
        assert code == 0
        assert "## No Promotion Candidates Found" in out

    def test_h_docstring_states_exit_status(self):
        doc = harvest_mod.__doc__ or ""
        assert "the scan completed, whether or not it found candidates" in doc
        assert "the scan could not run" in doc

    def test_h_help_states_exit_status(self):
        result = subprocess.run(
            [sys.executable, str(TOOL_PATH), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        assert "the scan completed, whether or not it found candidates" in result.stdout
        assert "the scan could not run" in result.stdout
