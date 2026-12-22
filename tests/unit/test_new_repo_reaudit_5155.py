"""Regression tests for tools/new_repo.py re-audit fixes (#5155).

Covers:
  - R1: Non-PyPI `--lang python` sets `[tool.poetry] package-mode = false` so
        Poetry 2.x `poetry install` succeeds without a `src/<pkg>/` package.
  - R2: `GITIGNORE_TEMPLATE` directly ignores `/data/` without depending on a
        machine-local global gitignore, while leaving `data-g/` and
        `data-dl/README.md` tracked.
  - R3: Steps 18 and 19 (`configure_branch_protection` pre-check and
        `create_canonical_labels`) use `_request_with_retry` with the in-process
        classic PAT instead of shelling out to `gh` CLI.
  - R4: `verify_branch_protection_on_origin` verifies all 6 protection fields:
        `enforce_admins`, review count, `pr-sentinel / issue-reference` check,
        `strict == REQUIRED_STATUS_CHECKS_STRICT`, `allow_force_pushes=False`,
        and `allow_deletions=False`.
  - R5: Step 14 repository starring uses `_request_with_retry`.
"""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import _branch_protection
import new_repo


class TestNonPypiPackageModeFalse5155:
    """R1: non-PyPI Python scaffolds set package-mode = false for Poetry 2.x."""

    def test_ensure_package_mode_false_appends_table_for_pep621(self) -> None:
        src = (
            '[project]\n'
            'name = "demo"\n'
            'version = "0.1.0"\n'
            'requires-python = ">=3.12,<4.0"\n'
        )
        out = new_repo._ensure_package_mode_false(src)
        assert out is not None
        parsed = tomllib.loads(out)
        assert parsed["tool"]["poetry"]["package-mode"] is False
        # Idempotent on repeat call
        assert new_repo._ensure_package_mode_false(out) == out

    def test_ensure_package_mode_false_inserts_into_existing_tool_poetry(self) -> None:
        src = '[tool.poetry]\nname = "demo"\ndescription = ""\n'
        out = new_repo._ensure_package_mode_false(src)
        assert out is not None
        parsed = tomllib.loads(out)
        assert parsed["tool"]["poetry"]["package-mode"] is False
        assert new_repo._ensure_package_mode_false(out) == out

    def test_ensure_package_mode_false_preserves_explicit_setting(self) -> None:
        src = '[tool.poetry]\npackage-mode = true\nname = "demo"\n'
        assert new_repo._ensure_package_mode_false(src) == src

    def test_ensure_package_mode_false_returns_none_on_malformed_pyproject(self) -> None:
        assert new_repo._ensure_package_mode_false('name = "x"\n') is None

    def test_create_python_project_non_pypi_sets_package_mode_false(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        project = tmp_path / "InternalTool"
        project.mkdir()
        (project / "LICENSE").write_text("MIT\n", encoding="utf-8")

        def fake_run(cmd, cwd=None, check=False, timeout=60):
            if cmd[:2] == ["poetry", "init"]:
                (Path(cwd) / "pyproject.toml").write_text(
                    '[project]\n'
                    'name = "internaltool"\n'
                    'version = "0.1.0"\n'
                    'description = ""\n'
                    'license = "MIT"\n'
                    'requires-python = "^3.12"\n'
                    'dependencies = []\n'
                    '\n'
                    '[build-system]\n'
                    'requires = ["poetry-core>=2.0.0,<3.0.0"]\n'
                    'build-backend = "poetry.core.masonry.api"\n',
                    encoding="utf-8",
                )
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(new_repo, "run_command", fake_run)
        ok = new_repo.create_python_project(
            project, "InternalTool", "mit", enable_pypi=False
        )
        assert ok is True
        assert not (project / "src" / "internaltool").exists()
        parsed = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
        assert parsed["tool"]["poetry"]["package-mode"] is False

    @pytest.mark.skipif(shutil.which("poetry") is None, reason="poetry not installed")
    def test_real_poetry_non_pypi_passes_check_lock_and_install(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Real Poetry 2.x init -> lock -> check --lock -> install with enable_pypi=False."""
        project = tmp_path / "RealInternalPkg"
        project.mkdir()
        (project / "LICENSE").write_text("MIT\n", encoding="utf-8")

        clean_env = dict(os.environ)
        clean_env.pop("VIRTUAL_ENV", None)
        clean_env.pop("POETRY_ACTIVE", None)

        def offline_run(cmd, cwd=None, check=False, timeout=60):
            if cmd[:2] == ["poetry", "add"]:
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
            return subprocess.run(
                cmd,
                cwd=cwd,
                check=check,
                capture_output=True,
                text=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
                env=clean_env,
            )

        monkeypatch.setattr(new_repo, "run_command", offline_run)
        try:
            ok = new_repo.create_python_project(
                project, "RealInternalPkg", "mit", enable_pypi=False
            )
            assert ok is True

            parsed = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
            assert parsed["tool"]["poetry"]["package-mode"] is False

            chk = subprocess.run(
                ["poetry", "-C", str(project), "check", "--lock"],
                check=False,
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=60,
            )
            assert chk.returncode == 0, chk.stdout + "\n" + chk.stderr

            inst = subprocess.run(
                ["poetry", "-C", str(project), "install", "--no-interaction"],
                check=False,
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=120,
            )
            assert inst.returncode == 0, inst.stdout + "\n" + inst.stderr
        finally:
            subprocess.run(
                ["poetry", "-C", str(project), "env", "remove", "--all"],
                check=False,
                capture_output=True,
                text=True,
                env=clean_env,
                timeout=60,
            )


class TestGitignoreDataDir5155:
    """R2: /data/ is ignored directly in repo .gitignore without breaking data-g/ or data-dl/."""

    def test_gitignore_ignores_data_without_global_excludesfile(self, tmp_path: Path) -> None:
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        new_repo.create_gitignore(tmp_path)

        def check_ignore(relpath: str) -> int:
            res = subprocess.run(
                ["git", "-c", "core.excludesfile=/dev/null", "check-ignore", "-q", relpath],
                cwd=tmp_path,
                check=False,
            )
            return res.returncode

        assert check_ignore("data/scratch-2026-12-21/body.md") == 0
        assert check_ignore("data/unleashed/session.jsonl") == 0
        assert check_ignore("data-g/README.md") == 1
        assert check_ignore("data-dl/README.md") == 1
        assert check_ignore("data-dl/paper.pdf") == 0
        assert check_ignore("data-dl/audio/.gitkeep") == 1
        assert check_ignore("data-dl/transcripts/.gitkeep") == 1
        assert check_ignore("data-dl/reference/.gitkeep") == 1
        assert check_ignore("data-dl/audio/recording.mp3") == 0
        assert check_ignore("data-dl/transcripts/whisper.txt") == 0
        assert check_ignore("data-dl/reference/contract.pdf") == 0


class TestClassicPatRestSteps14_18_19_5155:
    """R3 & R5: Steps 14, 18, and 19 use _request_with_retry with classic PAT, never gh CLI."""

    def test_configure_branch_protection_uses_rest_without_gh_cli(self, monkeypatch) -> None:
        calls: list[tuple[str, str, str]] = []

        def forbid_subprocess(*a, **k):
            raise AssertionError(f"subprocess.run must not be called: {a}")

        def fake_req(method, url, pat, **kwargs):
            calls.append((method, url, pat))
            return SimpleNamespace(status_code=200, text="{}")

        monkeypatch.setattr(new_repo.subprocess, "run", forbid_subprocess)
        monkeypatch.setattr(new_repo, "_request_with_retry", fake_req)

        assert new_repo.configure_branch_protection("owner", "Demo", "classic-pat") is True
        assert calls == [
            ("GET", f"{new_repo._GH_API}/repos/owner/Demo/branches/main", "classic-pat"),
            ("PUT", f"{new_repo._GH_API}/repos/owner/Demo/branches/main/protection", "classic-pat"),
        ]

    def test_create_canonical_labels_uses_rest_without_gh_cli_and_patches_on_422(
        self, monkeypatch
    ) -> None:
        calls: list[tuple[str, str, str]] = []

        def forbid_cli(*a, **k):
            raise AssertionError(f"CLI subprocess must not be called: {a}")

        responses = iter([
            SimpleNamespace(status_code=201, text="{}"),
            SimpleNamespace(status_code=422, text="already_exists"),
            SimpleNamespace(status_code=200, text="{}"),
        ])

        def fake_req(method, url, pat, **kwargs):
            calls.append((method, url, pat))
            return next(responses)

        monkeypatch.setattr(new_repo, "run_command", forbid_cli)
        monkeypatch.setattr(new_repo.subprocess, "run", forbid_cli)
        monkeypatch.setattr(new_repo, "_request_with_retry", fake_req)

        created, total = new_repo.create_canonical_labels("owner", "Demo", "classic-pat")
        assert (created, total) == (2, 2)
        assert calls == [
            ("POST", f"{new_repo._GH_API}/repos/owner/Demo/labels", "classic-pat"),
            ("POST", f"{new_repo._GH_API}/repos/owner/Demo/labels", "classic-pat"),
            ("PATCH", f"{new_repo._GH_API}/repos/owner/Demo/labels/lld", "classic-pat"),
        ]

    def test_step14_starring_uses_request_with_retry(self, tmp_path: Path, monkeypatch) -> None:
        hook_list = tmp_path / "hooks.txt"
        hook_list.write_text("", encoding="utf-8")
        monkeypatch.setattr(new_repo, "DEFAULT_POST_CREATE_HOOKS", hook_list)
        monkeypatch.setattr(new_repo, "DEFAULT_PR_SENTINEL_APP_GPG", tmp_path / "sentinel.gpg")
        monkeypatch.setattr(new_repo, "check_remote_repo_exists", lambda u, n: None)
        monkeypatch.setattr(new_repo, "create_python_project", lambda *a, **k: True)
        monkeypatch.setattr(new_repo, "validate_scaffold", lambda p: ([], []))
        monkeypatch.setattr(new_repo, "configure_repo_settings", lambda *a, **k: True)
        monkeypatch.setattr(new_repo, "configure_branch_protection", lambda *a, **k: True)
        monkeypatch.setattr(new_repo, "create_canonical_labels", lambda *a, **k: (2, 2))
        monkeypatch.setattr(
            new_repo,
            "enable_dependabot_for_repo",
            lambda *a, **k: SimpleNamespace(ok=True, actions={}),
        )
        monkeypatch.setattr(new_repo, "verify_branch_protection_on_origin", lambda *a, **k: (True, "ok"))
        monkeypatch.setattr(new_repo, "verify_repo_settings_on_origin", lambda *a, **k: (True, "ok"))
        monkeypatch.setattr(new_repo, "run_pr_sentinel_check", lambda *a, **k: ("pass", "ok"))
        monkeypatch.setattr(new_repo, "_deploy_workflows_via_contents_api", lambda *a, **k: (True, 0))

        real_run = subprocess.run

        def fake_run_command(cmd, cwd=None, check=True, **kwargs):
            if cmd[:2] in (["git", "init"], ["git", "config"], ["git", "add"], ["git", "commit"]):
                return real_run(
                    ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *cmd[1:]],
                    cwd=cwd, check=check, capture_output=True, text=True,
                )
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(new_repo, "run_command", fake_run_command)

        def fake_subproc_run(cmd, *a, **k):
            if cmd[:2] == ["git", "check-ignore"]:
                return real_run(cmd, *a, **k)
            if cmd[:3] == ["git", "remote", "get-url"]:
                return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="")
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(new_repo.subprocess, "run", fake_subproc_run)

        class _PatSession:
            def __init__(self, *_a, **_k):
                pass

            def __enter__(self):
                return "classic-pat"

            def __exit__(self, *exc):
                return False

        monkeypatch.setattr(new_repo, "classic_pat_session", _PatSession)

        def forbid_bare_put(*a, **k):
            raise AssertionError("Step 14 must use _request_with_retry, not bare requests.put")

        monkeypatch.setattr(
            new_repo,
            "requests",
            SimpleNamespace(
                post=lambda *a, **k: SimpleNamespace(status_code=201, text="{}"),
                get=lambda *a, **k: SimpleNamespace(status_code=200, text="{}"),
                put=forbid_bare_put,
            ),
        )

        retry_calls: list[tuple[str, str, str]] = []

        def fake_retry(method, url, pat, **kwargs):
            retry_calls.append((method, url, pat))
            return SimpleNamespace(status_code=204, text="")

        monkeypatch.setattr(new_repo, "_request_with_retry", fake_retry)

        args = new_repo.build_parser().parse_args(["DemoStar", "--lang", "none"])
        new_repo._create_repo(tmp_path / "DemoStar", args, "owner")
        assert ("PUT", f"{new_repo._GH_API}/user/starred/owner/DemoStar", "classic-pat") in retry_calls


class TestVerifyBranchProtectionSixFields5155:
    """R4: verify_branch_protection_on_origin enforces strict, allow_force_pushes, allow_deletions."""

    @staticmethod
    def _valid_payload() -> dict:
        return {
            "enforce_admins": {"enabled": True},
            "required_pull_request_reviews": {"required_approving_review_count": 1},
            "required_status_checks": {
                "strict": _branch_protection.REQUIRED_STATUS_CHECKS_STRICT,
                "contexts": ["pr-sentinel / issue-reference"],
            },
            "allow_force_pushes": {"enabled": False},
            "allow_deletions": {"enabled": False},
        }

    def test_fails_when_strict_mismatches_standard(self, monkeypatch) -> None:
        payload = self._valid_payload()
        payload["required_status_checks"]["strict"] = not _branch_protection.REQUIRED_STATUS_CHECKS_STRICT
        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda *a, **k: SimpleNamespace(status_code=200, text="", json=lambda: payload),
        )
        ok, msg = new_repo.verify_branch_protection_on_origin("owner", "repo", "pat")
        assert ok is False
        assert "strict" in msg

    def test_fails_when_allow_force_pushes_enabled(self, monkeypatch) -> None:
        payload = self._valid_payload()
        payload["allow_force_pushes"] = {"enabled": True}
        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda *a, **k: SimpleNamespace(status_code=200, text="", json=lambda: payload),
        )
        ok, msg = new_repo.verify_branch_protection_on_origin("owner", "repo", "pat")
        assert ok is False
        assert "allow_force_pushes" in msg

    def test_fails_when_allow_deletions_enabled(self, monkeypatch) -> None:
        payload = self._valid_payload()
        payload["allow_deletions"] = {"enabled": True}
        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda *a, **k: SimpleNamespace(status_code=200, text="", json=lambda: payload),
        )
        ok, msg = new_repo.verify_branch_protection_on_origin("owner", "repo", "pat")
        assert ok is False
        assert "allow_deletions" in msg

    def test_fails_when_force_pushes_and_deletions_omitted(self, monkeypatch) -> None:
        payload = self._valid_payload()
        del payload["allow_force_pushes"]
        del payload["allow_deletions"]
        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda *a, **k: SimpleNamespace(status_code=200, text="", json=lambda: payload),
        )
        ok, msg = new_repo.verify_branch_protection_on_origin("owner", "repo", "pat")
        assert ok is False
        assert "allow_force_pushes" in msg
        assert "allow_deletions" in msg


class TestZeroRegex5155:
    """Confirm neither new_repo.py nor these regression tests import regex modules."""

    @pytest.mark.parametrize("path", [TOOLS_DIR / "new_repo.py", Path(__file__)])
    def test_no_regex_imports(self, path: Path) -> None:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert "re" not in imported
        assert "regex" not in imported
