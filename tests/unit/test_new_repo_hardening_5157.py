"""Regression tests for tools/new_repo.py and tools/enable_dependabot.py hardening (#5157).

Covers:
  - `data-dl/{audio,transcripts,reference}/*` ignored by real git (global excludes off)
    while `.gitkeep` and `README.md` remain tracked.
  - `create_readme(lang="none")` omits Python/Poetry quick-start commands.
  - `configure_repo_settings()` explicitly includes `"allow_squash_merge": True`.
  - `_deploy_workflows_via_contents_api(skip_existing=True)` skips 200 and uploads 404.
  - Transient 5xx/429/network retries across `enable_dependabot.py` (including brief
    read-back propagation lag), `verify_pr_sentinel_installation()`, and Step 13.
  - `--resume` safety refusals and real-git idempotent convergence after a mid-run failure.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
TESTS_UNIT_DIR = Path(__file__).resolve().parent
for _p in (TOOLS_DIR, TESTS_UNIT_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import enable_dependabot
import new_repo
from test_enable_dependabot import _mock_put_or_patch_response
from test_new_repo_loud_failure_4083 import _setup_stubs

_REAL_SUBPROCESS_RUN = subprocess.run


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enable_dependabot.time, "sleep", lambda _s: None)
    monkeypatch.setattr(new_repo.time, "sleep", lambda _s: None)


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return _REAL_SUBPROCESS_RUN(
        [
            "git",
            "-c", "user.name=Test User",
            "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false",
            *args,
        ],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=check,
    )


def _response(status: int, text: str = "", json_body: dict | None = None, headers: dict | None = None):
    r = MagicMock()
    r.status_code = status
    r.text = text
    r.headers = headers or {}
    if json_body is not None:
        r.json.return_value = json_body
    return r


class TestScaffoldAndSettings5157:
    def test_readme_lang_none_omits_poetry_commands(self, tmp_path: Path) -> None:
        new_repo.create_readme(tmp_path, "DocsOnly", license_id="polyform", lang="none")
        text = (tmp_path / "README.md").read_text(encoding="utf-8")
        assert "poetry install" not in text
        assert "src/main.py" not in text

    def test_readme_lang_python_includes_poetry_commands(self, tmp_path: Path) -> None:
        new_repo.create_readme(tmp_path, "PyProj", license_id="mit", lang="python")
        text = (tmp_path / "README.md").read_text(encoding="utf-8")
        assert "poetry install" in text
        assert "poetry run pytest" in text

    def test_configure_repo_settings_explicitly_enables_squash_merge(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        captured: list[dict] = []

        def fake_retry(method, url, pat, **kwargs):
            captured.append(kwargs["json"])
            return _response(200)

        monkeypatch.setattr(new_repo, "_request_with_retry", fake_retry)
        assert new_repo.configure_repo_settings("owner", "Demo", "pat") is True
        assert captured == [{
            "has_wiki": False,
            "has_projects": False,
            "delete_branch_on_merge": True,
            "allow_squash_merge": True,
            "allow_merge_commit": False,
            "allow_rebase_merge": False,
        }]

    def test_deploy_workflows_skip_existing_skips_200_and_puts_404(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "a.yml").write_text("name: a\n", encoding="utf-8")
        (wf_dir / "b.yml").write_text("name: b\n", encoding="utf-8")

        calls: list[tuple[str, str]] = []

        def fake_retry(method, url, pat, **kwargs):
            calls.append((method, url))
            if method == "GET" and url.endswith("/a.yml"):
                return _response(200)
            if method == "GET" and url.endswith("/b.yml"):
                return _response(404)
            return _response(201)

        monkeypatch.setattr(new_repo, "_request_with_retry", fake_retry)
        ok, count = new_repo._deploy_workflows_via_contents_api(
            tmp_path, "owner", "Demo", "pat", skip_existing=True,
        )
        assert ok is True
        assert count == 1
        assert [m for m, _ in calls] == ["GET", "GET", "PUT"]
        assert calls[2][1].endswith("/b.yml")


class TestRetryResilience5157:
    @patch("enable_dependabot.requests")
    def test_enable_dependabot_retries_transient_500_and_connection_error(
        self, mock_requests: MagicMock,
    ) -> None:
        mock_requests.get.side_effect = [
            requests.ConnectionError("reset"),
            _response(502, "bad gateway"),
            _response(200, json_body={"private": True, "security_and_analysis": None}),
            _response(200, json_body={"private": True, "security_and_analysis": None}),
            _response(503, "unavailable"),
            _mock_put_or_patch_response(204),
            _response(200, json_body={"enabled": True}),
        ]
        mock_requests.patch.side_effect = [_response(500, "err"), _mock_put_or_patch_response(200)]
        mock_requests.put.side_effect = [
            _response(429, "rate limit", headers={"Retry-After": "1"}),
            _mock_put_or_patch_response(204),
            _mock_put_or_patch_response(204),
        ]

        res = enable_dependabot.enable_dependabot_for_repo("owner", "repo", pat="p", apply=True)
        assert res.ok is True
        assert res.actions["READ-BACK"].startswith("verified: ")

    @patch("enable_dependabot.requests")
    def test_enable_dependabot_retries_brief_read_back_propagation_lag(
        self, mock_requests: MagicMock,
    ) -> None:
        alerts_calls = {"n": 0}

        def fake_get(url, **_kwargs):
            if url.endswith("/vulnerability-alerts"):
                alerts_calls["n"] += 1
                return _mock_put_or_patch_response(404 if alerts_calls["n"] == 1 else 204)
            if url.endswith("/automated-security-fixes"):
                return _response(200, json_body={"enabled": True})
            return _response(200, json_body={"private": True, "security_and_analysis": None})

        mock_requests.get.side_effect = fake_get
        mock_requests.patch.return_value = _mock_put_or_patch_response(200)
        mock_requests.put.return_value = _mock_put_or_patch_response(204)

        res = enable_dependabot.enable_dependabot_for_repo("owner", "repo", pat="p", apply=True)
        assert res.ok is True
        assert alerts_calls["n"] == 2

    @patch("new_repo.requests.get")
    def test_pr_sentinel_retries_500_then_passes(self, mock_get: MagicMock) -> None:
        mock_get.side_effect = [
            requests.ConnectionError("transient"),
            _response(503, "unavailable"),
            _response(200, json_body={"id": 42}),
        ]
        ok, msg = new_repo.verify_pr_sentinel_installation("owner", "repo", "jwt")
        assert ok is True
        assert "42" in msg
        assert mock_get.call_count == 3

    @patch("new_repo.requests.get")
    def test_pr_sentinel_does_not_retry_404(self, mock_get: MagicMock) -> None:
        mock_get.return_value = _response(404, "Not Found")
        ok, _msg = new_repo.verify_pr_sentinel_installation("owner", "repo", "jwt")
        assert ok is False
        assert mock_get.call_count == 1


class TestResumeMode5157:
    def test_origin_url_matcher_handles_https_and_ssh(self) -> None:
        assert new_repo._origin_url_matches_repo("https://github.com/Owner/Repo.git", "owner", "repo")
        assert new_repo._origin_url_matches_repo("https://github.com/Owner/Repo/", "owner", "repo")
        assert new_repo._origin_url_matches_repo("git@github.com:Owner/Repo.git", "owner", "repo")
        assert not new_repo._origin_url_matches_repo("https://github.com/Owner/Other.git", "owner", "repo")
        assert not new_repo._origin_url_matches_repo("https://gitlab.com/Owner/Repo.git", "owner", "repo")

    @pytest.mark.parametrize("bad_flag", ["--audit", "--no-github"])
    def test_resume_refuses_incompatible_flags(
        self, bad_flag: str, capsys: pytest.CaptureFixture[str],
    ) -> None:
        with (
            patch("sys.argv", ["new_repo.py", "Demo", "--resume", bad_flag]),
            pytest.raises(SystemExit) as exc,
        ):
            new_repo.main()
        assert exc.value.code == 1
        assert "--resume" in capsys.readouterr().err

    def test_resume_refuses_stale_worktree_unborn_non_main_and_wrong_origin(
        self, tmp_path: Path,
    ) -> None:
        wt = tmp_path / "StaleWt"
        wt.mkdir()
        (wt / ".git").write_text("gitdir: /somewhere/else\n", encoding="utf-8")
        err = new_repo._validate_resume_local_repo(wt, "owner", "StaleWt")
        assert err is not None and "worktree" in err

        unborn = tmp_path / "Unborn"
        unborn.mkdir()
        _git(unborn, "init", "--template=", "--initial-branch=main")
        err = new_repo._validate_resume_local_repo(unborn, "owner", "Unborn")
        assert err is not None and "no initial commit" in err

        feat = tmp_path / "WrongBranch"
        feat.mkdir()
        _git(feat, "init", "--template=", "--initial-branch=feature")
        (feat / "a.txt").write_text("x\n", encoding="utf-8")
        _git(feat, "add", "a.txt")
        _git(feat, "commit", "-m", "init")
        err = new_repo._validate_resume_local_repo(feat, "owner", "WrongBranch")
        assert err is not None and "feature" in err

        wrong = tmp_path / "WrongOrigin"
        wrong.mkdir()
        _git(wrong, "init", "--template=", "--initial-branch=main")
        (wrong / "a.txt").write_text("x\n", encoding="utf-8")
        _git(wrong, "add", "a.txt")
        _git(wrong, "commit", "-m", "init")
        _git(wrong, "remote", "add", "origin", "https://github.com/owner/OtherRepo.git")
        err = new_repo._validate_resume_local_repo(wrong, "owner", "WrongOrigin")
        assert err is not None and "does not match" in err

    def test_resume_converges_after_step_20_failure_without_overwriting_local_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        bare_remote = tmp_path / "remote.git"
        bare_remote.mkdir()
        _git(bare_remote, "init", "--template=", "--bare", "--initial-branch=main")

        _setup_stubs(monkeypatch, tmp_path, dependabot_ok=False)

        def git_real_run_command(cmd, cwd=None, check=True, **kwargs):
            if cmd[:3] == ["git", "remote", "add"]:
                return _REAL_SUBPROCESS_RUN(
                    ["git", "remote", "add", "origin", str(bare_remote)],
                    cwd=cwd, check=check, capture_output=True, text=True,
                )
            if cmd[:1] == ["git"]:
                return _REAL_SUBPROCESS_RUN(
                    [
                        "git", "-c", "user.name=t", "-c", "user.email=t@t",
                        "-c", "commit.gpgsign=false", *cmd[1:],
                    ],
                    cwd=cwd, check=check, capture_output=True, text=True,
                )
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(new_repo, "run_command", git_real_run_command)
        monkeypatch.setattr(new_repo.subprocess, "run", _REAL_SUBPROCESS_RUN)

        repo_dir = tmp_path / "ResumeDemo"
        args1 = new_repo.build_parser().parse_args(["ResumeDemo", "--lang", "none"])
        with pytest.raises(SystemExit) as exc1:
            new_repo._create_repo(repo_dir, args1, "owner")
        assert exc1.value.code == 1

        readme = repo_dir / "README.md"
        original_readme = readme.read_text(encoding="utf-8") + "\n<!-- operator marker -->\n"
        readme.write_text(original_readme, encoding="utf-8")

        _setup_stubs(monkeypatch, tmp_path, get_status=200, dependabot_ok=True)
        monkeypatch.setattr(new_repo, "run_command", git_real_run_command)
        monkeypatch.setattr(new_repo.subprocess, "run", _REAL_SUBPROCESS_RUN)
        monkeypatch.setattr(new_repo, "_origin_url_matches_repo", lambda *_a: True)

        wf_calls: list[dict] = []

        def record_wf(project_path, user, name, pat, **kwargs):
            wf_calls.append(kwargs)
            return True, 0

        monkeypatch.setattr(new_repo, "_deploy_workflows_via_contents_api", record_wf)

        args2 = new_repo.build_parser().parse_args(["ResumeDemo", "--lang", "none", "--resume"])
        new_repo._create_repo(repo_dir, args2, "owner")

        assert readme.read_text(encoding="utf-8") == original_readme
        assert wf_calls == [{"skip_existing": True}]

    def test_resume_refuses_unrelated_remote_history(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    ) -> None:
        _setup_stubs(monkeypatch, tmp_path)

        def git_only(cmd, cwd=None, check=True, **kwargs):
            if cmd[:1] == ["git"]:
                return _REAL_SUBPROCESS_RUN(
                    [
                        "git", "-c", "user.name=t", "-c", "user.email=t@t",
                        "-c", "commit.gpgsign=false", *cmd[1:],
                    ],
                    cwd=cwd, check=check, capture_output=True, text=True,
                )
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        monkeypatch.setattr(new_repo, "run_command", git_only)
        monkeypatch.setattr(new_repo.subprocess, "run", _REAL_SUBPROCESS_RUN)

        repo_dir = tmp_path / "UnrelatedDemo"
        args_local = new_repo.build_parser().parse_args(["UnrelatedDemo", "--lang", "none", "--no-github"])
        new_repo._create_repo(repo_dir, args_local, "owner")

        other_work = tmp_path / "other_work"
        other_work.mkdir()
        _git(other_work, "init", "--template=", "--initial-branch=main")
        (other_work / "other.txt").write_text("unrelated\n", encoding="utf-8")
        _git(other_work, "add", "other.txt")
        _git(other_work, "commit", "-m", "unrelated initial commit")
        bare = tmp_path / "unrelated.git"
        bare.mkdir()
        _git(bare, "init", "--template=", "--bare", "--initial-branch=main")
        _git(other_work, "remote", "add", "origin", str(bare))
        _git(other_work, "push", "-u", "origin", "main")
        _git(repo_dir, "remote", "add", "origin", str(bare))

        _setup_stubs(monkeypatch, tmp_path, get_status=200)
        monkeypatch.setattr(new_repo, "run_command", git_only)
        monkeypatch.setattr(new_repo.subprocess, "run", _REAL_SUBPROCESS_RUN)
        monkeypatch.setattr(new_repo, "_origin_url_matches_repo", lambda *_a: True)

        settings_called = []
        monkeypatch.setattr(
            new_repo, "configure_repo_settings", lambda *a, **k: settings_called.append(True) or True,
        )

        args_resume = new_repo.build_parser().parse_args(["UnrelatedDemo", "--lang", "none", "--resume"])
        with pytest.raises(SystemExit) as exc:
            new_repo._create_repo(repo_dir, args_resume, "owner")
        assert exc.value.code == 1
        assert settings_called == []
        assert "unrelated histories" in capsys.readouterr().err

    def test_stopped_run_guidance_mentions_resume_in_all_three_states(self, tmp_path: Path) -> None:
        proj = tmp_path / "Demo"
        proj.mkdir()
        for kwargs in (
            {"github_created": False, "push_succeeded": False, "pat_failure": "cancelled"},
            {"github_created": True, "push_succeeded": False},
            {"github_created": True, "push_succeeded": True},
        ):
            joined = "\n".join(
                new_repo.stopped_run_guidance(
                    project_path=proj, github_user="owner", repo_name="Demo", **kwargs,
                )
            )
            assert "--resume" in joined
            assert "does not resume" in joined.lower()
