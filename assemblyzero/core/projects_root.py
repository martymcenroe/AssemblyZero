"""Where this checkout is, and every Projects root the fleet keeps (#3609, #4773).

AssemblyZero runs unchanged on Windows and on Ubuntu (WSL), where the same
Projects tree is ``C:\\Users\\<user>\\Projects`` on one side and
``/mnt/c/Users/<user>/Projects`` on the other. Code therefore never writes a
root out: ``REPO_ROOT`` is taken from where this file sits.

The fleet keeps repositories under more than one Projects root (one on the
Windows drive, one on Ubuntu's own disk). Every root is listed in one setting,
a JSON object whose ``roots`` key is a list of absolute paths in Ubuntu's
spelling. That setting lives outside this public repository; the operator's
``~/.assemblyzero/config.json`` points at it with
``paths.projects_roots_file`` (``{"unix": ..., "windows": ...}``), which he
sets with ``tools/set_projects_roots_file.py``. With no pointer, the one root
is the checkout's parent, as before.

The same setting may hold ``live_copies``, naming for a repository held under
two roots the copy the operator named as the live one. ``live_copy``,
``locate_repo`` and ``repositories`` use that copy; they refuse a repository
under two roots when no copy is named, and refuse when the one named cannot be
used (#5110).

``PROJECTS_ROOTS`` (every root) and ``PROJECTS`` (the first) are read when they
are asked for, never at import: a tool that imports this module only for
``REPO_ROOT`` or ``spellings`` reads no config, and a broken pointer stops only
the tools that need the roots.

``spellings(path)`` gives the three ways a drive path is written in text the
fleet reads (handoffs, transcripts, CLAUDE.md files), for the few tools that
must recognise a path inside text rather than open one.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

#: The AssemblyZero checkout this module belongs to.
REPO_ROOT = Path(__file__).resolve().parents[2]

#: The operator's AssemblyZero config, whose paths.projects_roots_file points at
#: the fleet's roots setting. Read only when the roots are asked for.
CONFIG_PATH = Path.home() / ".assemblyzero" / "config.json"

#: The pointer's key under ``paths`` (``tools/assemblyzero_config.py`` names it too).
PROJECTS_ROOTS_FILE_KEY = "projects_roots_file"

#: The roots setting's optional key naming, for a repository held under more
#: than one root, the copy the operator named as the live one (#5110).
LIVE_COPIES_KEY = "live_copies"

#: The Ubuntu distribution Windows reaches through ``//wsl.localhost/<distro>``.
WSL_DISTRO = "Ubuntu"

#: What ``roots_source()`` says when no pointer is configured for this side.
DERIVED = "derived from AssemblyZero's location (no projects_roots_file configured)"


def _windows() -> bool:
    """True on Windows, where each root takes its Windows spelling."""
    return sys.platform == "win32"


def _side(windows: bool | None) -> bool:
    return _windows() if windows is None else windows


def spell_root(root: str, windows: bool) -> str:
    """One root from the setting (Ubuntu's spelling), as the given side writes it.

    On Ubuntu a root is used as written. On Windows ``/mnt/<d>/rest`` becomes
    ``<D>:/rest``, and any other absolute path is reached through WSL as
    ``//wsl.localhost/<WSL_DISTRO>/rest``.
    """
    if not windows:
        return root
    parts = root.split("/")
    if len(parts) >= 3 and parts[0] == "" and parts[1] == "mnt" and len(parts[2]) == 1 and parts[2].isalpha():
        return f"{parts[2].upper()}:/" + "/".join(parts[3:])
    return f"//wsl.localhost/{WSL_DISTRO}{root}"


def _setting_data(setting: Path) -> dict:
    """The roots setting as a JSON object, or RuntimeError naming the file and the reason."""

    def broken(reason: str) -> RuntimeError:
        return RuntimeError(f"the Projects roots setting {setting} {reason}")

    try:
        text = setting.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise broken("is not UTF-8 text") from e
    except OSError as e:
        raise broken(f"could not be read ({e.strerror or type(e).__name__})") from e
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise broken(f"is not valid JSON (line {e.lineno}, column {e.colno})") from e
    if not isinstance(data, dict):
        raise broken("is not a JSON object")
    return data


def _roots_as_written(setting: Path) -> list[str]:
    """The roots a setting lists, in Ubuntu's spelling, or RuntimeError naming the file and the reason."""

    def broken(reason: str) -> RuntimeError:
        return RuntimeError(f"the Projects roots setting {setting} {reason}")

    data = _setting_data(setting)
    if "roots" not in data:
        raise broken("has no 'roots' key")
    roots = data["roots"]
    if not isinstance(roots, list):
        raise broken("holds 'roots' that is not a list")
    if not roots:
        raise broken("holds 'roots' that is empty")
    seen: list[str] = []
    for entry in roots:
        if not isinstance(entry, str):
            raise broken(f"holds a root that is not a string: {entry!r}")
        if not entry.startswith("/"):
            raise broken(f"holds a root that is not an absolute path in Ubuntu's spelling: {entry!r}")
        normal = str(PurePosixPath(entry))
        if normal in seen:
            raise broken(f"names the root {normal} more than once")
        seen.append(normal)
    return seen


def read_roots_setting(setting: Path | str, windows: bool | None = None) -> list[Path]:
    """Read and validate a roots setting, and give its roots spelled for one side.

    ``windows`` picks the side; ``None`` is the side this runs on. A setting
    that cannot be read, is not JSON, or does not hold ``roots`` as a non-empty
    list of distinct absolute Ubuntu paths raises RuntimeError naming the file
    and the reason.
    """
    side = _side(windows)
    return [Path(spell_root(root, side)) for root in _roots_as_written(Path(setting))]


def projects_roots_file(windows: bool | None = None) -> Path | None:
    """The roots setting's path, from the config's ``paths.projects_roots_file``, for one side.

    ``None`` when the config file, the key, or this side's format (``unix`` on
    Ubuntu, ``windows`` on Windows) is absent; the other side's value is never
    used. A config that cannot be read, or a pointer that is not an object of
    absolute paths, raises RuntimeError naming the config file and the reason.
    """
    fmt = "windows" if _side(windows) else "unix"
    config = CONFIG_PATH

    def broken(reason: str) -> RuntimeError:
        return RuntimeError(f"{config} {reason}")

    if not config.exists():
        return None
    try:
        data = json.loads(config.read_text(encoding="utf-8"))
    except UnicodeDecodeError as e:
        raise broken("is not UTF-8 text, so paths.projects_roots_file cannot be read") from e
    except OSError as e:
        raise broken(f"could not be read ({e.strerror or type(e).__name__})") from e
    except json.JSONDecodeError as e:
        raise broken(
            f"is not valid JSON (line {e.lineno}, column {e.colno}), so paths.projects_roots_file cannot be read"
        ) from e
    if not isinstance(data, dict):
        raise broken("is not a JSON object, so paths.projects_roots_file cannot be read")
    paths = data.get("paths")
    if paths is None:
        return None
    if not isinstance(paths, dict):
        raise broken("holds 'paths' that is not an object; 'paths' must be an object")
    if PROJECTS_ROOTS_FILE_KEY not in paths:
        return None
    entry = paths[PROJECTS_ROOTS_FILE_KEY]
    where = f"paths.{PROJECTS_ROOTS_FILE_KEY}"
    if not isinstance(entry, dict):
        raise broken(f"holds {where} that is not an object; it must be an object like {{\"unix\": ...}}")
    if "unix" not in entry and "windows" not in entry:
        raise broken(f"holds {where} that carries neither 'windows' nor 'unix'")
    if fmt not in entry:
        return None
    value = entry[fmt]
    if not isinstance(value, str):
        raise broken(f"holds {where}.{fmt} that is not a string; it must be a string")
    if ".." in Path(value).parts:
        raise broken(f"holds {where}.{fmt} = {value}, which holds '..'")
    if not Path(value).is_absolute():
        raise broken(f"holds {where}.{fmt} = {value}, which is not an absolute path")
    return Path(value)


def _resolve(windows: bool | None) -> tuple[list[Path], str]:
    """(the roots for one side, where they came from)."""
    side = _side(windows)
    setting = projects_roots_file(side)
    if setting is None:
        return [REPO_ROOT.parent], DERIVED
    try:
        roots = read_roots_setting(setting, side)
    except RuntimeError as e:
        raise RuntimeError(
            f"{CONFIG_PATH} paths.{PROJECTS_ROOTS_FILE_KEY} names a broken setting: {e}"
        ) from e
    return roots, str(setting)


def projects_roots(windows: bool | None = None) -> list[Path]:
    """Every Projects root, in order, spelled for one side (``None``: this side).

    From the setting the pointer names when it is set; ``[REPO_ROOT.parent]``
    when it is not. A pointer that is set but broken raises RuntimeError naming
    the config file, the setting and the reason.
    """
    return _resolve(windows)[0]


def roots_source(windows: bool | None = None) -> str:
    """Where ``projects_roots()`` came from: the setting's path, or ``DERIVED``."""
    return _resolve(windows)[1]


def missing_roots(roots: list[Path] | list[str]) -> list[Path]:
    """The roots, in order, that are not an existing directory."""
    return [Path(root) for root in roots if not Path(root).is_dir()]


def _require_all(roots: list[Path]) -> None:
    missing = missing_roots(roots)
    if missing:
        raise RuntimeError(
            "a Projects root does not exist, so no root is walked: "
            + ", ".join(str(root) for root in missing)
            + "; restore it or take it out of the roots setting"
        )


def repositories(roots: list[Path] | list[str] | None = None) -> tuple[list[Path], dict[str, list[Path]]]:
    """Every primary checkout under every root, and every name held under more than one.

    Returns ``(found, twice)``. ``found`` lists each folder whose ``.git`` is a
    directory, in root order and sorted by name within a root. A name held
    under two or more roots is listed only by the copy the configured roots
    setting's ``live_copies`` names for it (#5110); with no entry it is left
    out, and ``twice`` maps it to the roots holding it: no tool judges it until
    the operator removes one copy or names the live one.

    ``roots`` defaults to ``projects_roots()``; with no pointer configured, one
    line saying so goes to stderr. Any missing root raises RuntimeError naming
    every missing root before anything is listed. A ``live_copies`` entry for a
    name held twice that cannot be used raises LiveCopyRefused naming the
    reason, before anything is listed: no copy is chosen by guess. The entries
    are read whenever every root searched is one of the configured setting's
    roots, passed or not (most callers pass them); over other roots a name held
    twice stays in ``twice`` as before.
    """
    if roots is None:
        given, source = _resolve(None)
        if source == DERIVED:
            print(f"one Projects root in use: {given[0]} ({source})", file=sys.stderr)
    else:
        given = [Path(root) for root in roots]
    _require_all(given)
    per_root: list[list[Path]] = []
    held: dict[str, list[Path]] = {}
    for root in given:
        here = sorted(
            (child for child in root.iterdir() if child.is_dir() and (child / ".git").is_dir()),
            key=lambda child: child.name,
        )
        per_root.append(here)
        for child in here:
            held.setdefault(child.name, []).append(root)
    held_twice = {name: where for name, where in held.items() if len(where) > 1}
    setting = _setting_for(given) if held_twice else None
    twice: dict[str, list[Path]] = {}
    chosen: dict[str, Path] = {}
    for name, where in held_twice.items():
        copies = [root / name for root in given if (root / name).exists()]
        live = _chosen_copy(name, copies, setting)
        if live is None:
            twice[name] = where
        else:
            chosen[name] = live
    found = [
        child
        for here in per_root
        for child in here
        if child.name not in twice and chosen.get(child.name, child) == child
    ]
    return found, twice


def locate_repo(name: str, roots: list[Path] | list[str] | None = None) -> Path:
    """The one path holding ``name`` under the roots.

    Held under one root: that path. Under none: ``roots[0] / name``, so a
    caller's own missing-repository check still speaks. Under more than one:
    the copy the configured roots setting's ``live_copies`` names (#5110);
    with no entry, DuplicateCopies naming every copy, and with an entry that
    cannot be used, LiveCopyRefused naming the reason. A missing root raises
    too, since a second copy could be under it. The entries are read whenever
    every root searched is one of the configured setting's roots, passed or not
    (most callers pass them); over other roots a duplicate is refused as before.
    """
    given = projects_roots() if roots is None else [Path(root) for root in roots]
    _require_all(given)
    copies = [root / name for root in given if (root / name).exists()]
    if len(copies) > 1:
        return live_copy(name, copies, _setting_for(given))
    return copies[0] if copies else given[0] / name


def _setting_for(given: list[Path]) -> Path | None:
    """The configured roots setting, when every root in ``given`` is one of its roots (#5110).

    Its ``live_copies`` names copies under its own roots, so a lookup over
    other roots (a test's, or a tool's ``--root``) reads none and refuses a
    repository under two of them as before. A setting that cannot be read
    raises RuntimeError naming the file and the reason.
    """
    setting = projects_roots_file()
    if setting is None:
        return None
    configured = read_roots_setting(setting)
    if all(any(_same_folder(root, mine) for mine in configured) for root in given):
        return setting
    return None


class DuplicateCopies(RuntimeError):
    """A repository is under more than one root and no live copy of it is named (#4779, #5110)."""


class LiveCopyRefused(RuntimeError):
    """The live_copies entry for a repository cannot be used, so no copy is chosen (#5110)."""


def live_copy_named(setting: Path | str, name: str, windows: bool | None = None) -> Path | None:
    """The copy of ``name`` the roots setting's ``live_copies`` names, spelled for one side (#5110).

    ``live_copies`` is optional. It maps a repository name to an object whose
    ``path`` is the live copy, an absolute path in Ubuntu's spelling (its
    ``word`` says where the operator's word for the entry is recorded). Gives
    ``None`` when the setting has no ``live_copies`` or no entry for ``name``.
    A ``live_copies`` that is not an object, or an entry for ``name`` without
    such a ``path``, raises LiveCopyRefused naming the file and the reason;
    the entries for other names are not judged. A setting that cannot be read
    raises RuntimeError.
    """
    where = Path(setting)

    def refused(reason: str) -> LiveCopyRefused:
        return LiveCopyRefused(f"the Projects roots setting {where} {reason}")

    data = _setting_data(where)
    if LIVE_COPIES_KEY not in data:
        return None
    live = data[LIVE_COPIES_KEY]
    if not isinstance(live, dict):
        raise refused(f"holds '{LIVE_COPIES_KEY}' that is not an object")
    if name not in live:
        return None
    entry = live[name]
    if not isinstance(entry, dict):
        raise refused(f"holds a {LIVE_COPIES_KEY} entry for {name} that is not an object")
    path = entry.get("path")
    if not isinstance(path, str):
        raise refused(f"holds a {LIVE_COPIES_KEY} entry for {name} with no 'path' string")
    if not path.startswith("/"):
        raise refused(
            f"holds a {LIVE_COPIES_KEY} entry for {name} whose path {path!r} is not an absolute path in Ubuntu's spelling"
        )
    if ".." in PurePosixPath(path).parts:
        raise refused(f"holds a {LIVE_COPIES_KEY} entry for {name} whose path {path!r} holds '..'")
    return Path(spell_root(str(PurePosixPath(path)), _side(windows)))


def _same_folder(one: Path, other: Path) -> bool:
    return os.path.normcase(str(Path(one).resolve())) == os.path.normcase(str(Path(other).resolve()))


def live_copy(
    name: str,
    copies: list[Path],
    setting: Path | str | None,
    windows: bool | None = None,
) -> Path:
    """The one copy of ``name`` to use when ``copies`` holds more than one (#5110).

    ``copies`` are the copies found under the roots; ``setting`` is the roots
    setting, or ``None`` when no setting is configured. The copy the setting's
    ``live_copies`` names is used. No setting, or no entry for ``name``:
    DuplicateCopies naming every copy, as #4779 refuses. An entry that is
    malformed, names a folder that is not one of ``copies``, or names one with
    no ``.git`` folder: LiveCopyRefused naming the entry and the reason. No
    copy is ever chosen by guess.
    """
    chosen = _chosen_copy(name, copies, setting, windows)
    if chosen is None:
        raise DuplicateCopies(
            f"the repository {name} is under more than one Projects root: "
            + ", ".join(str(copy) for copy in copies)
            + f"; the Projects roots setting names no live copy of it under {LIVE_COPIES_KEY}"
        )
    return chosen


def _chosen_copy(
    name: str,
    copies: list[Path],
    setting: Path | str | None,
    windows: bool | None = None,
) -> Path | None:
    """The copy of ``name`` the setting names, ``None`` when it names none, or LiveCopyRefused (#5110)."""
    listed = ", ".join(str(copy) for copy in copies)
    named = None if setting is None else live_copy_named(setting, name, windows)
    if named is None:
        return None
    matches = [copy for copy in copies if _same_folder(copy, named)]
    if not matches:
        raise LiveCopyRefused(
            f"the Projects roots setting {setting} names {named} under {LIVE_COPIES_KEY} as the live copy of "
            f"{name}, which is not one of the copies found ({listed}); no copy is chosen"
        )
    chosen = matches[0]
    if not (chosen / ".git").is_dir():
        raise LiveCopyRefused(
            f"the Projects roots setting {setting} names {named} under {LIVE_COPIES_KEY} as the live copy of "
            f"{name}, which is not a git checkout (no .git folder); no copy is chosen"
        )
    return chosen


def __getattr__(name: str):
    """``PROJECTS_ROOTS`` and ``PROJECTS``, read from the config on every access (PEP 562)."""
    if name == "PROJECTS_ROOTS":
        return projects_roots()
    if name == "PROJECTS":
        return projects_roots()[0]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def spellings(path: Path | str = REPO_ROOT.parent) -> dict[str, str]:
    """The Windows, Git Bash and WSL spellings of ``path``.

    A drive path (``C:\\...``, ``/c/...`` or ``/mnt/c/...``) yields all three:
    ``{"windows": "C:\\\\a\\\\b", "git_bash": "/c/a/b", "wsl": "/mnt/c/a/b"}``.
    A path on no drive (an ext4 home, a CI runner) has one spelling, so all
    three keys hold the POSIX path. The default is the checkout's parent, read
    without the config.
    """
    text = str(path).replace("\\", "/")
    drive, rest = "", ""
    if len(text) >= 2 and text[1] == ":" and text[0].isalpha():
        drive, rest = text[0], text[2:]
    elif text.startswith("/mnt/") and len(text) >= 6 and text[5].isalpha() and text[6:7] in ("", "/"):
        drive, rest = text[5], text[6:]
    elif len(text) >= 2 and text[0] == "/" and text[1].isalpha() and text[2:3] in ("", "/"):
        drive, rest = text[1], text[2:]
    if not drive:
        posix = str(PurePosixPath(text))
        return {"windows": posix, "git_bash": posix, "wsl": posix}
    rest = rest.rstrip("/") or ""
    letter = drive.lower()
    return {
        "windows": str(PureWindowsPath(f"{drive.upper()}:{rest or '/'}")),
        "git_bash": f"/{letter}{rest}",
        "wsl": f"/mnt/{letter}{rest}",
    }


def _cli(argv: list[str] | None = None) -> int:
    """Print configured Projects roots, one per line, for shell tools (#4774)."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Print configured Projects roots, one per line.",
    )
    parser.add_argument(
        "--require-all",
        action="store_true",
        help="Fail with exit 1 if any configured Projects root does not exist.",
    )
    args = parser.parse_args(argv)
    try:
        roots = projects_roots()
        if args.require_all:
            _require_all(roots)
    except RuntimeError as exc:
        raise SystemExit(f"ERROR: {exc}") from exc
    for root in roots:
        print(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
