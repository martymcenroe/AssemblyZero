"""pr-sentinel deploys only from a clean main equal to main on origin (#4698).

pr-sentinel holds the Cerberus App key as a Worker secret, so the code that is
deployed decides what Cerberus approves. `npm run deploy` must refuse, before
`wrangler deploy` runs, unless the checkout is on `main`, its HEAD is the commit
`main` points to on origin, and `sentinel/` has no uncommitted change.

Every test runs the real `npm run deploy` in a fixture repository under
tmp_path: the real `sentinel/package.json` and preflight script, a bare origin,
and a stand-in `wrangler` on `node_modules/.bin` that records that it ran. The
stand-in is the only thing that is not real; it is what a refused deploy must
never reach. The sentinel's own Vitest suite does not run in CI, so the gate is
tested here, where CI runs it on every pull request.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

SENTINEL = Path(__file__).resolve().parents[2] / "sentinel"
PREFLIGHT = SENTINEL / "scripts" / "deploy-preflight.mjs"

STUB_JS = (
    "const fs = require('fs');\n"
    "const path = require('path');\n"
    "fs.writeFileSync(path.join(__dirname, '..', 'wrangler-ran.txt'),"
    " process.argv.slice(2).join(' '));\n"
)
STUB_SH = '#!/bin/sh\nexec node "$(dirname "$0")/wrangler-stub.cjs" "$@"\n'
STUB_CMD = '@node "%~dp0wrangler-stub.cjs" %*\r\n'


def _run(args: list[str], cwd: Path, *, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=check,
    )


def _git(repo: Path, *args: str) -> str:
    result = _run(["git", "-C", str(repo), *args], repo)
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout.strip()


def _commit(repo: Path, rel: str, text: str, message: str) -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def _install_stub_wrangler(sentinel: Path) -> None:
    bin_dir = sentinel / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "wrangler-stub.cjs").write_text(STUB_JS, encoding="utf-8")
    (bin_dir / "wrangler.cmd").write_text(STUB_CMD, encoding="utf-8")
    shim = bin_dir / "wrangler"
    shim.write_text(STUB_SH, encoding="utf-8")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A clean main, pushed to a bare origin, laid out like AssemblyZero."""
    origin = tmp_path / "origin.git"
    _run(["git", "init", "-q", "--bare", "--initial-branch=main", str(origin)], tmp_path, check=True)
    root = tmp_path / "AssemblyZero"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "core.autocrlf", "false")
    sentinel = root / "sentinel"
    (sentinel / "scripts").mkdir(parents=True)
    (sentinel / "src").mkdir()
    shutil.copyfile(SENTINEL / "package.json", sentinel / "package.json")
    shutil.copyfile(SENTINEL / ".gitignore", sentinel / ".gitignore")
    shutil.copyfile(PREFLIGHT, sentinel / "scripts" / PREFLIGHT.name)
    (sentinel / "src" / "index.js").write_text("export default {};\n", encoding="utf-8")
    (root / "README.md").write_text("base\n", encoding="utf-8")
    _install_stub_wrangler(sentinel)
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "base")
    _git(root, "remote", "add", "origin", str(origin))
    _git(root, "push", "-qu", "origin", "main")
    return root


def _deploy(repo: Path) -> tuple[subprocess.CompletedProcess, bool, str]:
    """Run `npm run deploy` in sentinel/; return the run, whether wrangler ran, and all output."""
    npm = shutil.which("npm")
    assert npm, "npm is not on PATH; the pr-sentinel deploy gate needs Node to be tested"
    sentinel = repo / "sentinel"
    marker = sentinel / "node_modules" / "wrangler-ran.txt"
    if marker.exists():
        marker.unlink()
    env = {**os.environ, "NPM_CONFIG_UPDATE_NOTIFIER": "false", "NPM_CONFIG_FUND": "false"}
    result = subprocess.run(
        [npm, "run", "deploy"], cwd=sentinel, capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, check=False,
    )
    return result, marker.exists(), result.stdout + result.stderr


def _assert_refused(repo: Path, *named: str) -> str:
    result, wrangler_ran, output = _deploy(repo)
    assert result.returncode != 0, output
    assert not wrangler_ran, f"wrangler ran on a refused deploy:\n{output}"
    assert "pr-sentinel deploy refused" in output, output
    for text in named:
        assert text in output, f"the refusal does not name {text!r}:\n{output}"
    return output


class TestPasses:
    def test_clean_main_equal_to_origin_deploys(self, repo: Path) -> None:
        head = _git(repo, "rev-parse", "HEAD")
        result, wrangler_ran, output = _deploy(repo)
        assert result.returncode == 0, output
        assert "pr-sentinel deploy preflight passed" in output, output
        assert head in output, output
        assert wrangler_ran, output
        marker = repo / "sentinel" / "node_modules" / "wrangler-ran.txt"
        assert marker.read_text(encoding="utf-8") == "deploy"

    def test_a_change_outside_sentinel_does_not_block(self, repo: Path) -> None:
        (repo / "README.md").write_text("edited elsewhere\n", encoding="utf-8")
        (repo / "notes.txt").write_text("untracked elsewhere\n", encoding="utf-8")
        result, wrangler_ran, output = _deploy(repo)
        assert result.returncode == 0, output
        assert wrangler_ran, output


class TestRefusesTheBranch:
    def test_another_branch_at_the_same_commit(self, repo: Path) -> None:
        _git(repo, "switch", "-q", "-c", "feature-x")
        _assert_refused(repo, "feature-x", "not main")

    def test_detached_head(self, repo: Path) -> None:
        head = _git(repo, "rev-parse", "HEAD")
        _git(repo, "switch", "-q", "--detach")
        _assert_refused(repo, "detached", head)


class TestRefusesUncommittedChanges:
    def test_a_modified_tracked_file(self, repo: Path) -> None:
        (repo / "sentinel" / "src" / "index.js").write_text("export default 1;\n", encoding="utf-8")
        _assert_refused(repo, "sentinel/src/index.js")

    def test_a_staged_new_file(self, repo: Path) -> None:
        (repo / "sentinel" / "src" / "extra.js").write_text("export const x = 1;\n", encoding="utf-8")
        _git(repo, "add", "sentinel/src/extra.js")
        _assert_refused(repo, "sentinel/src/extra.js")

    def test_an_untracked_file(self, repo: Path) -> None:
        # wrangler reads wrangler.jsonc ahead of wrangler.toml, so an untracked
        # config file alone can change what is deployed.
        (repo / "sentinel" / "wrangler.jsonc").write_text("{}\n", encoding="utf-8")
        _assert_refused(repo, "sentinel/wrangler.jsonc")

    def test_every_changed_file_is_named(self, repo: Path) -> None:
        (repo / "sentinel" / "src" / "index.js").write_text("export default 2;\n", encoding="utf-8")
        (repo / "sentinel" / "src" / "new.js").write_text("export const y = 2;\n", encoding="utf-8")
        _assert_refused(repo, "sentinel/src/index.js", "sentinel/src/new.js", "2 uncommitted")


class TestRefusesTheCommit:
    def test_a_commit_origin_does_not_have(self, repo: Path) -> None:
        origin_sha = _git(repo, "rev-parse", "HEAD")
        local_sha = _commit(repo, "sentinel/src/index.js", "export default 3;\n", "unreviewed")
        _assert_refused(repo, local_sha, origin_sha)

    def test_main_behind_origin(self, repo: Path, tmp_path: Path) -> None:
        # Another clone moves main on origin; this checkout has not fetched, so
        # its own origin/main ref still equals HEAD.
        stale_sha = _git(repo, "rev-parse", "HEAD")
        other = tmp_path / "other"
        _run(["git", "clone", "-q", str(tmp_path / "origin.git"), str(other)], tmp_path, check=True)
        _git(other, "config", "user.email", "t@example.com")
        _git(other, "config", "user.name", "Test")
        newer_sha = _commit(other, "sentinel/src/index.js", "export default 4;\n", "newer")
        _git(other, "push", "-q", "origin", "main")
        assert _git(repo, "rev-parse", "origin/main") == stale_sha
        _assert_refused(repo, stale_sha, newer_sha)

    def test_a_locally_rewritten_origin_ref_does_not_count(self, repo: Path) -> None:
        origin_sha = _git(repo, "rev-parse", "HEAD")
        local_sha = _commit(repo, "sentinel/src/index.js", "export default 5;\n", "unreviewed")
        _git(repo, "update-ref", "refs/remotes/origin/main", local_sha)
        _assert_refused(repo, local_sha, origin_sha)


class TestRefusesWhatItCannotCheck:
    def test_an_unreadable_origin(self, repo: Path, tmp_path: Path) -> None:
        _git(repo, "remote", "set-url", "origin", str(tmp_path / "missing.git"))
        _assert_refused(repo, "could not read main from origin")


def test_the_real_deploy_script_runs_the_preflight_first() -> None:
    """The fixture copies the real package.json, so every test above exercises it;
    this names the contract outright for whoever edits the script."""
    scripts = json.loads((SENTINEL / "package.json").read_text(encoding="utf-8"))["scripts"]
    assert scripts["deploy"] == "node scripts/deploy-preflight.mjs && wrangler deploy"
