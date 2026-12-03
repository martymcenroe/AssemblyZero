"""Throw the Claude spend lock, in either direction (#3616).

The operator throws it week by week as his Anthropic quota exhausts, and he
does not edit files by hand. The lock has two halves:

- three entries in ``permissions.deny`` of ``~/.claude/settings.json``, which
  make Claude Code refuse a nested ``claude`` with a prompt flag from any
  agent's Bash;
- the file ``~/.claude/claude-spend.lock``, whose presence the shell guard and
  the AssemblyZero workflow read (#3615).

Dry run by default: the exact settings diff is printed and nothing is written.
``--apply`` writes, after copying the current settings to ``~/.claude/backups/``.
Nothing else in the settings file is touched.

On a machine with both Windows and WSL, every mode acts on both homes, the
running side's and the other side's, so a lock thrown on either side binds both
(#4230). The homes come from ``assemblyzero.core.seats.claude_homes``, the same
list the workflow reads.

    poetry run python tools/claude_spend_lock.py --status
    poetry run python tools/claude_spend_lock.py --lock --apply
    poetry run python tools/claude_spend_lock.py --unlock --apply
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

from assemblyzero.core import alert
from assemblyzero.core.seats import LOCK_NAME, UNTIL_PREFIX, claude_homes, lock_until

SETTINGS = Path.home() / ".claude" / "settings.json"
LOCK_FILE = Path.home() / ".claude" / "claude-spend.lock"
BACKUP_DIR = Path.home() / ".claude" / "backups"

DENY_ENTRIES = (
    "Bash(claude -p:*)",
    "Bash(claude --print:*)",
    "Bash(claude --prompt:*)",
)

LOCK_TEXT = (
    "Placed by tools/claude_spend_lock.py (AssemblyZero #3616). While this file\n"
    "exists, no nested claude -p / --print / --prompt runs from any agent, and\n"
    "the AssemblyZero workflow refuses any claude: seat (#3615). Lift it with:\n"
    "    poetry run python tools/claude_spend_lock.py --unlock --apply\n"
)

EXIT_OK = 0
EXIT_BAD_JSON = 2
EXIT_VERIFY = 3


def render(obj: dict) -> str:
    """The settings text this tool writes: two-space JSON, one trailing newline."""
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def load(settings: Path) -> tuple[dict, str]:
    text = settings.read_text(encoding="utf-8")
    return json.loads(text), text


def deny_list(obj: dict) -> list:
    permissions = obj.setdefault("permissions", {})
    deny = permissions.setdefault("deny", [])
    if not isinstance(deny, list):
        raise TypeError("permissions.deny is not a list")
    return deny


def present(deny: list) -> list[str]:
    return [entry for entry in DENY_ENTRIES if entry in deny]


def with_lock(obj: dict) -> dict:
    """A copy of ``obj`` with the three entries appended to the deny list."""
    new = json.loads(json.dumps(obj))
    deny = deny_list(new)
    for entry in DENY_ENTRIES:
        if entry not in deny:
            deny.append(entry)
    return new


def without_lock(obj: dict) -> dict:
    """A copy of ``obj`` with exactly the three entries removed."""
    new = json.loads(json.dumps(obj))
    deny = deny_list(new)
    deny[:] = [entry for entry in deny if entry not in DENY_ENTRIES]
    return new


def status_report(settings: Path, lock_file: Path) -> tuple[list[str], bool]:
    """Return (status_lines, had_error) for one Claude home."""
    lines = []
    had_error = False
    try:
        obj, _ = load(settings)
        found = present(deny_list(obj))
        lines.append(f"settings deny entries: {len(found)} of {len(DENY_ENTRIES)} present ({settings})")
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        had_error = True
        cause = f"settings deny entries: unreadable ({settings}: {type(exc).__name__}: {exc})"
        lines.append(cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="Claude settings unreadable under --status",
            where="tools/claude_spend_lock.py:status_report",
            cause=cause,
            consequence="spend-lock status check will exit non-zero",
        )
    lines.append(
        f"lock file: {'present' if lock_file.is_file() else 'absent'} ({lock_file})"
    )
    if lock_file.is_file():
        # #4229: when it was thrown, when it lifts, and whether it binds now.
        thrown = datetime.fromtimestamp(lock_file.stat().st_mtime).astimezone()
        until = lock_until(lock_file.read_text(encoding="utf-8", errors="replace"))
        lifts = until.astimezone().strftime("%Y-%m-%d %I:%M %p %Z") if until else "only when lifted by hand"
        binding = "binding" if until is None or datetime.now(UTC) < until else "expired, not binding"
        lines.append(f"  thrown {thrown.strftime('%Y-%m-%d %I:%M %p %Z')}; lifts {lifts}; now {binding}")
    return lines, had_error


def status_lines(settings: Path, lock_file: Path) -> list[str]:
    lines, _ = status_report(settings, lock_file)
    return lines


def lock_text(until: datetime | None) -> str:
    """The lock file's text: the explanation, and the lift time when there is one (#4229)."""
    return LOCK_TEXT + (f"{UNTIL_PREFIX} {until.isoformat()}\n" if until else "")


def parse_until(value: str) -> datetime:
    """`YYYY-MM-DD HH:MM`, read as this machine's local time (US Central here), made aware."""
    try:
        naive = datetime.strptime(value.strip(), "%Y-%m-%d %H:%M")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"--until wants 'YYYY-MM-DD HH:MM' (local time): {exc}") from exc
    return naive.astimezone()


def backup(settings: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"{settings.name}.bak-{stamp}"
    target.write_bytes(settings.read_bytes())
    return target


def is_readonly(path: Path) -> bool:
    return not path.stat().st_mode & stat.S_IWUSR


def make_writable(path: Path) -> None:
    os.chmod(path, path.stat().st_mode | stat.S_IWUSR)


def make_readonly(path: Path) -> None:
    os.chmod(path, path.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def write_settings(settings: Path, text: str) -> None:
    """Stage beside the file, verify the staged text parses, then replace.

    The hook deploy leaves ``settings.json`` read-only on purpose, and Windows
    refuses a rename over a read-only file (#3618), so the write bit is cleared
    for the replace and the state the file had is restored afterwards. A stale
    ``.tmp`` from an earlier failed run is overwritten, and on any failure the
    ``.tmp`` is removed before the error reaches the caller.
    """
    tmp = settings.with_name(settings.name + ".tmp")
    readonly = is_readonly(settings)
    try:
        tmp.write_text(text, encoding="utf-8")
        json.loads(tmp.read_text(encoding="utf-8"))
        if readonly:
            make_writable(settings)
        os.replace(tmp, settings)
    except BaseException:
        if tmp.exists():
            tmp.unlink()
        raise
    finally:
        if readonly and settings.exists() and not is_readonly(settings):
            make_readonly(settings)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Throw the Claude spend lock, in either direction.")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--lock", action="store_true", help="add the deny entries and create the lock file")
    mode.add_argument("--unlock", action="store_true", help="remove the deny entries and delete the lock file")
    mode.add_argument("--status", action="store_true", help="report both halves and exit")
    ap.add_argument("--apply", action="store_true", help="write; without it, print what would change")
    ap.add_argument(
        "--until", type=parse_until, default=None,
        help="with --lock: 'YYYY-MM-DD HH:MM' local time, the weekly reset; the lock stops binding then (#4229)",
    )
    ap.add_argument("--settings", type=Path, default=None)
    ap.add_argument("--lock-file", type=Path, default=None)
    ap.add_argument("--backup-dir", type=Path, default=None)
    ap.add_argument(
        "--claude-home", type=Path, action="append", default=[],
        help="a ~/.claude directory to act on; repeatable. Default: every home this machine has (#4230)",
    )
    args = ap.parse_args(argv)
    if args.until is not None and not args.lock:
        ap.error("--until goes with --lock")

    targets = targets_for(args)
    if args.status:
        any_error = False
        for settings, lock_file, _ in targets:
            lines, had_error = status_report(settings, lock_file)
            any_error = any_error or had_error
            for line in lines:
                print(line)
        return EXIT_BAD_JSON if any_error else EXIT_OK

    for settings, lock_file, backup_dir in targets:
        if len(targets) > 1:
            print(f"\n== {settings.parent} ==")
        rc = run_one(args.lock, args.apply, settings, lock_file, backup_dir, args.until)
        if rc != EXIT_OK:
            msg = f"ERROR: spend-lock failed for {settings.parent} (rc={rc}); stopping before remaining homes"
            print(msg, file=sys.stderr)
            alert.alert_operator(
                what="Claude spend-lock stopped after home failure",
                where="tools/claude_spend_lock.py:main",
                cause=msg,
                consequence=f"stopped without mutating remaining homes; exited {rc}",
            )
            return rc
    return EXIT_OK


def targets_for(args: argparse.Namespace) -> list[tuple[Path, Path, Path]]:
    """(settings, lock file, backup dir) for each home to act on.

    Explicit --settings/--lock-file/--backup-dir name one home, as before. Otherwise
    each --claude-home, or by default every home the machine has: the running side's
    and the other side's (#4230), so a lock thrown on either side binds both.
    """
    if args.settings or args.lock_file or args.backup_dir:
        return [(args.settings or SETTINGS, args.lock_file or LOCK_FILE, args.backup_dir or BACKUP_DIR)]
    homes = args.claude_home or claude_homes()
    return [(h / "settings.json", h / LOCK_NAME, h / "backups") for h in homes]


def run_one(
    lock: bool, apply: bool, settings: Path, lock_file: Path, backup_dir: Path, until: datetime | None = None
) -> int:
    try:
        obj, text = load(settings)
        deny_list(obj)
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        msg = f"REFUSED: {settings} is not usable JSON ({exc}); nothing written"
        print(msg)
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="Claude spend-lock refused unusable settings.json",
            where="tools/claude_spend_lock.py:run_one",
            cause=msg,
            consequence="nothing written; returned EXIT_BAD_JSON",
        )
        return EXIT_BAD_JSON

    new = with_lock(obj) if lock else without_lock(obj)
    new_text = render(new)
    settings_changed = new != obj
    wanted = lock_text(until)
    if lock:
        # #4229: re-throwing with a different lift time rewrites the file.
        lock_changed = not lock_file.is_file() or lock_file.read_text(encoding="utf-8") != wanted
    else:
        lock_changed = lock_file.is_file()

    if not settings_changed and not lock_changed:
        print(f"already {'locked' if lock else 'unlocked'}; nothing to change")
        return EXIT_OK

    if settings_changed:
        print("settings.json change:")
        for line in difflib.unified_diff(
            text.splitlines(), new_text.splitlines(),
            "settings.json (now)", "settings.json (after)", lineterm="", n=2,
        ):
            print(line)
    if lock_changed:
        print(f"lock file: {'create' if lock else 'delete'} {lock_file}")

    if not apply:
        print("\nDry run. Add --apply to do it.")
        return EXIT_OK

    if settings_changed:
        saved = backup(settings, backup_dir)
        try:
            write_settings(settings, new_text)
        except OSError as exc:
            msg = f"FAILED: could not replace {settings} ({exc}); it is unchanged; backup at {saved}"
            print(msg)
            print(f"ERROR: {msg}", file=sys.stderr)
            alert.alert_operator(
                what="Claude spend-lock failed replacing settings.json",
                where="tools/claude_spend_lock.py:run_one",
                cause=msg,
                consequence="settings.json unchanged; returned EXIT_VERIFY",
            )
            return EXIT_VERIFY
        check, _ = load(settings)
        if check != new:
            msg = f"FAILED: {settings} did not read back as written; backup at {saved}"
            print(msg)
            print(f"ERROR: {msg}", file=sys.stderr)
            alert.alert_operator(
                what="Claude spend-lock settings.json read-back mismatch",
                where="tools/claude_spend_lock.py:run_one",
                cause=msg,
                consequence="settings.json read-back verification failed; returned EXIT_VERIFY",
            )
            return EXIT_VERIFY
        print(f"updated {settings}; backup at {saved}")
    if lock_changed:
        try:
            if lock:
                lock_file.write_text(wanted, encoding="utf-8")
                lifts = f"; lifts {until.strftime('%Y-%m-%d %I:%M %p %Z')}" if until else ""
                print(f"created {lock_file}{lifts}")
            else:
                lock_file.unlink()
                print(f"deleted {lock_file}")
        except OSError as exc:
            action = "create" if lock else "delete"
            msg = (
                f"ERROR: HALF-LOCKED STATE — settings half ({settings}, changed={settings_changed}) "
                f"completed, but failed to {action} lock-file half ({lock_file}): {type(exc).__name__}: {exc}"
            )
            print(msg, file=sys.stderr)
            alert.alert_operator(
                what="Claude spend-lock half-applied (lock file update failed)",
                where="tools/claude_spend_lock.py:run_one",
                cause=msg,
                consequence="settings.json and claude-spend.lock are out of sync; exited 1",
            )
            return 1
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
