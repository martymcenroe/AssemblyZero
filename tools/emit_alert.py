#!/usr/bin/env python3
"""CLI bridge for shell scripts to invoke assemblyzero.core.alert.alert_operator."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from assemblyzero.core import alert


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Emit a Standard 0034 operator alert.")
    parser.add_argument("--what", required=True)
    parser.add_argument("--where", required=True)
    parser.add_argument("--cause", required=True)
    parser.add_argument("--consequence", required=True)
    parser.add_argument("--repo", default="")
    parser.add_argument("--issue", type=int, default=None)
    args = parser.parse_args(argv)
    alert.alert_operator(
        what=args.what,
        where=args.where,
        cause=args.cause,
        consequence=args.consequence,
        repo=args.repo,
        issue=args.issue,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
