"""`--evict-venv` does not count the reader of its own output pipe (#4894).

`... --evict-venv 2>&1 | tail -n 20` used to refuse and alert: `tail` is a
sibling of the tool in the shell pipeline, not an ancestor, so `_own_lineage`
did not skip it, and its `cwd` is the worktree. `processes_using` now skips a
process whose only tie is that `cwd` and that holds the read end of the pipe on
the tool's fd 1 or fd 2.

Every test here runs the real tool code in a real child process whose stdout
and stderr are a real pipe read by a real `tail` with the worktree as `cwd`.
The child swaps `alert.alert_operator` for a recorder that writes each call to
a file, as `tests/conftest.py` does in-process, so a refusal never emails.

T1 (R1, R2): the `tail` reader is not listed and eviction completes, exit 0.
T2 (R2, R4): an unrelated long-running child with `cwd` in the worktree is
    listed and eviction exits 1.
T3 (R2): T2 alerts exactly once; T1 alerts zero times.
T4 (R3): when the fd inspection raises `psutil.Error`, the reader stays
    listed, the refusal names the pipe case, and eviction exits 1.
T5 (R2): a process holding only the write end of a pipe is not its reader.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import tools.archive_worktree_lineage as awl

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("tail") is None,
    reason="the pipe-reader check reads /proc and the tests pipe into a real tail",
)

needs_poetry = pytest.mark.skipif(shutil.which("poetry") is None, reason="poetry is not on PATH")

MINIMAL_PYPROJECT = """\
[project]
name = "sample-worktree-4894"
version = "0.1.0"
requires-python = ">=3.10"

[build-system]
requires = ["poetry-core"]
build-backend = "poetry.core.masonry.api"
"""

# The child the tests pipe into `tail`: the real tool, its alerts recorded.
DRIVER = """\
import json
import sys
from pathlib import Path

root, worktree, main_repo, alerts_path, mode = sys.argv[1:6]
sys.path.insert(0, root)

import psutil

import tools.archive_worktree_lineage as awl
from assemblyzero.core import alert

calls = []


def record(**kwargs):
    calls.append(kwargs)
    Path(alerts_path).write_text(json.dumps(calls), encoding="utf-8")
    return kwargs


alert.alert_operator = record

if mode == "fd-error":
    def unreadable(pid):
        raise psutil.AccessDenied(pid, msg="fd table unreadable in this test")

    awl._pipes_read_by = unreadable

print("USING " + json.dumps(awl.processes_using(Path(worktree))), flush=True)
sys.argv = [
    "archive_worktree_lineage.py", "--worktree", worktree, "--issue", "4894",
    "--main-repo", main_repo, "--evict-venv",
]
awl.main()
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout


def _isolated_poetry_env(tmp_path: Path) -> dict[str, str]:
    cache_dir = tmp_path / "poetry-cache"
    (cache_dir / "virtualenvs").mkdir(parents=True)
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    env["POETRY_CACHE_DIR"] = str(cache_dir)
    env["POETRY_VIRTUALENVS_IN_PROJECT"] = "false"
    env["POETRY_VIRTUALENVS_PATH"] = str(cache_dir / "virtualenvs")
    env["POETRY_VIRTUALENVS_CREATE"] = "true"
    return env


def _make_linked_worktree(tmp_path: Path) -> tuple[Path, Path]:
    main_repo = tmp_path / "main-repo"
    main_repo.mkdir()
    _git(main_repo, "init", "-b", "main")
    _git(main_repo, "config", "user.email", "test@example.com")
    _git(main_repo, "config", "user.name", "Test")
    (main_repo / "pyproject.toml").write_text(MINIMAL_PYPROJECT, encoding="utf-8")
    _git(main_repo, "add", "pyproject.toml")
    _git(main_repo, "commit", "-m", "init")
    worktree = tmp_path / "main-repo-4894"
    _git(main_repo, "worktree", "add", "-b", "4894-test", str(worktree), "main")
    return main_repo, worktree


def _run_tool_into_tail(
    tmp_path: Path, main_repo: Path, worktree: Path, env: dict[str, str], mode: str
) -> tuple[int, str, list[list], int, list[dict]]:
    """Run the tool with stdout and stderr piped to a real `tail` whose cwd is the worktree.

    Returns the tool's exit code, tail's output, the `processes_using` result
    the tool printed, tail's PID, and the alerts the tool recorded.
    """
    driver = tmp_path / "driver_4894.py"
    driver.write_text(DRIVER, encoding="utf-8")
    alerts_path = tmp_path / "alerts.json"
    tool = subprocess.Popen(
        [sys.executable, str(driver), str(ROOT), str(worktree), str(main_repo),
         str(alerts_path), mode],
        cwd=str(worktree),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    tail = subprocess.Popen(
        ["tail", "-n", "50"], stdin=tool.stdout, stdout=subprocess.PIPE, cwd=str(worktree)
    )
    tool.stdout.close()  # tail is now the only reader
    try:
        tool.wait(timeout=180)
        output = tail.communicate(timeout=30)[0].decode("utf-8", "replace")
    finally:
        for proc in (tool, tail):
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
    using_lines = [line for line in output.splitlines() if line.startswith("USING ")]
    assert len(using_lines) == 1, output
    using = json.loads(using_lines[0][len("USING "):])
    alerts = json.loads(alerts_path.read_text(encoding="utf-8")) if alerts_path.exists() else []
    return tool.returncode, output, using, tail.pid, alerts


@needs_poetry
def test_t1_t3_tail_reading_the_tools_output_does_not_block_eviction(tmp_path):
    """T1, T3, AC1: piped through tail, eviction completes with exit 0 and no alert."""
    env = _isolated_poetry_env(tmp_path)
    main_repo, worktree = _make_linked_worktree(tmp_path)
    subprocess.run(
        ["poetry", "env", "use", sys.executable],
        cwd=str(worktree), env=env, capture_output=True, text=True, check=True,
    )
    listed = subprocess.run(
        ["poetry", "env", "list", "--full-path"],
        cwd=str(worktree), env=env, capture_output=True, text=True, check=True,
    )
    cached_envs = awl._parse_poetry_env_list(listed.stdout)
    assert len(cached_envs) == 1 and cached_envs[0].is_dir()

    code, output, using, tail_pid, alerts = _run_tool_into_tail(
        tmp_path, main_repo, worktree, env, "normal"
    )

    assert tail_pid not in [pid for pid, _name in using], output
    assert code == 0, output
    assert "Refusing to evict" not in output
    assert "WARNING: removing this worktree's poetry environment" in output
    assert alerts == []
    assert not cached_envs[0].exists()


@needs_poetry
def test_t2_t3_unrelated_process_in_worktree_still_refuses_and_alerts_once(tmp_path):
    """T2, T3, AC2: a real child with cwd in the worktree and no tie to the pipe still blocks."""
    env = _isolated_poetry_env(tmp_path)
    main_repo, worktree = _make_linked_worktree(tmp_path)
    sleeper = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)"], cwd=str(worktree)
    )
    try:
        code, output, using, tail_pid, alerts = _run_tool_into_tail(
            tmp_path, main_repo, worktree, env, "normal"
        )
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=10)

    pids = [pid for pid, _name in using]
    assert sleeper.pid in pids, output
    assert tail_pid not in pids, output
    assert code == 1, output
    assert f"Refusing to evict the environment: running from {worktree}" in output
    assert f"PID {sleeper.pid}" in output
    assert len(alerts) == 1, alerts
    assert alerts[0]["what"] == "poetry venv eviction refused due to running processes"


@needs_poetry
def test_t4_uninspectable_reader_is_kept_busy_and_named(tmp_path):
    """T4, AC3: when the fd inspection raises psutil.Error, the reader stays busy and the refusal says why."""
    env = _isolated_poetry_env(tmp_path)
    main_repo, worktree = _make_linked_worktree(tmp_path)

    code, output, using, tail_pid, alerts = _run_tool_into_tail(
        tmp_path, main_repo, worktree, env, "fd-error"
    )

    entries = {pid: name for pid, name in using}
    assert tail_pid in entries, output
    assert "could not check whether it only reads this tool's output pipe" in entries[tail_pid]
    assert "AccessDenied" in entries[tail_pid]
    assert code == 1, output
    assert f"PID {tail_pid} (tail; could not check whether it only reads this tool's output pipe" in output
    assert len(alerts) == 1, alerts


def test_t5_reader_and_writer_of_a_pipe_are_told_apart(tmp_path):
    """T5: `_pipes_read_by` names the pipe for its reader, not for a process that only writes it."""
    read_fd, write_fd = os.pipe()
    try:
        info = os.fstat(read_fd)
        pipe_id = (info.st_dev, info.st_ino)
        reader = subprocess.Popen(["tail", "-n", "1"], stdin=read_fd, cwd=str(tmp_path))
        writer = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)"],
            stdin=subprocess.DEVNULL, stdout=write_fd, cwd=str(tmp_path),
        )
    finally:
        os.close(read_fd)
    try:
        assert pipe_id in awl._pipes_read_by(reader.pid)
        assert pipe_id not in awl._pipes_read_by(writer.pid)
    finally:
        writer.terminate()
        writer.wait(timeout=10)
        os.close(write_fd)
        reader.wait(timeout=10)


def test_t5_own_output_pipes_reads_fd_1_and_2(tmp_path):
    """`_own_output_pipes` reports the pipe on fd 1 in a real child, and nothing for a file."""
    probe = (
        "import sys, json\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "import tools.archive_worktree_lineage as awl\n"
        "sys.stderr.write(json.dumps(sorted(awl._own_output_pipes())))\n"
    )
    to_file = tmp_path / "out.txt"
    with to_file.open("wb") as handle:
        on_file = subprocess.run(
            [sys.executable, "-c", probe], stdout=handle, stderr=subprocess.PIPE, check=True
        )
    # fd 1 is a file and fd 2 the pipe this test reads: exactly one pipe.
    assert len(json.loads(on_file.stderr)) == 1
    on_pipes = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, check=True
    )
    assert len(json.loads(on_pipes.stderr)) == 2
