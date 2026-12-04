"""The c/p generators read the implementation files, or say they could not (#3075).

``generate_cli_doc`` and ``generate_prompt_doc`` took ``implementation_files``
and read neither. The c document's Common Options table listed ``--help``,
``--issue N`` and ``--auto`` for every tool, each Quick Reference row's
description was the placeholder ``Command from LLD``, and the p document said
Claude would load a configuration, execute a workflow and report, and advised
auto mode, for a flag nobody derived.

Both generators now walk the listed ``.py`` files' ``add_argument`` calls
(the ``_addoption_flags`` walk): each call is a row, all its string-constant
positional names in backticks, its ``help=`` string the description. With
none derived the table is replaced by a line saying so. A ``.py`` file that
does not parse is an ERROR line and a ValueError naming it (ADR 0236).

Real files in pytest's ``tmp_path``; nothing in ``cp_docs`` is patched.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from assemblyzero.workflows.testing.templates.cp_docs import (
    generate_cli_doc,
    generate_prompt_doc,
)

LLD = (
    "# Widget Tool\n\n```bash\n"
    "poetry run python tools/widget_tool.py --issue 42\n"
    "poetry run python tools/widget_tool.py -v target\n"
    "```\n"
)

WIDGET_TOOL = (
    "import argparse\n\n"
    "parser = argparse.ArgumentParser()\n"
    'parser.add_argument("--issue", type=int, help="Issue number")\n'
    'parser.add_argument("-v", "--verbose", action="store_true", help="Say more")\n'
    'parser.add_argument("target")\n'
)

AUTO_TOOL = (
    "import argparse\n\n"
    "parser = argparse.ArgumentParser()\n"
    'parser.add_argument("--auto", action="store_true", help="Run unattended")\n'
)

ABSENCE = "*Options could not be derived from the implementation; run `--help`.*"

INVENTED_ROWS = (
    "| `--help` | Show help message |",
    "| `--issue N` | Specify issue number |",
    "| `--auto` | Auto mode (no prompts) |",
)

AUTO_QUERY = '- "Run in auto mode"'
AUTO_TIP = "- Use auto mode for unattended operation"


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _cli(tmp_path: Path, files, lld: str = LLD) -> str:
    path = generate_cli_doc(
        tool_name="Widget Tool", lld_content=lld, issue_number=42,
        repo_root=tmp_path, implementation_files=files, doc_num=907,
    )
    return path.read_text(encoding="utf-8")


def _prompt(tmp_path: Path, files) -> str:
    path = generate_prompt_doc(
        tool_name="Widget Tool", lld_content=LLD, issue_number=42,
        repo_root=tmp_path, implementation_files=files, doc_num=907,
    )
    return path.read_text(encoding="utf-8")


def _assert_derived(content: str) -> None:
    assert "| `--issue` | Issue number |" in content
    assert "| `-v`, `--verbose` | Say more |" in content
    assert "| `target` |  |" in content
    assert ABSENCE not in content
    for row in INVENTED_ROWS:
        assert row not in content


class TestOptionsDerived:
    def test_a_relative_path_is_read_under_repo_root(self, tmp_path, capsys):
        _write(tmp_path, "tools/widget_tool.py", WIDGET_TOOL)

        content = _cli(tmp_path, ["tools/widget_tool.py"])

        _assert_derived(content)
        assert "ERROR" not in capsys.readouterr().err

    def test_b_an_absolute_path_stays_absolute(self, tmp_path):
        source = _write(tmp_path / "elsewhere", "widget_tool.py", WIDGET_TOOL)
        repo = tmp_path / "repo"
        repo.mkdir()

        content = _cli(repo, [str(source)])

        _assert_derived(content)

    def test_a_help_text_keeps_its_row_one_line(self, tmp_path):
        """A pipe or a line break in the help string would break the table."""
        _write(
            tmp_path, "tools/mode_tool.py",
            'parser.add_argument("--mode", help="fast | slow\\n    (default fast)")\n',
        )

        content = _cli(tmp_path, ["tools/mode_tool.py"])

        assert "| `--mode` | fast \\| slow (default fast) |" in content

    def test_a_rows_keep_source_order(self, tmp_path):
        """``ast.walk`` is breadth-first: a call nested in an ``if`` comes
        out after a later top-level one unless the rows are sorted."""
        _write(
            tmp_path, "tools/order_tool.py",
            'parser.add_argument("--first")\n'
            "if True:\n"
            '    parser.add_argument("--second")\n'
            'parser.add_argument("--third")\n',
        )

        content = _cli(tmp_path, ["tools/order_tool.py"])

        first = content.index("| `--first` |")
        second = content.index("| `--second` |")
        third = content.index("| `--third` |")
        assert first < second < third


class TestOptionsAbsent:
    @pytest.mark.parametrize(
        "case",
        ["no_add_argument", "empty_list", "none", "shell_script", "missing_py"],
    )
    def test_c_nothing_derived_states_the_absence(self, tmp_path, case):
        if case == "no_add_argument":
            _write(tmp_path, "tools/plain.py", "def main():\n    return 0\n")
            files = ["tools/plain.py"]
        elif case == "empty_list":
            files = []
        elif case == "none":
            files = None
        elif case == "shell_script":
            # Valid Python that would give a `--auto` row if it were read:
            # a file not ending .py is not read.
            _write(tmp_path, "tools/run.sh", 'parser.add_argument("--auto", help="x")\n')
            files = ["tools/run.sh"]
        else:
            files = ["tools/new_tool.py"]  # listed, no file behind it

        content = _cli(tmp_path, files)

        assert "### 2. Common Options" in content
        assert ABSENCE in content
        assert "| Option | Description |" not in content
        assert "`--auto`" not in content
        for row in INVENTED_ROWS:
            assert row not in content


class TestUnparseable:
    @pytest.mark.parametrize("generator", [generate_cli_doc, generate_prompt_doc])
    def test_d_a_py_that_does_not_parse_raises_and_writes_nothing(
        self, tmp_path, capsys, generator
    ):
        _write(tmp_path, "tools/broken.py", "def main(:\n    pass\n")

        with pytest.raises(ValueError) as excinfo:
            generator(
                tool_name="Widget Tool", lld_content=LLD, issue_number=42,
                repo_root=tmp_path, implementation_files=["tools/broken.py"],
                doc_num=907,
            )

        assert "broken.py" in str(excinfo.value)
        assert isinstance(excinfo.value.__cause__, SyntaxError)
        assert "ERROR [CP DOCS]" in capsys.readouterr().err
        skills = tmp_path / "docs" / "skills"
        assert not skills.exists() or not any(skills.iterdir())


class TestQuickReference:
    def test_e_rows_carry_no_placeholder_description(self, tmp_path):
        content = _cli(tmp_path, None)

        assert "Command from LLD" not in content
        assert "| `poetry run python tools/widget_tool.py --issue 42` |  |" in content
        assert "*The LLD gives these commands without descriptions.*" in content


class TestPromptDoc:
    def test_f_no_invented_behaviour_list(self, tmp_path):
        _write(tmp_path, "tools/widget_tool.py", WIDGET_TOOL)

        content = _prompt(tmp_path, ["tools/widget_tool.py"])

        assert "Claude will:" not in content
        assert "Load the relevant configuration" not in content
        assert "Execute the workflow" not in content

    def test_g_no_auto_mode_lines_without_a_derived_auto(self, tmp_path):
        _write(tmp_path, "tools/widget_tool.py", WIDGET_TOOL)

        content = _prompt(tmp_path, ["tools/widget_tool.py"])

        assert AUTO_QUERY not in content
        assert AUTO_TIP not in content

    def test_g_auto_mode_lines_kept_when_the_tool_defines_auto(self, tmp_path):
        """Guard: passes before and after the change."""
        _write(tmp_path, "tools/auto_tool.py", AUTO_TOOL)

        content = _prompt(tmp_path, ["tools/auto_tool.py"])

        assert AUTO_QUERY in content
        assert AUTO_TIP in content

    def test_g_the_c_document_lists_the_derived_auto(self, tmp_path):
        _write(tmp_path, "tools/auto_tool.py", AUTO_TOOL)

        content = _cli(tmp_path, ["tools/auto_tool.py"])

        assert "| `--auto` | Run unattended |" in content
