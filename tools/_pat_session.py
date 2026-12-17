"""In-process classic PAT decryption.

Issue #959.

The classic Personal Access Token (admin-scope) is required for fleet-wide
operations like updating branch protection. Earlier patterns exposed it via
either `gh auth` storage or the child process's environment block, both of
which are readable by other same-user processes.

This module decrypts the PAT inside the calling Python process and yields
it as a local heap variable inside a context-manager scope. Callers are
expected to consume it via `requests` (Authorization: Bearer header)
directly — never set os.environ, never pass via subprocess argv, never log.

When the `with` block exits, the local binding is deleted. Python strings
are immutable so the bytes may persist in the heap until garbage collection;
the primary protection is process scope (the OS reclaims the address space
when the script exits, well before any neighbor agent could observe it).

Module contract (what this code needs to exist and hold):
    - `~/.secrets/classic-pat.gpg` — a gpg symmetric-encrypted file whose
      decrypted content is the token on a single line (a trailing newline
      is tolerated and stripped).
    - gpg-agent passphrase caching DISABLED (`default-cache-ttl 0`,
      `max-cache-ttl 0` in ~/.gnupg/gpg-agent.conf, then
      `gpgconf --kill gpg-agent`). While a passphrase is cached, ANY
      same-user process can silently decrypt the file — TTL=0 forces
      every decrypt to surface pinentry, making a sibling's attempt
      visible. This is a hard precondition, not a tuning suggestion.
    - `~/.secrets/labels.json`, optional (#5115): non-secret metadata naming
      each encrypted file's number on the operator's master worksheet. When
      it has an entry for the file, the box, the banner and an `Unlocked`
      line give `#NN <label>` and `Created <YYYY-MM-DD>.`; absent, or with no
      entry for the file, the box keeps its plain text. Present but unreadable
      or not the shape _read_labels accepts, the box keeps its plain text and
      the refusal reaches alert_operator.

Creating and ROTATING that file is an operator procedure and is
deliberately not documented here — it lives in the operator's private
rotation runbook, alongside the token-scope, verification, revocation,
and residue-destruction steps.

REQUIRED operational rule:
    The user runs scripts that import this module, in their own terminal:
    Git Bash on Windows, or a WSL terminal on Ubuntu (#4179).
    NEVER let an agent (Claude Code, Codex, Gemini) invoke them via its
    Bash tool — the spawned Python process becomes the agent's child and
    its heap is theoretically readable by the agent for the seconds the
    PAT is in scope.
"""

from __future__ import annotations

import calendar
import json
import os
import stat
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from assemblyzero.core import alert

DEFAULT_PAT_PATH: Path = Path.home() / ".secrets" / "classic-pat.gpg"
DEFAULT_CERBERUS_PEM_PATH: Path = Path.home() / ".secrets" / "cerberus-pem.gpg"
DEFAULT_PR_SENTINEL_APP_PATH: Path = Path.home() / ".secrets" / "pr-sentinel-app.gpg"
# No limit on the passphrase wait (#4204). gpg waits inside pinentry for the
# operator, and a timeout killed his run under him after three minutes. A
# prompt that never reached him fails at once (PinentryUnavailable, #4135);
# anything else he ends himself with Ctrl-C. The law: no timeouts that
# override the human.
GPG_TIMEOUT_S: int | None = None
MAX_GPG_ATTEMPTS: int = 5

# Human names for each secret this module decrypts (#1853). The operator holds
# several DISTINCT passphrases; gpg's pinentry dialog names neither the secret
# nor the operation, so without an announcement the prompt is ambiguous and a
# wrong guess burns a retry. These are display strings only -- never secret
# material.
SECRET_CLASSIC_PAT: str = "GitHub classic PAT (admin scope)"
SECRET_CERBERUS_PEM: str = "Cerberus App private key (PEM)"
SECRET_PR_SENTINEL_APP: str = "pr-sentinel App credential (App ID + PEM)"

# The operator's master worksheet numbers each secret on paper (#5115). This
# file maps an encrypted file's name, or a key ID, to that number, the paper's
# label and the day the paper was made:
#     {"<file name or key id>": {"num": 3, "label": "...", "created": "YYYY-MM-DD"}}
# Metadata only, never secret material. It is read strictly, with the standard
# library alone; any other shape and the box keeps the text it had without it.
DEFAULT_LABELS_PATH: Path = Path.home() / ".secrets" / "labels.json"
LABELS_MAX_BYTES: int = 64 * 1024
LABEL_MAX_CHARS: int = 80
LABEL_KEY_MAX_CHARS: int = 255
WORKSHEET_NUM_MIN: int = 1
WORKSHEET_NUM_MAX: int = 999
_LABEL_ENTRY_KEYS: frozenset[str] = frozenset({"num", "label", "created"})

# The gpg stderr phrases that mean pinentry never reached the operator, so no
# passphrase was asked for and a retry cannot help (#4135). Closed set, taken
# from gpg's own messages: the agent could not start pinentry, or pinentry
# found no terminal. On Ubuntu, pinentry-curses fails this way under a script
# that detached its stdin without first recording the terminal in GPG_TTY,
# as new_repo.py does (#4179).
GPG_NO_PROMPT_PHRASES: tuple[str, ...] = (
    "problem with the agent",
    "Inappropriate ioctl for device",
    "No pinentry",
)


class PinentryUnavailable(RuntimeError):
    """gpg could not show its passphrase prompt; nothing was asked (#4135).

    A RuntimeError, so every caller that handles a failed decrypt still
    handles this one; callers that tell the operator to retype a passphrase
    check for it first.
    """


class GpgAgentTimeout(RuntimeError):
    """gpg-agent timed out waiting for the passphrase prompt (#4188).

    Not a PinentryUnavailable: the same pinentry may have just worked, and
    the failure does not prove nothing was asked of the operator. Still a
    RuntimeError so callers that handle decrypt failures catch it.
    """


def _is_agent_timeout(stderr: str) -> bool:
    """True when gpg or gpg-agent reported a Timeout (#4188)."""
    low = stderr.lower()
    return "timeout" in low and (
        "problem with the agent" in low
        or "pinentry" in low
        or "gpg-agent" in low
        or low.lstrip().startswith("err ")
    )


def _stop_if_no_prompt(stderr: str, secret_name: str) -> None:
    """Stop immediately on a gpg-agent timeout (#4188) or missing pinentry (#4135).

    Retrying such a failure only repeats it: on 2026-10-07 five "attempts"
    failed on Ubuntu without the operator ever seeing a prompt, and the
    final message told him to retype a passphrase he was never asked for.
    A gpg-agent Timeout is distinguished from a missing pinentry (#4188) so
    the operator is told it timed out and to run the step again, never told
    to check `pinentry-program` or that nothing was asked of him.
    """
    if _is_agent_timeout(stderr):
        msg = (
            f"gpg-agent timed out during the passphrase prompt for the {secret_name}. "
            f"gpg said: {stderr}\n"
            "Run this step again."
        )
        alert.alert_operator(
            what=f"prompt for passphrase ({secret_name})",
            where="tools/_pat_session.py _stop_if_no_prompt",
            cause=f"gpg-agent timeout: {stderr}",
            consequence="decrypt aborted immediately without retrying",
        )
        raise GpgAgentTimeout(msg)
    if any(phrase in stderr for phrase in GPG_NO_PROMPT_PHRASES):
        msg = (
            f"gpg could not show the passphrase prompt for the {secret_name}; "
            f"nothing was asked of you. gpg said: {stderr}\n"
            + _no_prompt_advice()
        )
        alert.alert_operator(
            what=f"prompt for passphrase ({secret_name})",
            where="tools/_pat_session.py _stop_if_no_prompt",
            cause=f"pinentry unavailable: {stderr}",
            consequence="decrypt aborted immediately without retrying",
        )
        raise PinentryUnavailable(msg)


def _no_prompt_advice() -> str:
    """Why gpg found nowhere to prompt, and what to do about it (#4179).

    On Ubuntu, pinentry-curses draws in the terminal GPG_TTY names, or else
    the one on gpg's stdin. A script that closes its stdin (new_repo.py,
    #1806) records the terminal in GPG_TTY first, so a run with neither had
    no terminal to begin with.
    """
    if sys.platform == "win32":
        return (
            "gpg-agent could not start its pinentry dialog. Restart the agent "
            "with `gpgconf --kill gpg-agent` and run this again."
        )
    terminal = _terminal()
    if not terminal:
        return (
            "This run has no terminal, so a terminal pinentry has nowhere to "
            "draw the prompt: it was started from cron, a background job or a "
            "pipe. Run it from an interactive terminal."
        )
    return (
        f"gpg was given the terminal {terminal} and still could not show the "
        "prompt there. Check that the pinentry-program set in "
        "~/.gnupg/gpg-agent.conf, if any, is installed, restart the agent "
        "with `gpgconf --kill gpg-agent`, and run this again."
    )


def _terminal() -> str | None:
    """The terminal the passphrase box is drawn in: GPG_TTY, else stdin's.

    new_repo.py records GPG_TTY before it detaches stdin (#4179), so the
    name survives the detach. None when the run has no terminal.
    """
    terminal = os.environ.get("GPG_TTY")
    if not terminal and os.isatty(0):
        try:
            terminal = os.ttyname(0)
        except OSError:
            pass
    return terminal or None


class WorksheetEntry(NamedTuple):
    """One secret's line on the operator's master worksheet (#5115)."""

    num: int
    label: str
    created: str

    @property
    def heading(self) -> str:
        """`#NN <label>`, as the paper numbers it."""
        return f"#{self.num:02d} {self.label}"

    @property
    def created_line(self) -> str:
        return f"Created {self.created}."


class _LabelsRejected(Exception):
    """The labels file is not the shape it must be.

    `reason` is one of the fixed phrases written below, never text taken from
    the file, so printing it cannot print the file.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _is_label_text(value: object, max_chars: int) -> bool:
    """Printable text of 1 to `max_chars` characters, not blank.

    str.isprintable() is false for every control character, line break, tab,
    Unicode line or paragraph separator and format character, so none of them
    can reach the box, the banner or an Assuan command line.
    """
    return (
        isinstance(value, str)
        and 0 < len(value) <= max_chars
        and value.isprintable()
        and value.strip() != ""
    )


def _is_iso_date(value: object) -> bool:
    """`YYYY-MM-DD` in ASCII digits, naming a day the calendar has."""
    if not (isinstance(value, str) and len(value) == 10 and value[4] == value[7] == "-"):
        return False
    digits = value[:4] + value[5:7] + value[8:]
    if not (digits.isascii() and digits.isdigit()):
        return False
    year, month, day = int(value[:4]), int(value[5:7]), int(value[8:])
    return year >= 1 and 1 <= month <= 12 and 1 <= day <= calendar.monthrange(year, month)[1]


def _labels_entry(value: object) -> WorksheetEntry:
    """One entry of the labels file, or _LabelsRejected."""
    if not isinstance(value, dict) or set(value) != _LABEL_ENTRY_KEYS:
        raise _LabelsRejected('an entry does not hold exactly "num", "label" and "created"')
    num, label, created = value["num"], value["label"], value["created"]
    if type(num) is not int or not WORKSHEET_NUM_MIN <= num <= WORKSHEET_NUM_MAX:
        raise _LabelsRejected(
            f"a num is not a whole number from {WORKSHEET_NUM_MIN} to {WORKSHEET_NUM_MAX}")
    if not _is_label_text(label, LABEL_MAX_CHARS):
        raise _LabelsRejected(
            f"a label is not printable text of 1 to {LABEL_MAX_CHARS} characters")
    if not _is_iso_date(created):
        raise _LabelsRejected("a created date is not a real YYYY-MM-DD date")
    return WorksheetEntry(num, label, created)


def _no_duplicate_names(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """json object hook: a name given twice is rejected, never silently overwritten."""
    names = [name for name, _ in pairs]
    if len(set(names)) != len(names):
        raise _LabelsRejected("a name appears twice in one object")
    return dict(pairs)


def _no_json_constant(_name: str) -> object:
    """json constant hook: NaN, Infinity and -Infinity are not JSON proper."""
    raise _LabelsRejected("it holds NaN or Infinity")


def _read_labels_bytes(labels_path: Path) -> bytes:
    """The file's bytes, if it is a regular file of at most LABELS_MAX_BYTES.

    Opened before it is looked at, and looked at through the open descriptor,
    so the file checked is the file read. O_NONBLOCK keeps a FIFO from
    blocking the open; the type check then turns it away unread.
    """
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_NOCTTY", 0)
        | getattr(os, "O_BINARY", 0)
    )
    descriptor = os.open(labels_path, flags)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise _LabelsRejected("it is not a regular file")
        if info.st_size > LABELS_MAX_BYTES:
            raise _LabelsRejected(f"it is larger than {LABELS_MAX_BYTES} bytes")
        raw = b""
        while len(raw) <= LABELS_MAX_BYTES:
            chunk = os.read(descriptor, LABELS_MAX_BYTES + 1 - len(raw))
            if not chunk:
                break
            raw += chunk
    finally:
        os.close(descriptor)
    if len(raw) > LABELS_MAX_BYTES:
        raise _LabelsRejected(f"it is larger than {LABELS_MAX_BYTES} bytes")
    return raw


def _read_labels(labels_path: Path) -> dict[str, WorksheetEntry]:
    """Every entry in the labels file, or an exception; nothing is half-read.

    One wrong entry rejects the whole file: a file that is not the shape it
    must be is not trusted for any of its entries.
    """
    data = json.loads(
        _read_labels_bytes(labels_path).decode("utf-8"),
        object_pairs_hook=_no_duplicate_names,
        parse_constant=_no_json_constant,
    )
    if not isinstance(data, dict):
        raise _LabelsRejected("it is not a JSON object")
    entries: dict[str, WorksheetEntry] = {}
    for name, value in data.items():
        if not _is_label_text(name, LABEL_KEY_MAX_CHARS):
            raise _LabelsRejected(
                f"a name is not printable text of 1 to {LABEL_KEY_MAX_CHARS} characters")
        entries[name] = _labels_entry(value)
    return entries


def _labels_failed(labels_path: Path, reason: str) -> None:
    """Report that the labels file was refused, and why; then nothing.

    `reason` is a fixed phrase from this module. The file's text is never
    printed or sent, not even the part that was wrong. The refusal reaches
    alert_operator (standard 0034), so a broken file is never just a missing
    number. Nothing that follows depends on the labels: the box, the banner
    and the stderr lines leave the number out and the decrypt goes on.
    """
    alert.alert_operator(
        what="read the master worksheet labels",
        where="tools/_pat_session.py _worksheet_entry",
        cause=f"{labels_path} was refused because {reason}",
        consequence="the passphrase box, banner and Unlocked line show no worksheet number",
    )
    print(
        f"Worksheet labels not used: {labels_path} was refused because {reason}. "
        "The passphrase box shows no worksheet number.",
        file=sys.stderr,
    )


def _worksheet_entry(path: Path, labels_path: Path | None = None) -> WorksheetEntry | None:
    """The master worksheet's entry for the encrypted file `path`, or None (#5115).

    Matched on `path.name`. None, silently, when the labels file is absent or
    has no entry for this file; None, with an operator alert and one line on
    stderr naming the reason and none of the file's text, when the file is
    there but could not be read or is not the shape it must be. `labels_path` defaults to
    DEFAULT_LABELS_PATH, looked up at call time so tests point it elsewhere.
    """
    labels_path = DEFAULT_LABELS_PATH if labels_path is None else labels_path
    if not os.path.lexists(labels_path):
        return None
    try:
        entries = _read_labels(labels_path)
    except _LabelsRejected as exc:
        return _labels_failed(labels_path, exc.reason)
    except UnicodeDecodeError:
        return _labels_failed(labels_path, "it is not UTF-8")
    except (ValueError, RecursionError):
        return _labels_failed(labels_path, "it is not valid JSON")
    except OSError:
        return _labels_failed(labels_path, "it could not be opened or read")
    return entries.get(path.name)


def _ascii(text: str) -> str:
    """`text` for the stderr lines, which stay ASCII-only (#1853): others as \\u escapes."""
    return text.encode("ascii", "backslashreplace").decode("ascii")


def _box_text(
    secret_name: str, path: Path, reason: str | None, entry: WorksheetEntry | None = None,
) -> str:
    """What the passphrase box says: the secret's name first, then its file (#4701).

    gpg's own box for a passphrase-only file says only "Please enter the
    passphrase for decryption.", so this module asks gpg-agent for the
    passphrase itself, with these words in the box. Copied from a working
    prompt in a private tool. Names and paths only, never secret material.

    With a master worksheet entry (#5115), its `#NN <label>` heads the box
    and its `Created <YYYY-MM-DD>.` follows the file line.
    """
    text = f"{secret_name}\n\nThe passphrase for the file {path}."
    if entry:
        text = f"{entry.heading}\n{text}\n{entry.created_line}"
    if reason:
        text += f"\n\nFor: {reason.rstrip('.')}."
    return text


def _assuan(text: str) -> str:
    """`text` as one argument of an Assuan command: %, + and control characters percent-escaped, spaces as +."""
    escaped = "".join(f"%{ord(c):02X}" if c in "%+" or ord(c) < 0x20 else c for c in text)
    return escaped.replace(" ", "+")


def _ask_passphrase(text: str, error: str | None, secret_name: str) -> bytes:
    """The passphrase, asked in gpg's own pinentry box with `text` in it (#4701).

    GET_PASSPHRASE to gpg-agent, cache id X so nothing is cached. The
    agent's answer, the passphrase in hex, stays in this process. On a retry
    `error` is shown above the box's text.
    """
    lines = []
    terminal = _terminal() if sys.platform != "win32" else None
    if terminal:
        lines += [f"OPTION ttyname={terminal}", f"OPTION ttytype={os.environ.get('TERM', 'xterm')}"]
    lines.append(
        f"GET_PASSPHRASE X {_assuan(error) if error else 'X'} {_assuan('Passphrase:')} {_assuan(text)}"
    )
    # UTF-8 whatever the locale (#5115): a worksheet label may hold non-ASCII
    # text, and pinentry reads the description as UTF-8. Under a Windows code
    # page it would go out as other bytes, or not encode at all.
    answer = subprocess.run(
        ["gpg-connect-agent"],
        input="\n".join(lines) + "\n/bye\n",
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=GPG_TIMEOUT_S,
        check=False,
    )
    for line in answer.stdout.splitlines():
        if line.startswith("OK ") and line[3:].strip():
            try:
                return bytes.fromhex(line[3:].strip())
            except ValueError:
                break
        if line.startswith("ERR"):
            _stop_if_no_prompt(line, secret_name)
            if "cancel" in line.lower():
                # Cancel in the box = the operator declined. No retry and no
                # alert (#4785: intentional decline is not a silent failure).
                raise RuntimeError("decrypt declined by operator (pinentry cancelled)")
            raise RuntimeError(
                f"the passphrase box for the {secret_name} answered: {line.split(' ', 2)[-1]}"
            )
    raise RuntimeError(f"gpg-agent gave no passphrase for the {secret_name}")


def _run_gpg(path: Path, passphrase: bytes) -> subprocess.CompletedProcess:
    """gpg decrypting `path`, the passphrase on a pipe of its own: never argv, the environment or a file (#4701)."""
    command = ["gpg", "--batch", "--quiet", "--pinentry-mode", "loopback", "--no-symkey-cache"]
    if sys.platform == "win32":
        return subprocess.run(
            [*command, "--passphrase-fd", "0", "--decrypt", str(path)],
            input=passphrase.decode("utf-8"),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=GPG_TIMEOUT_S,
            check=False,
        )
    read_end, write_end = os.pipe()
    try:
        os.write(write_end, passphrase)
    finally:
        os.close(write_end)
    try:
        return subprocess.run(
            [*command, "--passphrase-fd", str(read_end), "--decrypt", str(path)],
            pass_fds=(read_end,),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=GPG_TIMEOUT_S,
            check=False,
        )
    finally:
        os.close(read_end)


def _decrypt_once(
    secret_name: str, path: Path, reason: str | None, error: str | None,
    entry: WorksheetEntry | None = None,
) -> subprocess.CompletedProcess:
    """One try: the named box asks, then gpg decrypts with what was typed."""
    return _run_gpg(
        path, _ask_passphrase(_box_text(secret_name, path, reason, entry), error, secret_name))


def _announce_unlocked(secret_name: str, entry: WorksheetEntry | None) -> None:
    """After a decrypt worked, `Unlocked #NN <label>: ... OK.` on stderr (#5115).

    Only when the master worksheet has an entry for the file: without one the
    run prints what it printed before. Names the paper and the secret only,
    never secret material.
    """
    if entry:
        print(
            f"Unlocked {_ascii(entry.heading)}: {secret_name}. {entry.created_line} OK.",
            file=sys.stderr,
        )


def _wrong_passphrase(attempt: int) -> str:
    """The line the next box shows above its text after a failed try."""
    return f"That passphrase did not open it (try {attempt} of {MAX_GPG_ATTEMPTS})."


def _announce_decrypt(
    secret_name: str,
    path: Path,
    reason: str | None,
    attempt: int,
    max_attempts: int,
    entry: WorksheetEntry | None = None,
) -> None:
    """Print to stderr WHICH secret pinentry is about to ask for (#1853).

    Since #4701 the box itself names the secret and its file (_box_text);
    this banner adds the reason and the attempt above it. With a master
    worksheet entry (#5115) it also gives `#NN <label>. Created <date>.`

    Deliberately ASCII-only -- this prints into Git Bash, cmd, and Windows
    Terminal, and box-drawing characters do not survive all three.

    Receives and prints only the secret's NAME, its path, and the caller's
    stated reason. Never secret material.

    Args:
        secret_name: One of the SECRET_* display constants above.
        path: The encrypted file about to be decrypted.
        reason: Caller's description of what the elevated scope is for on
            this run, e.g. "land the CI workflow in <owner>/<repo>". Build it
            from run-time arguments -- this repo is public, so a hardcoded
            target name can be a membrane leak. None if unstated.
        attempt: 1-based attempt counter.
        max_attempts: Total attempts before giving up.
        entry: The file's master worksheet entry, or None (#5115). Its label
            is printed with non-ASCII characters as escapes.
    """
    bar = "=" * 64
    print(bar, file=sys.stderr)
    print(f"PASSPHRASE NEEDED -- a box named \"{secret_name}\" is about to ask", file=sys.stderr)
    print(f"  secret   : {secret_name}", file=sys.stderr)
    print(f"  file     : {path}", file=sys.stderr)
    if entry:
        print(f"  worksheet: {_ascii(entry.heading)}. {entry.created_line}", file=sys.stderr)
    if reason:
        print(f"  used for : {reason}", file=sys.stderr)
    if max_attempts > 1:
        print(f"  attempt  : {attempt} of {max_attempts}", file=sys.stderr)
    print(bar, file=sys.stderr)


@contextmanager
def classic_pat_session(
    pat_path: Path = DEFAULT_PAT_PATH,
    reason: str | None = None,
) -> Iterator[str]:
    """Yield the gpg-decrypted classic PAT.

    Retries up to MAX_GPG_ATTEMPTS times on decrypt failure; pinentry
    re-prompts each time. Long passphrases entered without visual feedback
    (pinentry-w32 default) make mistypes common, so the loop is forgiving.
    Ctrl-C the host script to abort.

    Args:
        pat_path: Path to the gpg-encrypted PAT file.
        reason: What the elevated scope is for on this run, e.g.
            "land the CI workflow in <owner>/<repo>". Printed on the
            pre-prompt banner so the operator can tell which of several
            passphrases pinentry is asking for (#1853). Callers should build
            this from run-time arguments rather than hardcoding a target
            repository name -- this repo is public, and some targets are not.

    Yields:
        The decrypted PAT as a string. Lives only in this generator's scope.

    Raises:
        FileNotFoundError: If the encrypted PAT file does not exist.
            The error message names the file and the runbook that creates
            it, and gives no command (#3093).
        RuntimeError: After MAX_GPG_ATTEMPTS consecutive gpg failures.
            Carries gpg's last stderr so the caller can diagnose.
        PinentryUnavailable: If gpg could not show its prompt at all.
            The wait for the passphrase itself has no time limit (#4204).
    """
    if not pat_path.exists():
        # see #3093: name the file and where the procedure lives, and stop;
        # a partial procedure here is the part that touches plaintext.
        msg = (
            f"Classic PAT not found at {pat_path}.\n"
            "Creating it is the procedure in "
            "docs/runbooks/0930-gpg-and-classic-pat-rotation.md in this repository."
        )
        alert.alert_operator(
            what=f"locate encrypted {SECRET_CLASSIC_PAT}",
            where="tools/_pat_session.py classic_pat_session",
            cause=f"encrypted file missing: {pat_path}",
            consequence="cannot open classic PAT session; raising FileNotFoundError",
        )
        raise FileNotFoundError(msg)

    last_stderr, error = "", None
    entry = _worksheet_entry(pat_path)
    for attempt in range(1, MAX_GPG_ATTEMPTS + 1):
        _announce_decrypt(SECRET_CLASSIC_PAT, pat_path, reason, attempt, MAX_GPG_ATTEMPTS, entry)
        result = _decrypt_once(SECRET_CLASSIC_PAT, pat_path, reason, error, entry)
        if result.returncode == 0:
            _announce_unlocked(SECRET_CLASSIC_PAT, entry)
            pat = result.stdout.strip()
            try:
                yield pat
            finally:
                del pat
            return
        last_stderr = result.stderr.strip()
        _stop_if_no_prompt(last_stderr, SECRET_CLASSIC_PAT)
        error = _wrong_passphrase(attempt)
        if attempt < MAX_GPG_ATTEMPTS:
            print(
                f"gpg decrypt failed (attempt {attempt}/{MAX_GPG_ATTEMPTS}): {last_stderr}",
                file=sys.stderr,
            )
            print(
                "Retrying -- pinentry will prompt again. (Ctrl-C to abort.)",
                file=sys.stderr,
            )

    msg = (
        f"gpg decrypt failed after {MAX_GPG_ATTEMPTS} attempts. "
        f"Last error: {last_stderr}"
    )
    alert.alert_operator(
        what=f"decrypt {SECRET_CLASSIC_PAT}",
        where="tools/_pat_session.py classic_pat_session",
        cause=msg,
        consequence="classic PAT session aborted after exhausting retries",
    )
    raise RuntimeError(msg)


@contextmanager
def cerberus_pem_session(
    pem_path: Path = DEFAULT_CERBERUS_PEM_PATH,
    reason: str | None = None,
) -> Iterator[str]:
    """Yield the gpg-decrypted Cerberus App private-key PEM.

    Same threat model as classic_pat_session: the PEM lives at rest
    gpg-symmetric-encrypted (passphrase-gated), is decrypted only into
    this Python process's heap inside the context-manager scope, and
    never touches disk in plaintext form during script execution.

    Solves the multi-repo Cerberus deploy problem (#1254): the operator
    runs new_repo_setup.py once per repo against the SAME encrypted
    PEM, so a single browser-trip generates the key and a single
    browser-trip revokes it, regardless of how many repos are created.
    The plaintext PEM is deleted right after the one-time gpg-encrypt
    step and never reappears.

    One-time setup (operator, Save-As pattern — preferred per #1265):
        # 1. Browser: Generate a private key, then Save As ~/.secrets/cerberus.pem
        #    (NOT ~/Downloads/ — that path is often OneDrive-synced and the
        #    cloud-sync race can upload the plaintext before local rm fires).
        #    mkdir -p ~/.secrets first if the directory doesn't exist.
        # 2. Encrypt and delete plaintext (shell rm, NOT File Explorer):
        gpg -c -o ~/.secrets/cerberus-pem.gpg ~/.secrets/cerberus.pem
        rm ~/.secrets/cerberus.pem
        # 3. Clear-RecycleBin + browser download history (see runbook 0927
        #    "Hygiene surfaces" table for the full audit gate).

    Same operational rules apply as classic_pat_session:
        - gpg-agent default-cache-ttl 0 (silent sibling-decrypt attempts
          surface pinentry — see ADR-0216 and the classic_pat_session
          docstring above)
        - The OPERATOR runs the script that opens this context; an
          agent must never invoke it via its Bash tool

    Args:
        pem_path: Path to the gpg-encrypted Cerberus PEM file.
        reason: What this decrypt is for on this run. Printed on the
            pre-prompt banner so the operator can tell which of several
            passphrases pinentry is asking for (#1853).

    Yields:
        The decrypted PEM as a string. Lives only in this generator's
        scope; the local binding is deleted on exit.

    Raises:
        FileNotFoundError: If the encrypted PEM file does not exist.
        RuntimeError: After MAX_GPG_ATTEMPTS consecutive gpg failures.
        PinentryUnavailable: As for classic_pat_session; no time limit.

    Implementation note: the body intentionally duplicates
    classic_pat_session's structure rather than sharing a helper.
    Keeping the load-bearing PAT path untouched is worth ~30 lines of
    duplication.
    """
    if not pem_path.exists():
        # see #3093: name the file and where the procedure lives, and stop;
        # never a plaintext path, least of all the one the docstring forbids.
        msg = (
            f"Cerberus PEM not found at {pem_path}.\n"
            "Creating it is the procedure in "
            "docs/runbooks/0939-cerberus-key-rotation.md in this repository "
            "and the Save-As steps in cerberus_pem_session's docstring."
        )
        alert.alert_operator(
            what=f"locate encrypted {SECRET_CERBERUS_PEM}",
            where="tools/_pat_session.py cerberus_pem_session",
            cause=f"encrypted file missing: {pem_path}",
            consequence="cannot open Cerberus PEM session; raising FileNotFoundError",
        )
        raise FileNotFoundError(msg)

    last_stderr, error = "", None
    entry = _worksheet_entry(pem_path)
    for attempt in range(1, MAX_GPG_ATTEMPTS + 1):
        _announce_decrypt(SECRET_CERBERUS_PEM, pem_path, reason, attempt, MAX_GPG_ATTEMPTS, entry)
        result = _decrypt_once(SECRET_CERBERUS_PEM, pem_path, reason, error, entry)
        if result.returncode == 0:
            _announce_unlocked(SECRET_CERBERUS_PEM, entry)
            pem = result.stdout.strip()
            try:
                yield pem
            finally:
                del pem
            return
        last_stderr = result.stderr.strip()
        _stop_if_no_prompt(last_stderr, SECRET_CERBERUS_PEM)
        error = _wrong_passphrase(attempt)
        if attempt < MAX_GPG_ATTEMPTS:
            print(
                f"gpg decrypt failed (attempt {attempt}/{MAX_GPG_ATTEMPTS}): {last_stderr}",
                file=sys.stderr,
            )
            print(
                "Retrying -- pinentry will prompt again. (Ctrl-C to abort.)",
                file=sys.stderr,
            )

    msg = (
        f"gpg decrypt of Cerberus PEM failed after {MAX_GPG_ATTEMPTS} attempts. "
        f"Last error: {last_stderr}"
    )
    alert.alert_operator(
        what=f"decrypt {SECRET_CERBERUS_PEM}",
        where="tools/_pat_session.py cerberus_pem_session",
        cause=msg,
        consequence="Cerberus PEM session aborted after exhausting retries",
    )
    raise RuntimeError(msg)


@contextmanager
def pr_sentinel_app_session(
    bundle_path: Path = DEFAULT_PR_SENTINEL_APP_PATH,
    reason: str | None = None,
) -> Iterator[str]:
    """Yield the gpg-decrypted pr-sentinel App credential bundle.

    The bundle is one gpg-symmetric-encrypted file: the App ID on line 1,
    the App's private-key PEM from line 2 onward. Same threat model as
    classic_pat_session / cerberus_pem_session: encrypted at rest,
    decrypted only into this process's heap inside the context-manager
    scope, never on disk in plaintext during a run.

    With gpg-agent at TTL 0 every decrypt surfaces pinentry, so each
    decrypt IS the operator's per-run consent to this permission boost
    (#1822). Deliberate deviation from the sibling sessions: a
    user-CANCELLED pinentry aborts immediately with RuntimeError instead
    of retrying — cancel means "I decline the boost", and callers report
    the dependent check as declined, outside the count (#4785). Genuine
    decrypt failures (mistyped passphrase) still retry as usual.

    One-time setup: the operator runs tools/store_pr_sentinel_app_key.py
    in his own terminal, with the key file downloaded from the App's
    settings page (#4784). It proves the key with GitHub, encrypts the
    bundle through a pipe (ADR-0227), checks it through this function,
    removes the key file, and lists the surfaces left for his hand.

    Args:
        bundle_path: Path to the gpg-encrypted credential bundle.
        reason: What this permission boost is for on this run. Printed on
            the pre-prompt banner so the operator can tell which of several
            passphrases pinentry is asking for (#1853).

    Yields:
        Decrypted bundle text (App ID line + PEM). Deleted on exit.

    Raises:
        FileNotFoundError: Bundle file absent. The dependent check did
            not run, and callers count it as failed (#4785).
        RuntimeError: Decrypt declined (pinentry cancel), which callers
            report as declined, or failed after MAX_GPG_ATTEMPTS, which
            they count as failed (#4785).

    Implementation note: mirrors cerberus_pem_session's structure rather
    than sharing a helper, per that function's stated convention — the
    load-bearing PAT/PEM paths stay untouched.
    """
    if not bundle_path.exists():
        # Library raise; callers (e.g. new_repo.py, #4785) fail the check and
        # emit the single operator alert at their entry boundary.
        raise FileNotFoundError(
            f"pr-sentinel App credential not found at {bundle_path}.\n"
            f"One-time setup: run tools/store_pr_sentinel_app_key.py --pem "
            f"<downloaded key file> in your own terminal (#4784)."
        )

    last_stderr, error = "", None
    entry = _worksheet_entry(bundle_path)
    for attempt in range(1, MAX_GPG_ATTEMPTS + 1):
        _announce_decrypt(
            SECRET_PR_SENTINEL_APP, bundle_path, reason, attempt, MAX_GPG_ATTEMPTS, entry)
        result = _decrypt_once(SECRET_PR_SENTINEL_APP, bundle_path, reason, error, entry)
        if result.returncode == 0:
            _announce_unlocked(SECRET_PR_SENTINEL_APP, entry)
            bundle = result.stdout.strip()
            try:
                yield bundle
            finally:
                del bundle
            return
        last_stderr = result.stderr.strip()
        _stop_if_no_prompt(last_stderr, SECRET_PR_SENTINEL_APP)
        if "cancel" in last_stderr.lower():
            # Pinentry cancel = operator declined the boost. No retry and no
            # alert (#4785: callers report declined without alerting).
            raise RuntimeError("decrypt declined by operator (pinentry cancelled)")
        error = _wrong_passphrase(attempt)
        if attempt < MAX_GPG_ATTEMPTS:
            print(
                f"gpg decrypt failed (attempt {attempt}/{MAX_GPG_ATTEMPTS}): {last_stderr}",
                file=sys.stderr,
            )
            print(
                "Retrying -- pinentry will prompt again. (Ctrl-C to abort.)",
                file=sys.stderr,
            )

    msg = (
        f"gpg decrypt of pr-sentinel App bundle failed after "
        f"{MAX_GPG_ATTEMPTS} attempts. Last error: {last_stderr}"
    )
    alert.alert_operator(
        what=f"decrypt {SECRET_PR_SENTINEL_APP}",
        where="tools/_pat_session.py pr_sentinel_app_session",
        cause=msg,
        consequence="pr-sentinel App session aborted after exhausting retries",
    )
    raise RuntimeError(msg)


@contextmanager
def gpg_secret_session(
    path: Path,
    secret_name: str,
    reason: str | None = None,
    *,
    strip: bool = True,
) -> Iterator[str]:
    """Yield any gpg-decrypted secret, under the same rules as the sessions above.

    For callers this module does not know by name, chiefly new_repo.py
    post-create hooks (#3588) that deploy a secret of their own: a
    single-repo read-only token, for example. ADR-0216 section 8.

    The caller names the secret. The name is printed on the pre-prompt banner
    (#1853) and must be a display string only -- never secret material, and,
    since this repo is public, built by the caller at run time rather than
    hardcoded here.

    Args:
        path: The gpg-encrypted file.
        secret_name: Human name printed on the banner, e.g. "read-only CI token".
        reason: What this decrypt is for on this run.
        strip: False yields gpg's output as it was written, trailing newline
            and all, for a caller whose checks measure it
            (verify_encrypted_secret.py, #5115).

    Yields:
        The decrypted value, stripped unless strip is False. Lives only in
        this generator's scope.

    Raises:
        FileNotFoundError: If the encrypted file does not exist.
        RuntimeError: After MAX_GPG_ATTEMPTS consecutive gpg failures.
        PinentryUnavailable: As for classic_pat_session; no time limit.
    """
    if not path.exists():
        msg = f"{secret_name} not found at {path}."
        alert.alert_operator(
            what=f"locate encrypted secret ({secret_name})",
            where="tools/_pat_session.py gpg_secret_session",
            cause=msg,
            consequence="cannot open secret session; raising FileNotFoundError",
        )
        raise FileNotFoundError(msg)

    last_stderr, error = "", None
    entry = _worksheet_entry(path)
    for attempt in range(1, MAX_GPG_ATTEMPTS + 1):
        _announce_decrypt(secret_name, path, reason, attempt, MAX_GPG_ATTEMPTS, entry)
        result = _decrypt_once(secret_name, path, reason, error, entry)
        if result.returncode == 0:
            _announce_unlocked(secret_name, entry)
            value = result.stdout.strip() if strip else result.stdout
            try:
                yield value
            finally:
                del value
            return
        last_stderr = result.stderr.strip()
        _stop_if_no_prompt(last_stderr, secret_name)
        error = _wrong_passphrase(attempt)
        if attempt < MAX_GPG_ATTEMPTS:
            print(
                f"gpg decrypt failed (attempt {attempt}/{MAX_GPG_ATTEMPTS}): {last_stderr}",
                file=sys.stderr,
            )
            print(
                "Retrying -- pinentry will prompt again. (Ctrl-C to abort.)",
                file=sys.stderr,
            )

    msg = (
        f"gpg decrypt of {secret_name} failed after {MAX_GPG_ATTEMPTS} attempts. "
        f"Last error: {last_stderr}"
    )
    alert.alert_operator(
        what=f"decrypt secret ({secret_name})",
        where="tools/_pat_session.py gpg_secret_session",
        cause=msg,
        consequence="secret session aborted after exhausting retries",
    )
    raise RuntimeError(msg)
