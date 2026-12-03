"""The paths a unified diff's file headers name (#4555).

A spec writes a change to an existing file as a git-style diff, and that
diff's file headers carry git's `a/` and `b/` prefixes. Read as words of the
text, `--- a/web/tests/x.test.ts` names `a/web/tests/x.test.ts`, a path no
project has: the implementation workflow's first node took it for a planned
test file and halted looking for its runner in a directory named `a`. This
module is the one reader of those headers for anything that reads planned
file paths out of a spec or an LLD.

The grammar is closed. A file header is a line, at column 0 as git writes
it, of exactly one of three forms:

    --- <name>
    +++ <name>
    diff --git <name> <name>

and in a text, a `---` line is a header only when the next line is a `+++`
header, and a `+++` line only when the line before is a `---` header: a
unified diff names its old file and its new one on two adjacent lines. A
`diff --git` line stands alone.

A <name> is `/dev/null`, which names no file, or a path. git writes a path
with one prefix, `a/` on the old side and `b/` on the new, and exactly one
leading `a/` or `b/` comes off. A path written without one (`--no-prefix`)
is kept as written. git C-quotes a name it will not print bare, and after
`---` and `+++` ends a name with a tab when it holds a space; a `diff -u`
header ends it with a tab and a timestamp. So after `---` or `+++` the name
runs to the first tab, and a name that holds a space with no tab after it is
not a header's.

Nothing else is a file header. Any other line, including a path under a
directory named `a` written anywhere but a header, is never altered.
"""

from __future__ import annotations

#: The three header forms, as the text that opens the line. Closed.
OLD_HEADER = "--- "
NEW_HEADER = "+++ "
GIT_HEADER = "diff --git "

#: The name a header gives for the side of a diff that has no file.
NO_FILE = "/dev/null"

#: git's side prefixes. Closed: exactly one of these comes off a path.
SIDE_PREFIXES = ("a/", "b/")


def git_unquoted(name: str) -> str:
    """A name as git printed it: `"..."` with C escapes when it holds a
    character git will not print bare, else the name itself."""
    if not (len(name) >= 2 and name.startswith('"') and name.endswith('"')):
        return name
    return (
        name[1:-1].encode("utf-8").decode("unicode_escape").encode("latin-1").decode("utf-8")
    )


def header_path(name: str) -> str | None:
    """The path a header's <name> names: one leading `a/` or `b/` off, or
    None for `/dev/null`, which names no file."""
    name = git_unquoted(name)
    if name == NO_FILE:
        return None
    for prefix in SIDE_PREFIXES:
        if name.startswith(prefix):
            return name[len(prefix):]
    return name


def _side_name(field: str) -> str | None:
    """The <name> of a `---` or `+++` header from what follows the marker,
    or None when the field is not one."""
    name, tab, _ = field.partition("\t")
    name = name.rstrip(" ")
    if not name or name.startswith(" "):
        return None
    if " " in name and not tab and not name.startswith('"'):
        return None
    return name


def _quoted_end(text: str) -> int:
    """The index just past the closing quote of the C-quoted name `text`
    opens with, or -1 when it has none."""
    index = 1
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == '"':
            return index + 1
        index += 1
    return -1


def _git_names(rest: str) -> tuple[str, str] | None:
    """The two <name>s of a `diff --git` header from what follows the marker,
    or None when they cannot be told apart.

    A quoted name ends at its closing quote. Two unquoted names are split
    where the line holds the same path twice (`a/P b/P`, or `P P` without
    prefixes), which is every header but a rename's; a rename's is split at
    its one ` b/`. A rename whose paths hold ` b/` themselves is ambiguous
    to git as well, and is not read.
    """
    if rest.startswith('"'):
        end = _quoted_end(rest)
        if end < 0 or rest[end:end + 1] != " ":
            return None
        return rest[:end], rest[end + 1:]
    if rest.endswith('"'):
        start = rest.rfind(' "')
        if start < 0:
            return None
        return rest[:start], rest[start + 1:]
    if len(rest) % 2 == 1:
        half = len(rest) // 2
        old, gap, new = rest[:half], rest[half], rest[half + 1:]
        if gap == " " and old and header_path(old) == header_path(new):
            return old, new
    if rest.startswith("a/") and rest.count(" b/") == 1:
        old, _, new = rest.partition(" b/")
        return old, "b/" + new
    return None


def header_paths(line: str) -> tuple[str, ...] | None:
    """The paths one diff file-header line names, or None when the line is
    not one. `--- /dev/null` is a header that names no path: ().

    This reads one line. Whether a `---` or `+++` line is a header in a text
    depends on its neighbour as well, which `with_header_paths` checks.
    """
    line = line.rstrip("\r")
    if line.startswith((OLD_HEADER, NEW_HEADER)):
        name = _side_name(line[len(OLD_HEADER):])
        if name is None:
            return None
        path = header_path(name)
        return () if path is None else (path,)
    if line.startswith(GIT_HEADER):
        names = _git_names(line[len(GIT_HEADER):])
        if names is None:
            return None
        paths: list[str] = []
        for name in names:
            path = header_path(name)
            if path is not None and path not in paths:
                paths.append(path)
        return tuple(paths)
    return None


#: Fence language tags that may hold unified diff headers (#4559). Closed.
_DIFF_FENCE_LANGS: frozenset[str] = frozenset({"", "diff", "patch"})


def _parse_opening_fence(line: str) -> tuple[str, int, int, bool] | None:
    """Parse a markdown fenced code block opener, or None (#4559).

    Returns ``(fence_char, fence_len, indent_spaces, is_diff_fence)``.
    Follows CommonMark: 3+ backticks (with no backtick in the info string)
    or 3+ tildes, preceded by zero or more spaces.
    """
    stripped_cr = line.rstrip("\r")
    indent = len(stripped_cr) - len(stripped_cr.lstrip(" "))
    rest = stripped_cr[indent:]
    if len(rest) < 3 or rest[0] not in ("`", "~"):
        return None
    ch = rest[0]
    fence_len = 0
    while fence_len < len(rest) and rest[fence_len] == ch:
        fence_len += 1
    if fence_len < 3:
        return None
    info = rest[fence_len:]
    if ch == "`" and "`" in info:
        return None
    tokens = info.strip().split()
    lang = tokens[0].lower() if tokens else ""
    return ch, fence_len, indent, lang in _DIFF_FENCE_LANGS


def _is_closing_fence(line: str, ch: str, fence_len: int) -> bool:
    """Whether ``line`` closes an open ``ch`` fence of length ``fence_len``."""
    rest = line.rstrip("\r").lstrip(" ")
    if len(rest) < fence_len or rest[0] != ch:
        return False
    count = 0
    while count < len(rest) and rest[count] == ch:
        count += 1
    return count >= fence_len and not rest[count:].strip()


def _dedent_up_to(line: str, limit: int) -> str:
    """Remove up to ``limit`` leading spaces from ``line`` (#4559)."""
    if limit <= 0:
        return line
    strip = 0
    while strip < limit and strip < len(line) and line[strip] == " ":
        strip += 1
    return line[strip:]


def _paired(
    effective: list[str],
    block_ids: list[int],
    allow_headers: list[bool],
    index: int,
) -> bool:
    """Whether the `---` or `+++` line at `index` has its other half beside
    it in the same block: a `---` header above a `+++` header."""
    line = effective[index]
    if line.startswith(OLD_HEADER):
        other = index + 1
        wanted = NEW_HEADER
    else:
        other = index - 1
        wanted = OLD_HEADER
    if not 0 <= other < len(effective):
        return False
    if not allow_headers[other] or block_ids[other] != block_ids[index]:
        return False
    if not effective[other].startswith(wanted):
        return False
    return header_paths(effective[other]) is not None


def with_header_paths(text: str) -> str:
    """`text` with each diff file-header line replaced by the paths it names,
    one per line, and every other line as it was.

    A reader of the text's words then sees `web/x.test.ts` where the header
    said `a/web/x.test.ts` or `b/web/x.test.ts`, and nothing where it said
    `/dev/null`.

    #4559: inside a fenced diff block indented under a markdown list item, up
    to the enclosing fence's leading spaces are stripped before applying the
    same closed grammar. Lines outside a fenced diff block are never dedented,
    and look-alike prose outside a fence (e.g. a lone `--- a/x.ts`) or inside
    a non-diff fence is left untouched.
    """
    lines = (text or "").split("\n")
    effective: list[str] = []
    block_ids: list[int] = []
    allow_headers: list[bool] = []

    open_fence: tuple[str, int, int, bool] | None = None
    current_block = 0
    next_block = 1

    for line in lines:
        if open_fence is None:
            parsed = _parse_opening_fence(line)
            if parsed is not None:
                open_fence = parsed
                current_block = next_block
                next_block += 1
                effective.append(line)
                block_ids.append(-1)
                allow_headers.append(False)
                continue
            effective.append(line)
            block_ids.append(0)
            allow_headers.append(True)
        else:
            ch, fence_len, fence_indent, is_diff = open_fence
            if _is_closing_fence(line, ch, fence_len):
                open_fence = None
                current_block = 0
                effective.append(line)
                block_ids.append(-1)
                allow_headers.append(False)
                continue
            if is_diff:
                effective.append(_dedent_up_to(line, fence_indent))
                block_ids.append(current_block)
                allow_headers.append(True)
            else:
                effective.append(line)
                block_ids.append(-1)
                allow_headers.append(False)

    out: list[str] = []
    for index, line in enumerate(lines):
        if not allow_headers[index]:
            out.append(line)
            continue
        candidate = effective[index]
        paths = header_paths(candidate)
        if (
            paths is not None
            and not candidate.startswith(GIT_HEADER)
            and not _paired(effective, block_ids, allow_headers, index)
        ):
            paths = None
        if paths is None:
            out.append(line)
        else:
            out.extend(paths)
    return "\n".join(out)
