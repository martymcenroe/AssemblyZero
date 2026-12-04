#!/usr/bin/env python3
"""verify_gpg_agent_ttl.py -- confirm gpg-agent cache TTL=0 per ADR-0216 sec 6.2.

Two-layer check:
  1. gpg-agent.conf contains all four cache-ttl directives explicitly set to 0
  2. The running gpg-agent reports current value 0 on all four

Exit 0 = both layers pass.
Exit 1 = a non-compliant TTL was found; remediation steps are printed to stdout.
Exit 2 = the check could not run (gpgconf missing, failing or hung past
         GPGCONF_TIMEOUT_SECONDS; homedir or conf file not found). The reason
         is printed to stderr; nothing was verified.

docs/runbooks/0938-verify-gpg-agent-ttl.md states the same three codes; keep
the two in step (#3259).

Run from anywhere; the script touches no state. The conf file path is
discovered via `gpgconf --list-dirs homedir`, so it works on any host where
GnuPG is installed.

See docs/runbooks/0938-verify-gpg-agent-ttl.md for the operator-facing guide.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from assemblyzero.core import alert

REQUIRED = (
    "default-cache-ttl",
    "max-cache-ttl",
    "default-cache-ttl-ssh",
    "max-cache-ttl-ssh",
)

# #4916: the bound on each gpgconf call, in seconds. A wedged agent socket or a
# stuck lock would otherwise block the tool forever, so it never reached exit 2.
GPGCONF_TIMEOUT_SECONDS = 30


def die(msg: str) -> NoReturn:
    print(f"ERROR: FAIL: {msg}", file=sys.stderr)
    alert.alert_operator(
        what="verify gpg-agent cache TTL configuration",
        where="tools/verify_gpg_agent_ttl.py die",
        cause=msg,
        consequence="gpg-agent TTL verification aborted with exit code 2",
    )
    sys.exit(2)


def _msys_to_windows(p: str) -> str:
    """Convert MSYS-style /c/Users/... into Windows-native C:\\Users\\... .

    gpgconf on Windows ships in the Git for Windows MSYS bundle and emits
    POSIX-style paths (`/c/...`) regardless of the invoking shell. Python's
    `pathlib.Path` on Windows does not recognize that drive-letter idiom,
    so we normalize before constructing the Path.
    """
    if sys.platform != "win32":
        return p
    if len(p) >= 3 and p[0] == "/" and p[1].isalpha() and p[2] == "/":
        return p[1].upper() + ":" + p[2:].replace("/", "\\")
    return p


def gpg_homedir() -> Path:
    if not shutil.which("gpgconf"):
        die("gpgconf not on PATH (need GnuPG; on Windows it ships with Git for Windows)")
    try:
        out = subprocess.run(
            ["gpgconf", "--list-dirs", "homedir"],
            check=True,
            capture_output=True,
            text=True,
            timeout=GPGCONF_TIMEOUT_SECONDS,
        ).stdout.strip()
    except subprocess.TimeoutExpired:
        die(f"gpgconf --list-dirs homedir timed out after {GPGCONF_TIMEOUT_SECONDS}s")
    except (subprocess.CalledProcessError, OSError) as exc:
        stderr_text = (getattr(exc, "stderr", "") or "").strip()
        die(f"gpgconf --list-dirs homedir failed: {stderr_text or exc}")
    if not out:
        die("gpgconf --list-dirs homedir returned an empty path")
    return Path(_msys_to_windows(out))


def read_conf(conf_path: Path) -> dict[str, str]:
    """Return {directive: value} parsed from gpg-agent.conf."""
    if not conf_path.exists():
        die(f"conf file does not exist: {conf_path}")
    found: dict[str, str] = {}
    for raw in conf_path.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(None, 1)
        if len(parts) != 2:
            continue
        directive, value = parts[0], parts[1].strip()
        if directive in REQUIRED:
            found[directive] = value
    return found


def query_running_agent() -> dict[str, str]:
    """Return {option: current_value} from `gpgconf --list-options gpg-agent`.

    Each line is colon-separated; the LAST field is the configured value
    (empty string = unconfigured, agent uses compiled-in default).
    """
    try:
        out = subprocess.run(
            ["gpgconf", "--list-options", "gpg-agent"],
            check=True,
            capture_output=True,
            text=True,
            timeout=GPGCONF_TIMEOUT_SECONDS,
        ).stdout
    except subprocess.TimeoutExpired:
        die(f"gpgconf --list-options gpg-agent timed out after {GPGCONF_TIMEOUT_SECONDS}s")
    except (subprocess.CalledProcessError, OSError) as exc:
        stderr_text = (getattr(exc, "stderr", "") or "").strip()
        die(f"gpgconf --list-options gpg-agent failed: {stderr_text or exc}")
    found: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.split(":")
        if not parts:
            continue
        name = parts[0]
        if name in REQUIRED:
            found[name] = parts[-1]
    return found


def main() -> int:
    home = gpg_homedir()
    conf = home / "gpg-agent.conf"
    failures: list[str] = []

    print(f"gpg homedir: {home}")
    print(f"conf file:   {conf}")
    print()

    print("[1/2] gpg-agent.conf:")
    conf_vals = read_conf(conf)
    for d in REQUIRED:
        v = conf_vals.get(d)
        if v == "0":
            print(f"  OK    {d} = 0")
        elif v is None:
            print(f"  FAIL  {d} = (missing)")
            failures.append(f"add `{d} 0` to {conf}")
        else:
            print(f"  FAIL  {d} = {v} (want 0)")
            failures.append(f"change `{d} {v}` to `{d} 0` in {conf}")

    print()
    print("[2/2] running gpg-agent:")
    agent_vals = query_running_agent()
    for d in REQUIRED:
        v = agent_vals.get(d)
        if v == "0":
            print(f"  OK    {d} = 0")
        elif not v:
            print(f"  FAIL  {d} = (unconfigured; agent uses non-zero default)")
            failures.append(
                "run `gpgconf --kill gpg-agent` so the next gpg call spawns a fresh "
                "agent that reads the updated conf"
            )
        else:
            print(f"  FAIL  {d} = {v} (want 0)")
            failures.append(
                "run `gpgconf --kill gpg-agent` so the next gpg call spawns a fresh "
                "agent that reads the updated conf"
            )

    print()
    if failures:
        print("Remediation:")
        for f in sorted(set(failures)):
            print(f"  - {f}")
        print(
            f"ERROR: gpg-agent cache TTL non-compliant ({len(failures)} failure(s))",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="verify gpg-agent cache TTL compliance",
            where="tools/verify_gpg_agent_ttl.py main",
            cause="; ".join(sorted(set(failures))),
            consequence="gpg-agent cache TTL is non-compliant; exiting with code 1",
        )
        return 1

    print("PASS: all four cache-TTL directives are 0 in both conf and running agent.")
    return 0


def _cli_entry() -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main()
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in verify_gpg_agent_ttl: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run gpg-agent TTL verification CLI",
            where="tools/verify_gpg_agent_ttl.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="gpg-agent TTL verification aborted with exit code 2",
        )
        return 2


if __name__ == "__main__":
    sys.exit(_cli_entry())
