"""Standard 0034 loud-failure regression tests for hooks/usage/worker tools batch.

Covers all 39 sweep sites across eight issues:
- #4022 tools/batch_cleanup_quality_hooks.py (5 sites)
- #4023 tools/batch_cleanup_security_hooks.py (7 sites)
- #4024 tools/batch_deploy_hooks.py (6 sites)
- #4025 tools/campaign_timing_dashboard.py (4 sites)
- #4026 tools/cerberus_worker_key.py (4 sites)
- #4028 tools/check_requirements_form.py (2 sites)
- #4030 tools/claude_spend_lock.py (6 sites)
- #4031 tools/claude_usage_compute.py (5 sites)
"""

from __future__ import annotations

import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import batch_cleanup_quality_hooks as quality_cleanup
import batch_cleanup_security_hooks as security_cleanup
import batch_deploy_hooks as deploy_hooks
import campaign_timing_dashboard as timing_dash
import cerberus_worker_key as worker_key
import check_requirements_form as req_form
import claude_spend_lock as spend_lock
import claude_usage_compute as usage_compute


def _mk_fake_repo(root: Path, name: str, hook_files: list[str], settings_text: str | None = None) -> Path:
    repo = root / name
    (repo / ".git").mkdir(parents=True)
    hooks = repo / ".claude" / "hooks"
    hooks.mkdir(parents=True)
    for fname in hook_files:
        (hooks / fname).write_text("#!/bin/bash\n", encoding="utf-8")
    if settings_text is not None:
        (repo / ".claude" / "settings.json").write_text(settings_text, encoding="utf-8")
    return repo


# ---------------------------------------------------------------------------
# #4022 tools/batch_cleanup_quality_hooks.py (5 sites)
# ---------------------------------------------------------------------------


class TestBatchCleanupQualityHooksLoudFailure:
    def test_quality_86_malformed_settings_raises_before_deleting_hooks(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        repo = _mk_fake_repo(tmp_path, "RepoA", ["post-edit-lint.sh"], "{bad json")
        monkeypatch.setattr(quality_cleanup, "PROJECTS_ROOT", tmp_path)
        with pytest.raises(ValueError, match="malformed settings.json"):
            quality_cleanup.cleanup_repo("owner", "RepoA", dry_run=False)
        assert (repo / ".claude" / "hooks" / "post-edit-lint.sh").exists()
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_quality_149_no_default_branch_logs_stderr_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        _mk_fake_repo(tmp_path, "RepoA", ["post-edit-lint.sh"])
        monkeypatch.setattr(quality_cleanup, "PROJECTS_ROOT", tmp_path)
        monkeypatch.setattr(
            quality_cleanup,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "not found")),
        )
        status = quality_cleanup.cleanup_repo("owner", "RepoA", dry_run=False)
        assert status.startswith("ERROR:")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_quality_152_pull_failure_raises(self, tmp_path, monkeypatch) -> None:
        _mk_fake_repo(tmp_path, "RepoA", ["post-edit-lint.sh"])
        monkeypatch.setattr(quality_cleanup, "PROJECTS_ROOT", tmp_path)

        def fake_run(cmd, cwd=None, check=True):
            if cmd[:2] == ["git", "pull"]:
                assert check is True
                raise RuntimeError("pull failed")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(quality_cleanup, "run", fake_run)
        with pytest.raises(RuntimeError, match="pull failed"):
            quality_cleanup.cleanup_repo("owner", "RepoA", dry_run=False)

    def test_quality_258_per_repo_exception_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            quality_cleanup, "cleanup_repo", mock.Mock(side_effect=RuntimeError("push rejected"))
        )
        rc = quality_cleanup.main(["--repo", "RepoA"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "partial" in err
        assert operator_alerts

    def test_quality_276_errors_summary_alerts_and_exits_1(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            quality_cleanup, "cleanup_repo", mock.Mock(return_value="ERROR: no main/master branch")
        )
        rc = quality_cleanup.main(["--repo", "RepoA"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4023 tools/batch_cleanup_security_hooks.py (7 sites)
# ---------------------------------------------------------------------------


class TestBatchCleanupSecurityHooksLoudFailure:
    def test_security_71_repo_list_limit_truncation_raises_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        names = "\n".join(f"repo-{i}" for i in range(security_cleanup.REPO_LIST_LIMIT))
        monkeypatch.setattr(
            security_cleanup,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 0, names, "")),
        )
        with pytest.raises(RuntimeError, match="truncated"):
            security_cleanup.list_repos("owner")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_security_94_unparseable_settings_raises_before_deleting_hooks(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        repo = _mk_fake_repo(tmp_path, "RepoA", ["secret-guard.sh"], "{corrupt")
        monkeypatch.setattr(security_cleanup, "PROJECTS_ROOT", tmp_path)
        with pytest.raises(ValueError, match="unparseable settings.json"):
            security_cleanup.cleanup_repo("owner", "RepoA", dry_run=False)
        assert (repo / ".claude" / "hooks" / "secret-guard.sh").exists()
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_security_150_uncloned_repo_counted_as_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(security_cleanup, "PROJECTS_ROOT", tmp_path)
        status = security_cleanup.cleanup_repo("owner", "NotCloned", dry_run=False)
        assert status.startswith("ERROR:")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_security_167_no_default_branch_stderr_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        _mk_fake_repo(tmp_path, "RepoA", ["secret-guard.sh"])
        monkeypatch.setattr(security_cleanup, "PROJECTS_ROOT", tmp_path)
        monkeypatch.setattr(
            security_cleanup,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "no branch")),
        )
        status = security_cleanup.cleanup_repo("owner", "RepoA", dry_run=False)
        assert status.startswith("ERROR:")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_security_171_pull_failure_raises(self, tmp_path, monkeypatch) -> None:
        _mk_fake_repo(tmp_path, "RepoA", ["secret-guard.sh"])
        monkeypatch.setattr(security_cleanup, "PROJECTS_ROOT", tmp_path)

        def fake_run(cmd, cwd=None, check=True):
            if cmd[:2] == ["git", "pull"]:
                assert check is True
                raise RuntimeError("pull conflict")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(security_cleanup, "run", fake_run)
        with pytest.raises(RuntimeError, match="pull conflict"):
            security_cleanup.cleanup_repo("owner", "RepoA", dry_run=False)

    def test_security_200_settings_cleanup_false_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        _mk_fake_repo(tmp_path, "RepoA", ["secret-guard.sh"], '{"hooks": {}}')
        monkeypatch.setattr(security_cleanup, "PROJECTS_ROOT", tmp_path)
        monkeypatch.setattr(
            security_cleanup,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 0, "https://gh/o/r/issues/1\n", "")),
        )
        with pytest.raises(RuntimeError, match="clean_settings_json returned False"):
            security_cleanup.cleanup_repo("owner", "RepoA", dry_run=False)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_security_289_step_failure_stops_batch_stderr_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        # Setup only (#3136): main verifies the global hooks first, so give it a
        # fake Claude home under tmp_path that passes; the real home is never read.
        claude_home = tmp_path / "claude-home"
        (claude_home / "hooks").mkdir(parents=True)
        hook_entries = [
            {"type": "command", "command": f"bash ~/.claude/hooks/{name}"}
            for name in security_cleanup.HOOK_FILES_TO_REMOVE
        ]
        (claude_home / "settings.json").write_text(
            json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": hook_entries}]}}),
            encoding="utf-8",
        )
        for name in security_cleanup.HOOK_FILES_TO_REMOVE:
            (claude_home / "hooks" / name).write_text("#!/bin/bash\n", encoding="utf-8")
        monkeypatch.setattr(security_cleanup, "CLAUDE_HOME", claude_home)
        monkeypatch.setattr(security_cleanup, "list_repos", mock.Mock(return_value=["RepoA", "RepoB"]))
        cleanup_mock = mock.Mock(side_effect=RuntimeError("step boom"))
        monkeypatch.setattr(security_cleanup, "cleanup_repo", cleanup_mock)
        rc = security_cleanup.main([])
        assert rc == 1
        assert cleanup_mock.call_count == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4024 tools/batch_deploy_hooks.py (6 sites)
# ---------------------------------------------------------------------------


class TestBatchDeployHooksLoudFailure:
    def test_deploy_101_malformed_settings_in_repo_has_hooks_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        repo = _mk_fake_repo(tmp_path, "RepoA", ["secret-guard.sh", "bash-gate.sh"], "{bad")
        with pytest.raises(ValueError, match="malformed settings.json"):
            deploy_hooks.repo_has_hooks(repo)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_deploy_135_no_default_branch_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            deploy_hooks,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "missing")),
        )
        with pytest.raises(RuntimeError, match="main"):
            deploy_hooks.get_default_branch(tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_deploy_208_pull_failure_raises(self, tmp_path, monkeypatch) -> None:
        repo = _mk_fake_repo(tmp_path, "RepoA", [])
        monkeypatch.setattr(deploy_hooks, "ensure_cloned", mock.Mock(return_value=repo))
        monkeypatch.setattr(deploy_hooks, "repo_has_hooks", mock.Mock(return_value=False))
        monkeypatch.setattr(deploy_hooks, "get_default_branch", mock.Mock(return_value="main"))

        def fake_run(cmd, cwd=None, check=True):
            if cmd[:2] == ["git", "pull"]:
                assert check is True
                raise RuntimeError("ff failed")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(deploy_hooks, "run", fake_run)
        with pytest.raises(RuntimeError, match="ff failed"):
            deploy_hooks.deploy_to_repo("owner", "RepoA", dry_run=False)

    def test_deploy_243_malformed_existing_settings_raises_instead_of_overwriting(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        repo = _mk_fake_repo(tmp_path, "RepoA", [], "{corrupt existing")
        src_hooks = tmp_path / "src_hooks"
        src_hooks.mkdir()
        for f in deploy_hooks.HOOK_FILES:
            (src_hooks / f).write_text("#!/bin/bash\n", encoding="utf-8")
        monkeypatch.setattr(deploy_hooks, "HOOKS_SOURCE", src_hooks)
        monkeypatch.setattr(deploy_hooks, "ensure_cloned", mock.Mock(return_value=repo))
        monkeypatch.setattr(deploy_hooks, "repo_has_hooks", mock.Mock(return_value=False))
        monkeypatch.setattr(deploy_hooks, "get_default_branch", mock.Mock(return_value="main"))
        monkeypatch.setattr(
            deploy_hooks,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 0, "https://gh/o/r/issues/5\n", "")),
        )
        with pytest.raises(ValueError, match="malformed"):
            deploy_hooks.deploy_to_repo("owner", "RepoA", dry_run=False)
        assert (repo / ".claude" / "settings.json").read_text(encoding="utf-8") == "{corrupt existing"
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_deploy_328_per_repo_exception_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            deploy_hooks, "deploy_to_repo", mock.Mock(side_effect=RuntimeError("clone failed"))
        )
        rc = deploy_hooks.main(["--repo", "RepoA"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_deploy_354_errors_summary_alerts_and_exits_1(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            deploy_hooks, "deploy_to_repo", mock.Mock(return_value="ERROR: custom failure")
        )
        rc = deploy_hooks.main(["--repo", "RepoA"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4025 tools/campaign_timing_dashboard.py (4 sites)
# ---------------------------------------------------------------------------


class TestCampaignTimingDashboardLoudFailure:
    def test_dashboard_162_gh_issue_view_failure_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(timing_dash, "_slug", mock.Mock(return_value="owner/repo"))
        monkeypatch.setattr(
            timing_dash.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "auth expired")),
        )
        with pytest.raises(RuntimeError, match="auth expired"):
            timing_dash._ledger_dates(tmp_path, 99)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_dashboard_166_ledger_invalid_json_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(timing_dash, "_slug", mock.Mock(return_value="owner/repo"))
        monkeypatch.setattr(
            timing_dash.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 0, "{not json", "")),
        )
        with pytest.raises(ValueError, match="invalid JSON"):
            timing_dash._ledger_dates(tmp_path, 99)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_dashboard_181_non_github_or_failed_remote_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            timing_dash.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 0, "https://gitlab.example/x/y.git\n", "")),
        )
        with pytest.raises(ValueError, match="not a GitHub remote"):
            timing_dash._slug(tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_dashboard_201_no_runs_stderr_error_alerts_and_exits_1(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        rc = timing_dash.main(["--repo", str(tmp_path)])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4026 tools/cerberus_worker_key.py (4 sites)
# ---------------------------------------------------------------------------


class TestCerberusWorkerKeyLoudFailure:
    def test_worker_key_58_wrangler_put_failure_alerts_and_exits_1(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            worker_key,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "token rejected")),
        )
        with pytest.raises(SystemExit) as excinfo:
            worker_key.put("npx", "CERBERUS_APP_ID", "12345")
        assert excinfo.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_worker_key_65_npx_missing_alerts_and_exits_1(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(worker_key.shutil, "which", mock.Mock(return_value=None))
        with pytest.raises(SystemExit) as excinfo:
            worker_key.main()
        assert excinfo.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_worker_key_78_wrangler_secret_list_failure_alerts_and_returns_1(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        @contextmanager
        def fake_pem(*_args, **_kwargs):
            yield "fake-pem"

        fake_key = mock.MagicMock()
        fake_key.private_bytes.return_value = b"pkcs8-bytes"
        monkeypatch.setattr(worker_key.shutil, "which", mock.Mock(return_value="/usr/bin/npx"))
        monkeypatch.setattr(worker_key, "cerberus_pem_session", fake_pem)
        monkeypatch.setattr(
            worker_key.serialization, "load_pem_private_key", mock.Mock(return_value=fake_key)
        )
        monkeypatch.setattr(worker_key, "put", mock.Mock())
        monkeypatch.setattr(
            worker_key,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "list failed")),
        )
        rc = worker_key.main()
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_worker_key_85_unhandled_decrypt_error_alerts_and_returns_1(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(worker_key.shutil, "which", mock.Mock(return_value="/usr/bin/npx"))
        monkeypatch.setattr(
            worker_key,
            "cerberus_pem_session",
            mock.Mock(side_effect=RuntimeError("gpg decrypt failed")),
        )
        rc = worker_key.main()
        assert rc == 1
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "RuntimeError" in err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4028 tools/check_requirements_form.py (2 sites)
# ---------------------------------------------------------------------------


class TestCheckRequirementsFormLoudFailure:
    def test_form_91_precheck_error_alerts_and_exits_2(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        rc = req_form.main(["--file", str(tmp_path / "missing.md")])
        assert rc == req_form.EXIT_ERROR
        assert "ERROR" in capsys.readouterr().err
        assert operator_alerts

    def test_form_102_unexpected_exception_alerts_and_exits_2(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            req_form, "fetch_issue", mock.Mock(side_effect=OSError("gh binary vanished"))
        )
        rc = req_form.main(["--repo", str(tmp_path), "--issue", "42"])
        assert rc == req_form.EXIT_ERROR
        err = capsys.readouterr().err
        assert "ERROR" in err
        assert "OSError" in err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4030 tools/claude_spend_lock.py (6 sites)
# ---------------------------------------------------------------------------


class TestClaudeSpendLockLoudFailure:
    def test_spend_lock_106_status_unreadable_settings_exits_nonzero_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        bad = tmp_path / "settings.json"
        bad.write_text("{corrupt", encoding="utf-8")
        rc = spend_lock.main(["--status", "--settings", str(bad), "--lock-file", str(tmp_path / "l")])
        assert rc == spend_lock.EXIT_BAD_JSON
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_spend_lock_214_stops_at_first_failing_home_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        home_a = tmp_path / "a"
        home_b = tmp_path / "b"
        home_a.mkdir()
        home_b.mkdir()
        (home_a / "settings.json").write_text("{corrupt", encoding="utf-8")
        (home_b / "settings.json").write_text(
            spend_lock.render({"permissions": {"deny": []}}), encoding="utf-8"
        )
        rc = spend_lock.main(
            ["--lock", "--apply", "--claude-home", str(home_a), "--claude-home", str(home_b)]
        )
        assert rc == spend_lock.EXIT_BAD_JSON
        # Second home must NOT be mutated after first home failed
        assert not (home_b / "claude-spend.lock").exists()
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_spend_lock_238_unusable_settings_stderr_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        bad = tmp_path / "settings.json"
        bad.write_text("{bad", encoding="utf-8")
        rc = spend_lock.run_one(True, True, bad, tmp_path / "lock", tmp_path / "bak")
        assert rc == spend_lock.EXIT_BAD_JSON
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_spend_lock_274_replace_failure_stderr_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        settings = tmp_path / "settings.json"
        settings.write_text(spend_lock.render({"permissions": {"deny": []}}), encoding="utf-8")
        monkeypatch.setattr(
            spend_lock, "write_settings", mock.Mock(side_effect=PermissionError("denied"))
        )
        rc = spend_lock.run_one(True, True, settings, tmp_path / "lock", tmp_path / "bak")
        assert rc == spend_lock.EXIT_VERIFY
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_spend_lock_278_readback_mismatch_stderr_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        settings = tmp_path / "settings.json"
        original = {"permissions": {"deny": []}}
        settings.write_text(spend_lock.render(original), encoding="utf-8")
        monkeypatch.setattr(spend_lock, "write_settings", mock.Mock())
        rc = spend_lock.run_one(True, True, settings, tmp_path / "lock", tmp_path / "bak")
        assert rc == spend_lock.EXIT_VERIFY
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_spend_lock_283_lock_file_write_failure_names_both_halves_alerts_and_exits_1(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        settings = tmp_path / "settings.json"
        settings.write_text(spend_lock.render({"permissions": {"deny": []}}), encoding="utf-8")
        # Make lock_file a directory so write_text raises IsADirectoryError after settings updated
        bad_lock = tmp_path / "lock_is_a_dir"
        bad_lock.mkdir()
        rc = spend_lock.run_one(True, True, settings, bad_lock, tmp_path / "bak")
        assert rc == 1
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "settings" in err and "lock-file" in err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4031 tools/claude_usage_compute.py (5 sites)
# ---------------------------------------------------------------------------


class TestClaudeUsageComputeLoudFailure:
    def test_usage_138_unparseable_timestamp_raises_and_alerts(
        self, capsys, operator_alerts
    ) -> None:
        with pytest.raises(ValueError, match="unparseable"):
            usage_compute.parse_timestamp("not-iso")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_usage_177_missing_projects_root_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        with pytest.raises(FileNotFoundError):
            usage_compute.iter_session_jsonls(tmp_path / "absent")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_usage_204_corrupt_jsonl_line_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        jsonl = tmp_path / "session.jsonl"
        jsonl.write_text("{broken json}\n", encoding="utf-8")
        with pytest.raises(ValueError, match="corrupt JSONL"):
            usage_compute.iter_records(jsonl)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_usage_211_session_file_oserror_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        with pytest.raises(OSError):
            usage_compute.iter_records(tmp_path / "disappeared.jsonl")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_usage_398_main_unhandled_exception_alerts_and_returns_1(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        projects = tmp_path / "projects"
        proj = projects / "p"
        proj.mkdir(parents=True)
        (proj / "s.jsonl").write_text(
            json.dumps(
                {
                    "type": "assistant",
                    "timestamp": "2026-04-19T14:53:54Z",
                    "sessionId": "s1",
                    "message": {
                        "model": "claude-opus-4-7",
                        "usage": {"input_tokens": "not-an-int"},
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        rc = usage_compute.main(["--projects-root", str(projects)])
        assert rc == 1
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "ValueError" in err
        assert operator_alerts
