#!/usr/bin/env python3
"""Archive worktree lineage before deletion.

Issue #189: Add pre-worktree-removal cleanup protocol to save audit artifacts.

Usage:
    python tools/archive-worktree-lineage.py --worktree ../AssemblyZero-42 --issue 42

This script:
1. Copies docs/lineage/active/{issue}-*/ to main repo's docs/lineage/archived/
2. Stages the archived files in main
3. Only with --evict-venv: evicts the worktree's poetry environment
4. Does NOT remove the worktree (the merge driver does that after the merge, #3803)

Step 3 is opt-in (#3614, #3626). It used to run on every call and delete the
environment out from under whatever was using it: twice on 2026-09-25 a test
tier in the same worktree lost `site-packages` mid-run. Where Poetry puts a
worktree's environment depends on the platform's measured config (#4498):
- Windows workstation: `virtualenvs.in-project = true` (`.venv` lives inside
  the worktree, so `git worktree remove` deletes it with the worktree and
  `--evict-venv` is unnecessary).
- Ubuntu workstation: `virtualenvs.in-project = false`
  (`virtualenvs.path = ~/.cache/pypoetry/virtualenvs`, keyed by project path),
  so `git worktree remove` cannot reach it and leaves an orphan unless evicted
  before the worktree goes. Pass `--evict-venv` after the last test run (the
  merge driver also evicts Ubuntu worktree environments before removal).
- GitHub Actions CI: `.github/workflows/ci.yml` sets
  `virtualenvs-in-project: true` so the job caches `.venv`.

With `--evict-venv` the tool warns first and refuses while any other process
runs from the worktree or from the worktree's cached Poetry environment,
naming it (#3614, #3626, #4498). A process that only reads this tool's own
output pipe, such as `tail` in `... --evict-venv 2>&1 | tail`, is not counted
(#4894).

It deletes nothing (#3558). It used to clean the worktree's caches first,
with `shutil.rmtree`, and the shell guard reads that token and refused the
whole script to an agent -- so the step CLAUDE.md prescribes before every PR
could not be run as written. The caches are gitignored, and `git worktree
remove`, the last step of the same sequence, deletes every ignored file in
the worktree anyway.
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from assemblyzero.core import alert


def archive_lineage(worktree_path: Path, issue_number: int, main_repo: Path) -> list[Path]:
    """Archive lineage from worktree to main repo.

    An absent ``docs/lineage/active`` directory is a documented legitimate
    state (#4643): direct and non-workflow PRs never create active lineage, so
    returning an empty list without staging is expected.

    Args:
        worktree_path: Path to the worktree being removed
        issue_number: Issue number for this worktree
        main_repo: Path to main repository

    Returns:
        List of archived directory paths
    """
    archived_dirs = []

    # Find lineage directories matching this issue.
    # Absent active-lineage directory is a legitimate no-op for non-workflow PRs (#4643).
    lineage_active = worktree_path / "docs" / "lineage" / "active"
    if not lineage_active.exists():
        print(f"No lineage directory found at {lineage_active} (legitimate for non-workflow PRs)")
        return archived_dirs

    # Find directories matching issue number (e.g., 42-testing, 42-feature)
    pattern = f"{issue_number}-*"
    for src_dir in lineage_active.glob(pattern):
        if src_dir.is_dir():
            # Destination in main repo
            dest_dir = main_repo / "docs" / "lineage" / "archived" / src_dir.name
            dest_dir.parent.mkdir(parents=True, exist_ok=True)

            # #3518: an earlier archive of the same lineage is a record too; it
            # is moved aside, stamped, rather than deleted to make room.
            if dest_dir.exists():
                previous = dest_dir.with_name(
                    f"{dest_dir.name}.prev-{datetime.now().strftime('%Y%m%dT%H%M%S')}"
                )
                dest_dir.rename(previous)
                print(f"  Previous archive moved aside: {previous.name}")
            try:
                shutil.copytree(src_dir, dest_dir)
            except OSError as exc:
                cause = (
                    f"issue #{issue_number}: failed copying lineage {src_dir} -> {dest_dir}: "
                    f"{type(exc).__name__}: {exc}"
                )
                print(f"ERROR: {cause}", file=sys.stderr)
                alert.alert_operator(
                    what="worktree lineage copy failed",
                    where="tools/archive_worktree_lineage.py:archive_lineage",
                    cause=cause,
                    consequence="lineage archive incomplete; aborting",
                )
                raise

            archived_dirs.append(dest_dir)
            print(f"  Archived: {src_dir.name}")

    return archived_dirs


def _rev_parse_path(path: Path, flag: str) -> tuple[Path | None, str | None]:
    """Run git rev-parse for ``flag`` and return (resolved_path, error_detail)."""
    result = subprocess.run(
        ["git", "-C", str(path), "rev-parse", "--path-format=absolute", flag],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        stderr = (result.stderr or "").strip()
        return None, f"git rev-parse {flag} failed (exit {result.returncode}): {stderr or 'empty output'}"
    return Path(result.stdout.strip()).resolve(), None


def is_linked_worktree(path: Path) -> bool:
    """Whether ``path`` is a LINKED worktree, not a repository's main checkout.

    A linked worktree's git dir (``.git/worktrees/<name>``) differs from the
    repository's common dir (``.git``); in the main checkout they are the
    same. Anything git cannot answer for is not a linked worktree.
    """
    git_dir, _ = _rev_parse_path(path, "--git-dir")
    common, _ = _rev_parse_path(path, "--git-common-dir")
    return git_dir is not None and common is not None and git_dir != common


def require_linked_worktree(path: Path) -> None:
    """#3528: refuse before anything is deleted or evicted. The script used
    to accept the main checkout -- run through ``poetry -C <main>``, ``.``
    resolved there -- and emptied its ``__pycache__``, stopping short of
    ``poetry env remove --all`` only because it crashed first."""
    git_dir, git_err = _rev_parse_path(path, "--git-dir")
    common, common_err = _rev_parse_path(path, "--git-common-dir")
    if git_dir is None or common is None or git_dir == common:
        git_detail = "; ".join(err for err in (git_err, common_err) if err)
        extra = f" ({git_detail})" if git_detail else ""
        msg = (
            f"ERROR: REFUSED: {path} is not a linked git worktree (it is a main "
            f"checkout, or not a repository){extra}. Nothing was deleted or evicted. "
            "Pass the worktree's own path to --worktree."
        )
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="worktree archival refused non-linked checkout",
            where="tools/archive_worktree_lineage.py:require_linked_worktree",
            cause=msg,
            consequence="archival aborted with exit 1",
        )
        raise SystemExit(msg)


def stage_archived(main_repo: Path, issue_number: int) -> None:
    """Stage archived lineage in the main repo without committing.

    Args:
        main_repo: Path to main repository
        issue_number: Issue number for commit message
    """
    try:
        subprocess.run(
            ["git", "-C", str(main_repo), "add", "docs/lineage/archived/"],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        cause = f"issue #{issue_number}: git add docs/lineage/archived/ failed (exit {exc.returncode}): {stderr}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="failed to stage archived lineage",
            where="tools/archive_worktree_lineage.py:stage_archived",
            cause=cause,
            consequence="archival aborted with exit 1",
        )
        sys.exit(1)

    result = subprocess.run(
        ["git", "-C", str(main_repo), "diff", "--cached", "--quiet"],
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode == 1:  # There are staged changes
        print(f"  Staged archived lineage for #{issue_number}. Ready to be committed.")
    elif result.returncode == 0:
        print("  No lineage changes to stage")
    else:
        stderr = (result.stderr or "").strip()
        cause = (
            f"issue #{issue_number}: git diff --cached --quiet failed "
            f"(exit {result.returncode}): {stderr}"
        )
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="failed checking staged lineage diff",
            where="tools/archive_worktree_lineage.py:stage_archived",
            cause=cause,
            consequence="archival aborted with exit 1",
        )
        sys.exit(1)


def _own_lineage() -> set[int]:
    """This process and its ancestors: `poetry run` itself runs from the worktree."""
    import psutil

    pids = {psutil.Process().pid}
    try:
        for parent in psutil.Process().parents():
            pids.add(parent.pid)
    except psutil.Error as exc:
        cause = f"parent-process enumeration failed: {type(exc).__name__}: {exc}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="busy-process guard could not enumerate parent processes",
            where="tools/archive_worktree_lineage.py:_own_lineage",
            cause=cause,
            consequence="refusing eviction because busy-process guard cannot be trusted",
        )
        raise
    return pids


def _own_output_pipes() -> set[tuple[int, int]]:
    """The pipes on this process's stdout and stderr, as ``(st_dev, st_ino)`` (#4894).

    Empty when neither fd 1 nor fd 2 is a pipe (a terminal, a file, or closed).
    """
    pipes: set[tuple[int, int]] = set()
    for fd in (1, 2):
        try:
            info = os.fstat(fd)
        except OSError:
            # A closed fd has no reader to exclude.
            continue
        if stat.S_ISFIFO(info.st_mode):
            pipes.add((info.st_dev, info.st_ino))
    return pipes


def _pipes_read_by(pid: int) -> set[tuple[int, int]]:
    """Every pipe process ``pid`` holds open for reading, as ``(st_dev, st_ino)`` (#4894).

    Reads ``/proc/<pid>/fd`` (the pipe's identity) and ``/proc/<pid>/fdinfo``
    (whether the fd reads). Raises ``psutil.Error`` when the table cannot be
    read -- a permission error, a platform with no ``/proc`` fd table, or a
    process that is gone -- so the caller can keep the process as busy.
    """
    import psutil

    proc_dir = Path("/proc") / str(pid)
    try:
        fds = os.listdir(proc_dir / "fd")
    except FileNotFoundError as exc:
        if not Path("/proc/self/fd").is_dir():
            raise psutil.AccessDenied(pid, msg="this platform has no /proc fd table") from exc
        raise psutil.NoSuchProcess(pid, msg=f"{proc_dir} is gone: {exc}") from exc
    except OSError as exc:
        raise psutil.AccessDenied(pid, msg=f"cannot list {proc_dir / 'fd'}: {exc}") from exc
    pipes: set[tuple[int, int]] = set()
    for fd in fds:
        try:
            info = os.stat(proc_dir / "fd" / fd)
            if not stat.S_ISFIFO(info.st_mode):
                continue
            fdinfo = (proc_dir / "fdinfo" / fd).read_text(encoding="ascii")
        except FileNotFoundError:
            # The fd closed after the listing: it holds no pipe now.
            continue
        except OSError as exc:
            raise psutil.AccessDenied(pid, msg=f"cannot read fd {fd}: {exc}") from exc
        flags = [line.split()[1] for line in fdinfo.splitlines() if line.startswith("flags:")]
        if len(flags) != 1:
            raise psutil.AccessDenied(pid, msg=f"fd {fd} has no single flags line in fdinfo")
        if (int(flags[0], 8) & os.O_ACCMODE) in (os.O_RDONLY, os.O_RDWR):
            pipes.add((info.st_dev, info.st_ino))
    return pipes


def _path_under(candidate: str, root: str) -> bool:
    """Whether ``candidate`` equals ``root`` or lies beneath it."""
    normalized = str(candidate).lower().rstrip("\\/")
    return normalized == root or normalized.startswith((root + "\\", root + "/"))


def _parse_poetry_env_list(stdout: str) -> list[Path]:
    """Parse environment paths from `poetry env list --full-path`."""
    paths: list[Path] = []
    for line in stdout.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.endswith("(Activated)"):
            stripped = stripped[: -len("(Activated)")].strip()
        if stripped:
            paths.append(Path(stripped).resolve())
    return paths


def poetry_env_paths(worktree_path: Path) -> list[Path]:
    """Return external cached Poetry virtualenvs tied to ``worktree_path`` (#4498).

    When `.venv` exists inside the worktree (Windows / CI with
    `virtualenvs.in-project = true`), the environment is already inside
    `worktree_path` and no external cache lookup is needed. Otherwise, when
    `pyproject.toml` is present (Ubuntu with `virtualenvs.in-project = false`),
    asks Poetry for every cached environment registered to `worktree_path`.
    """
    if (worktree_path / ".venv").is_dir():
        return []
    if not (worktree_path / "pyproject.toml").is_file():
        return []
    result = subprocess.run(
        ["poetry", "env", "list", "--full-path"],
        cwd=str(worktree_path),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        cause = (
            f"`poetry env list --full-path` in {worktree_path} returned "
            f"{result.returncode}: {err[:200]}"
        )
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="busy-process guard could not list worktree poetry environments",
            where="tools/archive_worktree_lineage.py:poetry_env_paths",
            cause=cause,
            consequence="refusing eviction because busy-process guard cannot inspect cached environments",
        )
        raise SystemExit(1)
    return _parse_poetry_env_list(result.stdout or "")


def processes_using(worktree_path: Path) -> list[tuple[int, str]]:
    """Every other process running from the worktree or its cached Poetry environment (#3614, #3626, #4498).

    Checks `exe` and `cwd` against the worktree path and any external cached
    Poetry environments registered to it. Also checks `cmdline` against external
    cached Poetry environment paths because on Linux a venv's `bin/python` is a
    symlink to the system interpreter, so `/proc/<pid>/exe` resolves outside the
    venv while `cmdline` names `<env>/bin/python` or `<env>/bin/<script>`.

    Skips the reader of this tool's own output (#4894): a process whose only
    tie is a `cwd` in the worktree and that holds the read end of the pipe on
    this tool's fd 1 or fd 2 -- `tail` in `... --evict-venv 2>&1 | tail`, a
    sibling in the same shell pipeline, not an ancestor. When that cannot be
    decided (its fd table cannot be read), the process stays on the list and
    its entry says so.
    """
    import psutil

    worktree_root = str(worktree_path.resolve()).lower().rstrip("\\/")
    env_roots = [
        str(env_path).lower().rstrip("\\/")
        for env_path in poetry_env_paths(worktree_path)
        if not _path_under(str(env_path), worktree_root)
    ]
    all_roots = [worktree_root, *env_roots]
    mine = _own_lineage()
    own_pipes = _own_output_pipes()
    found: list[tuple[int, str]] = []
    for proc in psutil.process_iter(["pid", "name", "exe", "cwd", "cmdline"]):
        info = proc.info
        if info["pid"] in mine:
            continue
        exe = info.get("exe")
        cwd = info.get("cwd")
        cmdline = [arg for arg in (info.get("cmdline") or ()) if arg]
        runs_from = bool(exe) and any(_path_under(exe, root) for root in all_roots)
        runs_from = runs_from or any(
            _path_under(arg, env_root) for arg in cmdline for env_root in env_roots
        )
        sits_in = bool(cwd) and any(_path_under(cwd, root) for root in all_roots)
        if not (runs_from or sits_in):
            continue
        name = info.get("name") or "?"
        names_a_root = any(_path_under(arg, root) for arg in cmdline for root in all_roots)
        if own_pipes and not runs_from and not names_a_root:
            try:
                reads_my_output = bool(_pipes_read_by(info["pid"]) & own_pipes)
            except psutil.Error as exc:
                # #4894 R3: undecided is busy, and the refusal says why.
                name = (
                    f"{name}; could not check whether it only reads this tool's output pipe: "
                    f"{type(exc).__name__}: {exc}"
                )
            else:
                if reads_my_output:
                    continue
        found.append((info["pid"], name))
    return found


def evict_poetry_venv(worktree_path: Path) -> None:
    """Evict poetry virtualenvs tied to the worktree path.

    On Ubuntu (`virtualenvs.in-project = false`), Poetry creates a cached
    virtualenv under `~/.cache/pypoetry/virtualenvs/` keyed to the worktree's
    path; `git worktree remove` cannot reach it, so leaving it behind creates an
    orphan cache entry (#4498). On Windows (`virtualenvs.in-project = true`),
    Poetry keeps `.venv` inside the worktree where `git worktree remove` deletes
    it, though `--evict-venv` still removes it explicitly if requested.

    Running `poetry env remove --all` inside the worktree before removal
    evicts the worktree's Poetry environment. Refuses while any other process
    runs from the worktree or its cached Poetry environment (#3614, #3626, #4498).

    Args:
        worktree_path: Path to the worktree being cleaned.
    """
    # #3528: `poetry env remove --all` run in a main checkout evicts the venv
    # every worktree test run borrows.
    require_linked_worktree(worktree_path)
    pyproject = worktree_path / "pyproject.toml"
    if not pyproject.exists():
        msg = f"ERROR: --evict-venv requested, but {pyproject} does not exist; cannot evict poetry venv."
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="requested poetry venv eviction could not run",
            where="tools/archive_worktree_lineage.py:evict_poetry_venv",
            cause=msg,
            consequence="eviction aborted with exit 1",
        )
        raise SystemExit(msg)

    # #3614, #3626: never pull the environment out from under a running tier.
    users = processes_using(worktree_path)
    if users:
        listing = "; ".join(f"PID {pid} ({name})" for pid, name in users)
        msg = (
            f"ERROR: Refusing to evict the environment: running from {worktree_path}: {listing}. "
            "Let it finish, then run this again."
        )
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="poetry venv eviction refused due to running processes",
            where="tools/archive_worktree_lineage.py:evict_poetry_venv",
            cause=msg,
            consequence="eviction aborted with exit 1",
        )
        raise SystemExit(msg)

    print("  WARNING: removing this worktree's poetry environment. Tests cannot run "
          "in the worktree afterwards without `poetry install`.")
    print("  Evicting poetry-cached virtualenvs (so the worktree can be removed cleanly)...")
    result = subprocess.run(
        ["poetry", "env", "remove", "--all"],
        cwd=str(worktree_path),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        # poetry prints one line per env removed; keep it minimal
        output = (result.stdout or "").strip()
        if output:
            # Indent each line under the parent bullet
            for line in output.splitlines():
                print(f"    {line}")
        else:
            print("    No poetry venvs were cached for this worktree.")
    else:
        err = (result.stderr or result.stdout or "").strip()
        cause = f"`poetry env remove --all` returned {result.returncode}: {err[:200]}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="poetry venv eviction failed",
            where="tools/archive_worktree_lineage.py:evict_poetry_venv",
            cause=cause,
            consequence="eviction failed with exit 1",
        )
        raise SystemExit(1)


def main():
    """Main entry point for CLI usage."""
    parser = argparse.ArgumentParser(description="Archive worktree lineage before deletion")
    parser.add_argument("--worktree", required=True, help="Path to worktree")
    parser.add_argument("--issue", required=True, type=int, help="Issue number")
    parser.add_argument("--main-repo", default=".", help="Path to main repo (default: cwd)")
    parser.add_argument("--no-stage", action="store_true", help="Skip git add")
    parser.add_argument(
        "--evict-venv", action="store_true",
        help="Also remove the worktree's poetry environment (#3626). Refused while "
             "any other process runs from the worktree.",
    )
    args = parser.parse_args()

    worktree = Path(args.worktree).resolve()
    main_repo = Path(args.main_repo).resolve()

    # #3528: before any step that deletes, moves or evicts anything.
    require_linked_worktree(worktree)

    print(f"Archiving lineage from {worktree}")

    # Archive lineage
    archived = archive_lineage(worktree, args.issue, main_repo)

    # Stage in repo
    if archived and not args.no_stage:
        stage_archived(main_repo, args.issue)

    # Opt-in only (#3614, #3626): an in-project environment goes with the worktree.
    if args.evict_venv:
        evict_poetry_venv(worktree)

    # #3803: the merge driver removes the worktree after the merge; never by hand.
    print("\nDone. Commit what was staged, then land the branch with the merge driver, "
          "which removes the worktree after the merge.")


if __name__ == "__main__":
    main()
