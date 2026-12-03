#!/usr/bin/env python3
"""Run the pipeline's mechanical gates over code known to be right (#2722).

The logic lives in ``assemblyzero.speedrun.answer_key`` so the unit tests run
the same code this prints.

    poetry run python tools/answer_key_audit.py --repo /c/.../boostgauge
    poetry run python tools/answer_key_audit.py --repo <path> --save

Read-only against the target repo. Writes nothing except the optional saved
copy under ``docs/audits/``.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from assemblyzero.core.utf8_console import install as _install_utf8_console

_install_utf8_console()

from assemblyzero.core import alert
from assemblyzero.speedrun.answer_key import audit, render


def default_save_path(repo: Path, when: datetime | None = None) -> Path:
    when = when or datetime.now()
    return (
        REPO_ROOT / "docs" / "audits"
        / f"0907-answer-key-audit-{repo.name}-{when:%Y-%m-%d}.md"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, type=Path,
                        help="target repository whose main carries the answer key")
    parser.add_argument("--save", action="store_true",
                        help="also write the report under docs/audits/")
    parser.add_argument("--save-path", type=Path, default=None)
    args = parser.parse_args(argv)

    repo = args.repo.resolve()
    if not repo.is_dir():
        cause = f"No such repository: {repo}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="answer-key audit target repo missing",
            where="tools/answer_key_audit.py:main",
            cause=cause,
            consequence="audit aborted with exit 2",
        )
        return 2

    try:
        verdicts, coverage = audit(repo)
        text = render(repo, verdicts, coverage)
        print(text)

        if args.save or args.save_path:
            target = args.save_path or default_save_path(repo)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
            print(f"Saved to {target}")
        not_run = [v for v in verdicts if v.not_run]
        if coverage.files_missing or not_run:
            parts: list[str] = []
            if coverage.files_missing:
                parts.append(
                    f"{len(coverage.files_missing)} missing artifact(s): "
                    f"{', '.join(coverage.files_missing)}"
                )
            if not_run:
                parts.append(f"{len(not_run)} gate(s) not run")
            print(
                f"ERROR: answer-key audit incomplete: {'; '.join(parts)}",
                file=sys.stderr,
            )
            return 1
        return 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: answer-key audit failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="answer-key audit failed",
            where="tools/answer_key_audit.py:main",
            cause=cause,
            consequence="audit aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
