"""c/p documentation templates for N8 documentation node.

Issue #93: N8 Documentation Node

Generates CLI (c) and Prompt (p) documentation pairs following:
docs/standards/0008-documentation-convention.md
"""

import ast
import logging
import re
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

#: The command words a line of an LLD's shell block must start with to be
#: read as the tool's command. Closed.
_COMMAND_WORDS = ("poetry", "python", "npm", "gh", "git", "pytest")

#: The c document's Common Options section when no option could be derived
#: from the implementation files (#3075).
_NO_OPTIONS = "*Options could not be derived from the implementation; run `--help`.*"


def _loud(message: str) -> None:
    """One ERROR line on stderr and in the log (ADR 0236 property 1)."""
    logger.error("[CP DOCS] %s", message)
    print(f"ERROR [CP DOCS] {message}", file=sys.stderr, flush=True)


def get_next_doc_number(docs_dir: Path) -> int:
    """Get next documentation number from existing files.

    Args:
        docs_dir: Path to documentation directory.

    Returns:
        Next available documentation number.

    Called once per c/p pair, by the caller, before either document exists
    (#3074); the generators take the number as ``doc_num``.
    """
    if not docs_dir.exists():
        return 907  # Start after existing docs

    max_num = 906  # Default starting point
    for f in docs_dir.glob("*c-*.md"):
        match = re.match(r"^(\d+)c-", f.name)
        if match:
            num = int(match.group(1))
            max_num = max(max_num, num)

    return max_num + 1


def extract_commands_from_lld(lld_content: str) -> list[tuple[str, str]]:
    """Extract CLI commands from LLD content.

    Args:
        lld_content: Full LLD markdown content.

    Returns:
        List of (command, description) tuples. The LLD gives no description,
        so each is empty (#3075; it was the placeholder "Command from LLD").
    """
    commands = []

    # Look for code blocks with shell commands
    code_blocks = re.findall(r"```(?:bash|shell|sh)?\n(.*?)```", lld_content, re.DOTALL)
    for block in code_blocks:
        lines = block.strip().split("\n")
        for line in lines:
            line = line.strip()
            # Skip comments and empty lines
            if line.startswith("#") or not line:
                continue
            # Extract commands (simple heuristic)
            if any(line.startswith(cmd) for cmd in _COMMAND_WORDS):
                commands.append((line, ""))

    return commands[:10]  # Limit


def extract_usage_examples(lld_content: str) -> list[str]:
    """Extract usage examples from LLD content.

    Args:
        lld_content: Full LLD markdown content.

    Returns:
        List of usage example strings.
    """
    examples = []

    # Look for Example, Usage, or How to sections
    pattern = r"##?\s*(?:\d\.?\s*)?(?:Example|Usage|How to|Quick Start)\s*\n(.*?)(?=\n##?\s*|$)"
    matches = re.findall(pattern, lld_content, re.DOTALL | re.IGNORECASE)

    for match in matches:
        # Extract bullet points or numbered items
        items = re.findall(r"[-*]\s+(.+?)(?=\n[-*]|\n\n|$)", match)
        examples.extend([item.strip() for item in items[:5]])

    return examples


def _argparse_options(
    implementation_files: list[str] | None, repo_root: Path
) -> list[tuple[str, str]]:
    """The ``add_argument`` calls in the listed ``.py`` files, as table rows.

    The walk ``_addoption_flags`` (``nodes/implementation/parsers.py``) makes
    for pytest options, here for argparse ones (#3075). Each call with a
    string-constant positional name is a row: all those names, each in
    backticks, joined ``", "``, and its ``help=`` string (on one line, a
    pipe escaped) or an empty description; rows keep each file's source
    order. A relative path is read
    under ``repo_root``, an absolute one as given. A path not ending ``.py`` is
    not read, and a listed ``.py`` path with no file contributes nothing; with
    no row the documents say the options could not be derived.

    Raises:
        ValueError: naming the file and line, after an ERROR line, when a
            listed ``.py`` file does not parse: its options cannot be read,
            and "no options" would be a guess (ADR 0236, the
            ``_addoption_flags`` rule).
    """
    rows: list[tuple[str, str]] = []
    for listed in implementation_files or []:
        if not str(listed).endswith(".py"):
            continue
        path = Path(listed)
        if not path.is_absolute():
            path = repo_root / path
        if not path.is_file():
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            message = (
                f"{path} does not parse (line {exc.lineno}: {exc.msg}); its "
                f"argparse options cannot be read for the c/p documents"
            )
            _loud(message)
            raise ValueError(message) from exc
        found: list[tuple[int, int, str, str]] = []
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument"
            ):
                continue
            names = [
                arg.value for arg in node.args
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
            ]
            if not names:
                continue
            help_text = ""
            for keyword in node.keywords:
                if (
                    keyword.arg == "help"
                    and isinstance(keyword.value, ast.Constant)
                    and isinstance(keyword.value.value, str)
                ):
                    # One table row: whitespace runs, line breaks included,
                    # become one space and a pipe is escaped.
                    help_text = " ".join(keyword.value.value.split()).replace("|", "\\|")
            cell = ", ".join(f"`{name}`" for name in names)
            found.append((node.lineno, node.col_offset, cell, help_text))
        rows.extend((cell, help_text) for _, _, cell, help_text in sorted(found))
    return rows


def generate_cli_doc(
    tool_name: str,
    lld_content: str,
    issue_number: int,
    repo_root: Path,
    implementation_files: list[str] | None = None,
    *,
    doc_num: int,
) -> Path:
    """Generate CLI documentation (c document).

    Args:
        tool_name: Name of the CLI tool.
        lld_content: Full LLD markdown content.
        issue_number: GitHub issue number.
        repo_root: Repository root path.
        implementation_files: List of implementation file paths; the
            ``.py`` ones are read for the Common Options table (#3075).
        doc_num: The pair's shared number, taken once by the caller before
            either document exists and passed to both generators, so the c
            and p documents share it and each links to the other (#3074).

    Returns:
        Path to generated CLI doc.

    Raises:
        ValueError: naming the tool, the issue and what was searched, after
            an ERROR line and before anything is written, when the LLD shows
            no command (ADR 0236). The document used to carry an invented
            Quick Reference row and usage block in their place. Also, naming
            the file, when a listed ``.py`` file does not parse
            (``_argparse_options``).
    """
    # Extract info from LLD
    commands = extract_commands_from_lld(lld_content)
    if not commands:
        message = (
            f"the CLI document for {tool_name} (issue #{issue_number}) cannot be "
            f"written from its LLD: the LLD shows no command (searched: lines "
            f"of fenced shell blocks starting with {', '.join(_COMMAND_WORDS)})"
        )
        _loud(message)
        raise ValueError(message)

    # #3075: the options come from the implementation's add_argument calls;
    # the table held --help, --issue N and --auto for every tool.
    options = _argparse_options(implementation_files, repo_root)

    skills_dir = repo_root / "docs" / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)

    filename = tool_name.lower().replace(" ", "-").replace("/", "-")
    filename = re.sub(r"[^a-z0-9-]", "", filename)
    doc_path = skills_dir / f"{doc_num}c-{filename}-cli.md"

    # Build CLI doc content
    content_parts = [
        f"# {doc_num}c - {tool_name} CLI",
        "",
        f"**Purpose:** CLI reference for {tool_name} (Issue #{issue_number})",
        "",
        "---",
        "",
        "## Prerequisites",
        "",
        "- Python 3.11+",
        "- Poetry environment active",
        "- AssemblyZero installed",
        "",
        "---",
        "",
        "## Quick Reference",
        "",
        "*The LLD gives these commands without descriptions.*",
        "",
        "| Command | Description |",
        "|---------|-------------|",
    ]

    for cmd, desc in commands:
        # Truncate long commands
        cmd_display = cmd[:50] + "..." if len(cmd) > 50 else cmd
        content_parts.append(f"| `{cmd_display}` | {desc} |")

    content_parts.extend(["", "---", ""])

    content_parts.extend([
        "## Workflow",
        "",
        "### 1. Basic Usage",
        "",
        "```bash",
    ])

    for cmd, _ in commands[:3]:
        content_parts.append(cmd)

    content_parts.extend([
        "```",
        "",
        "### 2. Common Options",
        "",
    ])

    if options:
        content_parts.extend(["| Option | Description |", "|--------|-------------|"])
        content_parts.extend(f"| {names} | {desc} |" for names, desc in options)
    else:
        content_parts.append(_NO_OPTIONS)

    content_parts.extend([
        "",
        "---",
        "",
        "## Options Reference",
        "",
        "*See `--help` for full options.*",
        "",
        "---",
        "",
        "## See Also",
        "",
        f"- [{doc_num}p - {tool_name} Prompt]({doc_num}p-{filename}-prompt.md)",
        f"- [Issue #{issue_number}](https://github.com/issues/{issue_number})",
        "",
    ])

    doc_path.write_text("\n".join(content_parts), encoding="utf-8")
    return doc_path


def generate_prompt_doc(
    tool_name: str,
    lld_content: str,
    issue_number: int,
    repo_root: Path,
    implementation_files: list[str] | None = None,
    *,
    doc_num: int,
) -> Path:
    """Generate Prompt documentation (p document).

    Args:
        tool_name: Name of the tool.
        lld_content: Full LLD markdown content.
        issue_number: GitHub issue number.
        repo_root: Repository root path.
        implementation_files: List of implementation file paths; the
            ``.py`` ones are read for an ``--auto`` option (#3075).
        doc_num: The pair's shared number, the one ``generate_cli_doc`` was
            given (#3074).

    Returns:
        Path to generated Prompt doc.

    Raises:
        ValueError: naming the file, after an ERROR line and before anything
            is written, when a listed ``.py`` file does not parse
            (``_argparse_options``).
    """
    # #3075: the auto-mode query and tip are written only for a tool whose
    # implementation defines --auto; they were written for every tool.
    has_auto = any(
        "`--auto`" in names.split(", ")
        for names, _ in _argparse_options(implementation_files, repo_root)
    )

    skills_dir = repo_root / "docs" / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)

    filename = tool_name.lower().replace(" ", "-").replace("/", "-")
    filename = re.sub(r"[^a-z0-9-]", "", filename)
    doc_path = skills_dir / f"{doc_num}p-{filename}-prompt.md"

    # Extract usage examples from LLD
    examples = extract_usage_examples(lld_content)

    # Build Prompt doc content
    content_parts = [
        f"# {doc_num}p - {tool_name} Prompt",
        "",
        f"**Purpose:** Natural language guide for using {tool_name} with Claude (Issue #{issue_number})",
        "",
        "---",
        "",
        "## When to Use",
        "",
        "Use the **prompt method** when:",
        f"- You want Claude to guide you through {tool_name}",
        "- You need analysis or recommendations",
        "- The task has complex requirements",
        "",
        f"Use the **[CLI method]({doc_num}c-{filename}-cli.md)** when:",
        "- You know exactly what command to run",
        "- Token efficiency is important",
        "- Running in batch/automated mode",
        "",
        "---",
        "",
        "## Example Prompts",
        "",
        f"### Running {tool_name}",
        "",
        f'> "Run {tool_name.lower()} for issue #{issue_number}"',
        "",
    ]

    if examples:
        content_parts.extend([
            "### Additional Examples",
            "",
        ])
        for example in examples:
            content_parts.append(f"> \"{example}\"")
            content_parts.append("")

    content_parts.extend([
        "---",
        "",
        "## Natural Language Queries",
        "",
        "You can ask Claude:",
        "",
        f'- "What does {tool_name.lower()} do?"',
        '- "Show me the available options"',
    ])
    if has_auto:
        content_parts.append('- "Run in auto mode"')
    content_parts.extend([
        '- "What happened during the last run?"',
        "",
        "---",
        "",
        "## Tips",
        "",
        f"- Be specific about issue numbers when using {tool_name}",
    ])
    if has_auto:
        content_parts.append("- Use auto mode for unattended operation")
    content_parts.extend([
        "- Review the output for errors before proceeding",
        "",
        "---",
        "",
        "## See Also",
        "",
        f"- [{doc_num}c - {tool_name} CLI]({doc_num}c-{filename}-cli.md) - CLI reference",
        f"- [Issue #{issue_number}](https://github.com/issues/{issue_number})",
        "",
    ])

    doc_path.write_text("\n".join(content_parts), encoding="utf-8")
    return doc_path
