"""
new_repo.py run from Ubuntu: where it builds, and whether it admits failure.

Diagnosed from the first Ubuntu run, 2026-10-07 at 6:42 PM Central:

- #4132: the Projects root came back in its Windows spelling, a relative path
  on Linux. The config's sanitizer resolved it against the current directory,
  so the repository was built inside the AssemblyZero checkout.
- #4136: the run then printed [SUCCESS] although the GitHub repo, the push,
  the settings, branch protection and the hook install had all failed.

Issues: #4132, #4136, #4186, #4763, #4775, #4777
"""

import json
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent.parent / "tools"))

import assemblyzero_config
import new_repo
from new_repo import (
    failed_steps,
    resolve_project_path,
)

from tests.unit.test_assemblyzero_generate import generate as az_generate
from tests.unit.test_no_spelled_projects_root import SPELLINGS as GUARD_SPELLINGS

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


@pytest.fixture(autouse=True)
def _projects_roots_are_temporary(temporary_projects_roots):
    """main() reads temporary Projects roots, never this machine's (#4765).
    TestProjectsRoots sets its own roots after this, and those win."""
    return temporary_projects_roots


def _real_config(monkeypatch, path: Path, content=None):
    """A real AssemblyZeroConfig that reads `path` (#4763).

    `content` is written there first: a dict as JSON, a str as it stands, and
    None writes no file at all.
    """
    if isinstance(content, dict):
        path.write_text(json.dumps(content), encoding="utf-8")
    elif content is not None:
        path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(assemblyzero_config, "CONFIG_PATH", path)
    return assemblyzero_config.AssemblyZeroConfig()


def _real_git_init(cmd, cwd=None, check=True, **_kwargs):
    """run_command that really runs `git init` and answers everything else as a
    success, as test_new_repo.run_with_real_git_init does (#4136)."""
    if cmd[:2] == ["git", "init"]:
        subprocess.run(["git", "init", "-q"], cwd=cwd, check=True)
    return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")


# ===========================================================================
# #4132 — where the repository is built
# ===========================================================================


class TestResolveProjectPath:

    @pytest.fixture(autouse=True)
    def _no_machine_config(self, tmp_path, monkeypatch):
        """Every test here reads a config at a temporary path, never this
        machine's own ~/.assemblyzero/config.json (#4770). A test that writes
        its own file installs it over this one."""
        monkeypatch.setattr(
            new_repo, "config", _real_config(monkeypatch, tmp_path / "absent.json"))

    def test_real_config_gives_an_absolute_path_beside_this_checkout(self):
        """T1. On any OS, the target is <checkout's parent>/<name>."""
        target = resolve_project_path("foo")
        assert target.is_absolute()
        assert target == REPO_ROOT.parent / "foo"

    def test_asks_for_the_spelling_of_this_os(self, tmp_path):
        with patch.object(new_repo.config, "projects_root",
                          return_value=str(tmp_path)) as root:
            assert resolve_project_path("foo") == tmp_path / "foo"
        root.assert_called_once_with(fmt="auto")

    def test_a_configured_new_repo_root_is_where_it_builds(self, tmp_path):
        """T1 (#4763). new_repo_root, in the spelling of this OS, is the parent."""
        with patch.object(new_repo.config, "load_error", None), \
                patch.object(new_repo.config, "new_repo_root",
                             return_value=str(tmp_path)) as root:
            assert resolve_project_path("foo") == tmp_path / "foo"
        root.assert_called_once_with(fmt="auto")

    def test_with_no_config_file_it_builds_in_the_projects_root(self, tmp_path, monkeypatch):
        """T1 (#4763). No config file: the Projects root, as before the key existed."""
        cfg = _real_config(monkeypatch, tmp_path / "absent.json")
        monkeypatch.setattr(new_repo, "config", cfg)
        assert cfg.load_error is None
        assert resolve_project_path("foo") == Path(cfg.projects_root(fmt="auto")) / "foo"

    def test_a_file_holding_only_new_repo_root_is_honoured(self, tmp_path, monkeypatch):
        """T1 (#4763). A file that sets new_repo_root alone loads, and is used."""
        root = tmp_path / "ext4"
        root.mkdir()
        cfg = _real_config(monkeypatch, tmp_path / "config.json", {
            "version": "1.0",
            "paths": {"new_repo_root": {"unix": str(root), "windows": str(root)}},
        })
        monkeypatch.setattr(new_repo, "config", cfg)
        assert cfg.load_error is None
        assert resolve_project_path("foo") == root / "foo"

    def test_a_config_file_that_is_not_json_stops_the_run_first(
            self, tmp_path, monkeypatch, capsys):
        """T1 (#4763). A file that exists and is rejected may have meant to move
        the root. main() exits 1 naming it, and runs no command."""
        bad = tmp_path / "config.json"
        cfg = _real_config(monkeypatch, bad, "{ not json")
        monkeypatch.setattr(new_repo, "config", cfg)
        with patch("new_repo.run_command") as run, \
                patch("sys.argv", ["new_repo.py", "BadConfig4763", "--no-github"]), \
                pytest.raises(SystemExit) as exc:
            new_repo.main()
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert str(bad) in err
        assert "not valid JSON" in err
        assert "Nothing was created" in err
        run.assert_not_called()
        assert not (Path(cfg.projects_root(fmt="auto")) / "BadConfig4763").exists()

    def test_refuses_a_relative_root(self, tmp_path, monkeypatch):
        """T2. A relative root is refused before anything is created."""
        monkeypatch.chdir(tmp_path)
        with patch.object(new_repo.config, "projects_root",
                          return_value="C-Users-someone-Projects"), \
                pytest.raises(ValueError, match="Nothing was created"):
            resolve_project_path("foo")
        assert list(tmp_path.iterdir()) == []

    def test_refuses_a_windows_root_resolved_against_the_cwd(self, tmp_path):
        """T2. What the sanitizer made of `C:\\...` on Linux: absolute, but
        joined to the current directory, so it does not exist."""
        joined = tmp_path / "C:\\Users\\someone\\Projects"
        with patch.object(new_repo.config, "projects_root", return_value=str(joined)), \
                pytest.raises(ValueError, match="not an existing directory"):
            resolve_project_path("foo")
        assert not joined.exists()


class TestAuditReadsThisOsSpelling:

    def test_audit_reads_the_decisions_file_in_the_spelling_of_this_os(self, tmp_path):
        with patch.object(new_repo.config, "assemblyzero_root",
                          return_value=str(tmp_path)) as root:
            new_repo.audit_structure(tmp_path, "proj")
        assert ("auto",) == tuple(c.kwargs["fmt"] for c in root.call_args_list)


# ===========================================================================
# #4136 — [SUCCESS] only when every step succeeded
# ===========================================================================


class TestIncompleteRunExitsAndAlerts:

    def test_a_failed_local_check_exits_1_without_success(self, tmp_path, capsys,
                                                          operator_alerts):
        """T2. run_command is mocked, so `git init` never runs and the data-dl
        check (real git) fails: a run with one failed step. Before #4136 this
        printed [SUCCESS] and exited 0."""
        with patch.object(new_repo, "config") as cfg, \
                patch("new_repo.run_command",
                      return_value=subprocess.CompletedProcess([], 0, "", "")), \
                patch("sys.argv", ["new_repo.py", "Broken", "--no-github"]):
            cfg.load_error = None
            cfg.new_repo_root.return_value = str(tmp_path)
            cfg.assemblyzero_root.return_value = str(tmp_path / "AssemblyZero")
            with pytest.raises(SystemExit) as exc:
                new_repo.main()

        assert exc.value.code == 1
        out, err = capsys.readouterr()
        assert "[SUCCESS]" not in out + err
        assert "[FAILED] Repository 'Broken' is incomplete" in err
        assert "local verification" in err
        assert len(operator_alerts) == 1
        assert operator_alerts[0]["repo"] == "Broken"
        assert "local verification" in operator_alerts[0]["consequence"]


def _all_ok(**overrides):
    flags = {
        "no_github": False,
        "local_checks": (7, 7),
        "github_created": True,
        "push_succeeded": True,
        "repo_settings_ok": True,
        "protection_ok": True,
        "hook_results": [],
        "gh_checks": (5, 5),
    }
    flags.update(overrides)
    return flags


class TestFailedSteps:

    def test_a_clean_run_has_none(self):
        assert failed_steps(**_all_ok()) == []

    def test_the_2026_10_07_run_names_every_failure(self):
        """The decrypt failed, so nothing on GitHub happened, and one local
        check (the hook) failed. That run printed [SUCCESS]."""
        failed = failed_steps(**_all_ok(
            local_checks=(6, 7),
            github_created=False,
            push_succeeded=False,
            repo_settings_ok=False,
            protection_ok=False,
            gh_checks=(0, 0),
        ))
        assert failed == [
            "local verification (6/7)",
            "GitHub repo",
            "push",
            "repo settings",
            "branch protection",
        ]

    def test_no_cerberus_step_is_judged(self):
        """The scaffolder deploys no Cerberus secret (#4728), so no step names one."""
        with pytest.raises(TypeError):
            failed_steps(**_all_ok(cerberus_status="PEM_GPG_FAILED"))

    def test_failed_hook_counts(self):
        hooks = [(Path("hooks/deploy_token.py"), "FAILED: exit 1"), (Path("hooks/x.py"), "OK")]
        assert failed_steps(**_all_ok(hook_results=hooks)) == ["hook deploy_token"]

    def test_github_side_verification_counts(self):
        assert failed_steps(**_all_ok(gh_checks=(4, 5))) == [
            "GitHub-side verification (4/5)",
        ]

    def test_no_github_judges_only_the_local_checks(self):
        flags = _all_ok(no_github=True, github_created=False, push_succeeded=False,
                        repo_settings_ok=False, protection_ok=False)
        assert failed_steps(**flags) == []
        flags["local_checks"] = (5, 7)
        assert failed_steps(**flags) == ["local verification (5/7)"]

    def test_a_missing_hook_list_is_a_failed_step(self):
        """Test 1 (#4186). No hook list on the side that ran: the run ran no
        post-create hook, so it is incomplete and names the list it lacked."""
        missing = Path("/home/someone/.claude/new-repo-post-create-hooks.txt")
        assert failed_steps(**_all_ok(hook_list_missing=missing)) == [
            f"post-create hook list (missing: {missing})",
        ]

    def test_a_missing_hook_list_is_named_in_run_order(self):
        """Test 1 (#4186). The hook stage runs after branch protection and
        before the GitHub-side verification, and the list names it there."""
        missing = Path("/home/someone/.claude/new-repo-post-create-hooks.txt")
        failed = failed_steps(**_all_ok(
            protection_ok=False, hook_list_missing=missing, gh_checks=(4, 5),
        ))
        assert failed == [
            "branch protection",
            f"post-create hook list (missing: {missing})",
            "GitHub-side verification (4/5)",
        ]

    def test_no_missing_hook_list_changes_nothing(self):
        """Test 1 (#4186). None, the default, leaves every result as it was."""
        assert failed_steps(**_all_ok(hook_list_missing=None)) == []
        hooks = [(Path("hooks/deploy_token.py"), "FAILED: exit 1")]
        assert failed_steps(**_all_ok(hook_list_missing=None, hook_results=hooks)) == [
            "hook deploy_token",
        ]


# ===========================================================================
# #4763 — a repository under a configured root names only paths real there
# ===========================================================================

def _fleet_root_spellings() -> tuple[str, ...]:
    """The default Projects root in every spelling a scaffold could carry,
    derived from assemblyzero_config's defaults rather than spelled (#3609):
    its Windows and Unix values, the Windows value as JSON escapes it, and
    the Git Bash form built from the Windows value. Then the spelled-root
    guard's own closed set, so the scaffold is held to the same rule."""
    root = assemblyzero_config.DEFAULTS["projects_root"]
    windows, unix = root["windows"], root["unix"]
    spellings = {windows, unix, json.dumps(windows)[1:-1]}
    if len(windows) > 2 and windows[1] == ":":
        spellings.add("/" + windows[0].lower() + windows[2:].replace("\\", "/"))
    return tuple(sorted(spellings)) + tuple(GUARD_SPELLINGS)


FLEET_ROOT_SPELLINGS = _fleet_root_spellings()


@pytest.mark.skipif(sys.platform == "win32", reason="an ext4 root exists only off Windows")
class TestScaffoldUnderAnExt4Root:

    @pytest.mark.parametrize("distro", ["Ubuntu", None], ids=["in-wsl", "no-distro"])
    def test_every_path_written_is_real_where_the_repository_is(
            self, tmp_path, monkeypatch, distro):
        """T2 (#4763). A real config whose new_repo_root and assemblyzero_root
        are temporary directories. Nothing the scaffold writes names the fleet's
        Projects root, and project.json names where the repository is."""
        root = tmp_path / "ext4"
        az = tmp_path / "AssemblyZero"
        root.mkdir()
        az.mkdir()
        cfg = _real_config(monkeypatch, tmp_path / "config.json", {
            "version": "1.0",
            "paths": {
                "new_repo_root": {"unix": str(root), "windows": str(root)},
                "assemblyzero_root": {"unix": str(az), "windows": str(az)},
            },
        })
        assert cfg.load_error is None
        monkeypatch.setattr(new_repo, "config", cfg)
        if distro:
            monkeypatch.setenv("WSL_DISTRO_NAME", distro)
        else:
            monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)

        with patch("new_repo.run_command", side_effect=_real_git_init), \
                patch("sys.argv", ["new_repo.py", "ExtRepo", "--no-github"]):
            try:
                new_repo.main()
            except SystemExit as e:  # a full local run exits through sys.exit
                assert not e.code, f"the scaffold exited {e.code}"

        project = root / "ExtRepo"
        posix = project.as_posix()
        written = [p for p in project.rglob("*")
                   if p.is_file() and ".git" not in p.relative_to(project).parts]
        assert written, "the scaffold wrote no files"
        for path in written:
            text = path.read_bytes().decode("utf-8", errors="replace").lower()
            for spelling in FLEET_ROOT_SPELLINGS:
                assert spelling.lower() not in text, (
                    f"{path.relative_to(project)} names {spelling}")

        variables = json.loads(
            (project / ".claude" / "project.json").read_text(encoding="utf-8"))["variables"]
        assert variables["PROJECT_ROOT"] == posix
        assert variables["TOOLS_DIR"] == f"{posix}/tools"
        if distro:
            assert variables["PROJECT_ROOT_WINDOWS"] == (
                "\\\\wsl.localhost\\Ubuntu" + posix.replace("/", "\\"))
        else:
            assert variables["PROJECT_ROOT_WINDOWS"] == posix
        claude_md = (project / "CLAUDE.md").read_text(encoding="utf-8")
        assert f"**Project Root (Unix):** `{posix}`" in claude_md


def test_a_repository_on_a_windows_drive_keeps_its_drive_spellings(tmp_path, monkeypatch):
    """#4763. The default case is unchanged: a repository on a Windows drive
    seen from Ubuntu gets its /mnt/c and C:\\ spellings, even inside WSL. The
    path is another user's, so no tracked file spells the Projects root (#3609)."""
    monkeypatch.setattr(new_repo, "config", _real_config(monkeypatch, tmp_path / "absent.json"))
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    variables = new_repo.project_json_content(
        Path("/mnt/c/Users/someone/Projects/Foo"), "Foo", "someone")["variables"]
    assert variables["PROJECT_ROOT"] == "/mnt/c/Users/someone/Projects/Foo"
    assert variables["TOOLS_DIR"] == "/mnt/c/Users/someone/Projects/Foo/tools"
    assert variables["PROJECT_ROOT_WINDOWS"] == "C:\\Users\\someone\\Projects\\Foo"


# ===========================================================================
# #4775 R2 — the inherit_from a new repository gets is read on both sides
# ===========================================================================


class TestInheritFromIsReadOnBothSides:
    """T2 (#4775, updated #4806). project_json_content() writes logical
    "AssemblyZero" (no absolute path), and the generator resolves it from the
    per-machine setting on both Ubuntu and Windows."""

    def test_assemblyzero_on_a_drive(self, tmp_path, monkeypatch):
        mount = tmp_path / "mnt"
        az = mount / "c" / "Users" / "someone" / "Projects" / "AssemblyZero"
        (az / ".claude" / "templates").mkdir(parents=True)
        cfg_file = tmp_path / "c.json"
        monkeypatch.setattr(new_repo, "config", _real_config(monkeypatch, cfg_file, {
            "version": "1.0",
            "paths": {"assemblyzero_root": {
                "windows": "C:\\Users\\someone\\Projects\\AssemblyZero",
                "unix": "/mnt/c/Users/someone/Projects/AssemblyZero",
            }},
        }))
        inherit_from = new_repo.project_json_content(
            Path("/home/someone/Projects/Foo"), "Foo", "someone")["inherit_from"]
        assert inherit_from == "AssemblyZero"

        on_ubuntu = az_generate.resolve_inherit_from(
            inherit_from, windows=False, mount_root=mount.as_posix())
        assert (on_ubuntu / ".claude" / "templates").is_dir()
        assert str(on_ubuntu) == az.as_posix()

    @pytest.mark.skipif(sys.platform == "win32", reason="an ext4 root exists only off Windows")
    def test_assemblyzero_on_ext4(self, tmp_path, monkeypatch):
        az = tmp_path / "AssemblyZero"
        (az / ".claude" / "templates").mkdir(parents=True)
        cfg_file = tmp_path / "c.json"
        monkeypatch.setattr(new_repo, "config", _real_config(monkeypatch, cfg_file, {
            "version": "1.0",
            "paths": {"assemblyzero_root": {"windows": str(az), "unix": str(az)}},
        }))
        inherit_from = new_repo.project_json_content(
            tmp_path / "Foo", "Foo", "someone")["inherit_from"]
        assert inherit_from == "AssemblyZero"

        on_ubuntu = az_generate.resolve_inherit_from(inherit_from, windows=False)
        assert (on_ubuntu / ".claude" / "templates").is_dir()
        assert on_ubuntu == az

    def test_this_checkout_by_default(self, tmp_path, monkeypatch):
        """With no config file, inherit_from resolves to this checkout on the side this test runs on."""
        from assemblyzero.core import projects_root as pr

        cfg_file = tmp_path / "absent.json"
        monkeypatch.setattr(new_repo, "config", _real_config(monkeypatch, cfg_file))
        monkeypatch.setattr(pr, "CONFIG_PATH", cfg_file)
        inherit_from = new_repo.project_json_content(
            tmp_path / "Foo", "Foo", "someone")["inherit_from"]
        assert inherit_from == "AssemblyZero"
        here = az_generate.resolve_inherit_from(
            inherit_from, windows=sys.platform == "win32")
        assert here.resolve() == REPO_ROOT
        assert (here / ".claude" / "templates").is_dir()


# ===========================================================================
# #4777 — CLAUDE.md's "Project Root (Windows)" line holds a Windows path
# ===========================================================================


def _windows_line(text: str) -> str:
    return next(line for line in text.splitlines() if "**Project Root (Windows):**" in line)


class TestClaudeMdWindowsLine:

    def test_an_ext4_path_is_the_wsl_share(self, monkeypatch):
        """T1 (#4777)."""
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
        text = new_repo.claude_md_content(Path("/home/mcwiz/Projects/Foo"), "Foo", "someone")
        assert _windows_line(text) == (
            "- **Project Root (Windows):** `\\\\wsl.localhost\\Ubuntu\\home\\mcwiz\\Projects\\Foo`")
        assert "- **Project Root (Unix):** `/home/mcwiz/Projects/Foo`" in text

    def test_a_drive_path_seen_from_ubuntu_is_its_drive_spelling(self, monkeypatch):
        """T1 (#4777)."""
        monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
        text = new_repo.claude_md_content(
            Path("/mnt/c/Users/someone/Projects/Foo"), "Foo", "someone")
        assert _windows_line(text) == (
            "- **Project Root (Windows):** `C:\\Users\\someone\\Projects\\Foo`")
        assert "- **Project Root (Unix):** `/mnt/c/Users/someone/Projects/Foo`" in text

    @pytest.mark.parametrize("path", [
        Path("C:\\Users\\someone\\Projects\\Foo"),
        PureWindowsPath("C:\\Users\\someone\\Projects\\Foo"),
    ], ids=["as-written", "windows-path"])
    def test_a_windows_path_is_unchanged(self, monkeypatch, path):
        """T2 (#4777). From Windows the line is the path as before."""
        monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
        text = new_repo.claude_md_content(path, "Foo", "someone")
        assert _windows_line(text) == f"- **Project Root (Windows):** `{path}`"

    def test_create_claude_md_writes_the_content(self, tmp_path, monkeypatch):
        monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
        new_repo.create_claude_md(tmp_path, "Foo", "someone", "python")
        assert (tmp_path / "CLAUDE.md").read_text(encoding="utf-8") == (
            new_repo.claude_md_content(tmp_path, "Foo", "someone", "python"))


# ===========================================================================
# #4765, #4778 — new_repo_root against the fleet's Projects roots
# ===========================================================================

from assemblyzero.core import projects_root as fleet_roots


class TestProjectsRoots:
    """Temporary roots only, set as test_projects_roots.py sets them: no test
    reads this machine's config or looks under a real root (#3609)."""

    @pytest.fixture(autouse=True)
    def env(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        self.derived = tmp_path / "derived"
        (self.derived / "AssemblyZero").mkdir(parents=True)
        self.config = tmp_path / "home" / ".assemblyzero" / "config.json"
        monkeypatch.setattr(fleet_roots, "CONFIG_PATH", self.config)
        monkeypatch.setattr(fleet_roots, "REPO_ROOT", self.derived / "AssemblyZero")
        monkeypatch.setattr(fleet_roots, "_windows", lambda: False)
        self.first, self.second, self.third = (tmp_path / n for n in ("first", "second", "third"))
        for root in (self.first, self.second, self.third):
            root.mkdir()

    def _point(self):
        setting = self.tmp / "fleet" / "roots.json"
        setting.parent.mkdir()
        setting.write_text(json.dumps({"roots": [str(self.first), str(self.second)]}), encoding="utf-8")
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps(
            {"paths": {"projects_roots_file": {"unix": str(setting)}}}), encoding="utf-8")
        return setting

    def _main(self, new_root, *argv):
        """main() with every creating step recorded, never run."""
        with patch.object(new_repo, "config") as cfg, \
                patch("new_repo._create_repo") as create, \
                patch("new_repo.run_command") as run, \
                patch("new_repo.get_github_username", return_value="owner") as gh, \
                patch("new_repo.audit_structure", return_value=0) as audit, \
                patch("sys.argv", ["new_repo.py", *argv]):
            cfg.load_error = None
            cfg.new_repo_root.return_value = str(new_root)
            try:
                new_repo.main()
                code = 0
            except SystemExit as e:
                code = e.code or 0
        return code, create, run, gh, audit

    def test_T1_4765_a_new_repo_root_outside_the_roots_is_refused(self, capsys):
        setting = self._point()
        code, create, run, gh, _ = self._main(self.third, "Fresh")
        err = capsys.readouterr().err
        print(err)
        assert code == 1
        for path in (self.first, self.second, self.third, setting):
            assert str(path) in err
        assert "Nothing was created" in err
        create.assert_not_called(), run.assert_not_called(), gh.assert_not_called()
        assert not (self.third / "Fresh").exists()

    def test_T1_4765_a_new_repo_root_that_is_a_root_proceeds(self):
        self._point()
        code, create, _, _, _ = self._main(self.second, "Fresh")
        assert code == 0
        assert create.call_args.args[0] == self.second / "Fresh"

    def test_T2_4765_a_name_under_another_root_is_refused(self, capsys):
        self._point()
        (self.first / "Taken").mkdir()
        code, create, run, gh, _ = self._main(self.second, "Taken")
        err = capsys.readouterr().err
        print(err)
        assert code == 1
        assert str(self.first / "Taken") in err
        create.assert_not_called(), run.assert_not_called(), gh.assert_not_called()
        assert not (self.second / "Taken").exists()

    def test_T2_4765_with_no_pointer_the_one_root_is_checked_too(self, capsys):
        (self.derived / "Taken").mkdir()
        code, create, _, gh, _ = self._main(self.third, "Taken")
        assert code == 1
        assert str(self.derived / "Taken") in capsys.readouterr().err
        create.assert_not_called(), gh.assert_not_called()

    def test_T3_4765_with_no_pointer_new_repo_root_is_not_checked(self):
        """R3: unchanged from #4763; resolve_project_path builds under new_repo_root."""
        code, create, _, _, _ = self._main(self.third, "Fresh")
        assert code == 0
        assert create.call_args.args[0] == self.third / "Fresh"
        with patch.object(new_repo, "config") as cfg:
            cfg.load_error = None
            cfg.new_repo_root.return_value = str(self.third)
            assert resolve_project_path("Fresh") == self.third / "Fresh"

    def test_a_broken_pointer_stops_before_anything(self, capsys):
        self.config.parent.mkdir(parents=True)
        self.config.write_text(json.dumps(
            {"paths": {"projects_roots_file": {"unix": str(self.tmp / "absent.json")}}}), encoding="utf-8")
        code, create, _, gh, _ = self._main(self.second, "Fresh")
        assert code == 1
        assert "the Projects roots could not be read" in capsys.readouterr().err
        create.assert_not_called(), gh.assert_not_called()

    def test_T1_4778_audit_finds_a_repository_under_the_first_root(self):
        self._point()
        (self.first / "Old").mkdir()
        code, create, _, _, audit = self._main(self.second, "Old", "--audit")
        assert code == 0
        assert audit.call_args.args[0] == self.first / "Old"
        create.assert_not_called()

    def test_T2_4778_audit_refuses_two_copies_and_names_every_root_for_none(self, capsys):
        self._point()
        (self.first / "Twice").mkdir()
        (self.second / "Twice").mkdir()
        code, _, _, _, audit = self._main(self.second, "Twice", "--audit")
        err = capsys.readouterr().err
        print(err)
        assert code == 1
        assert str(self.first / "Twice") in err and str(self.second / "Twice") in err
        code, _, _, _, audit2 = self._main(self.second, "Nowhere", "--audit")
        err = capsys.readouterr().err
        print(err)
        assert code == 1
        assert str(self.first) in err and str(self.second) in err
        audit.assert_not_called(), audit2.assert_not_called()

    def test_T3_4778_resolve_project_path_still_builds_under_new_repo_root(self):
        self._point()
        (self.first / "Old").mkdir()
        with patch.object(new_repo, "config") as cfg:
            cfg.load_error = None
            cfg.new_repo_root.return_value = str(self.second)
            assert resolve_project_path("Old") == self.second / "Old"
