"""The fleet's one model switch: a role names its model, and a dead model stops the run (#4450)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from assemblyzero import fleet_models
from assemblyzero.fleet_models import (
    Model,
    ModelSwitchError,
    model_for,
    models_for,
    problems,
)

TABLE = """
[roles]
judge = "fast"
second-eye = "old"
speech = ["fast", "other"]
banned = "argon"
nowhere = "missing"

[models.fast]
provider = "agy"
id = "gemini-3.8-flash-high"
status = "live"

[models.other]
provider = "gemini-api"
id = "gemini-3.8-flash-tts"
status = "live"

[models.old]
provider = "codex"
id = "gpt-6.1-sol"
status = "retired"

[models.argon]
provider = "agy"
id = "gemini-4-argon-high"
status = "live"

[policy]
forbidden = ["gemini-4-argon"]
"""


@pytest.fixture
def table(tmp_path):
    path = tmp_path / "fleet-models.toml"
    path.write_text(TABLE, encoding="utf-8")
    return path


def test_t1_changing_one_word_changes_the_model_a_role_gets(table):
    assert model_for("judge", table).id == "gemini-3.8-flash-high"
    table.write_text(TABLE.replace('judge = "fast"', 'judge = "other"'), encoding="utf-8")

    model = model_for("judge", table)

    assert (model.provider, model.id) == ("gemini-api", "gemini-3.8-flash-tts")


def test_t1_going_back_is_two_words(table):
    table.write_text(TABLE.replace('status = "retired"', 'status = "live"'), encoding="utf-8")

    model = model_for("second-eye", table)

    assert (model.provider, model.id) == ("codex", "gpt-6.1-sol")


def test_t2_a_retired_model_stops_the_run_through_except_exception(table):
    with pytest.raises(ModelSwitchError) as stopped:
        try:
            model_for("second-eye", table)
        except Exception:  # noqa: BLE001 - the tool's own handler, which must not swallow it
            pytest.fail("except Exception caught the stop")

    assert "second-eye" in str(stopped.value)
    assert "gpt-6.1-sol" in str(stopped.value)
    assert str(stopped.value).startswith("STOPPED:")


def test_t3_an_unknown_role_stops_the_run(table):
    with pytest.raises(ModelSwitchError, match="no role 'nobody'"):
        model_for("nobody", table)


def test_t3_a_missing_file_stops_the_run(tmp_path):
    with pytest.raises(ModelSwitchError, match="cannot be read"):
        model_for("judge", tmp_path / "absent.toml")


def test_t3_a_broken_file_stops_the_run(tmp_path):
    broken = tmp_path / "fleet-models.toml"
    broken.write_text("[roles\n", encoding="utf-8")

    with pytest.raises(ModelSwitchError, match="not valid TOML"):
        model_for("judge", broken)


def test_t3_a_forbidden_model_stops_the_run_even_when_marked_live(table):
    with pytest.raises(ModelSwitchError, match="forbidden by 'gemini-4-argon'"):
        model_for("banned", table)


def test_t3_a_role_naming_no_defined_model_stops_the_run(table):
    with pytest.raises(ModelSwitchError, match="not under"):
        model_for("nowhere", table)


def test_a_role_with_several_models_is_read_with_models_for(table):
    assert [m.name for m in models_for("speech", table)] == ["fast", "other"]

    with pytest.raises(ModelSwitchError, match="models_for"):
        model_for("speech", table)


def test_t4_the_check_names_every_role_with_no_live_model(table):
    found = problems(table)

    assert len(found) == 3
    assert any("second-eye" in line for line in found)
    assert any("banned" in line for line in found)
    assert any("nowhere" in line for line in found)


def test_t4_check_exits_1_and_prints_the_role(table, monkeypatch, capsys):
    monkeypatch.setattr(fleet_models, "FILE", table)
    monkeypatch.setattr(fleet_models, "INSTALLED", table.with_name("not-installed.toml"))

    assert fleet_models.main(["--check"]) == 1
    assert "NO LIVE MODEL: role 'second-eye'" in capsys.readouterr().out


def test_t4_check_exits_0_when_every_role_has_a_live_model(tmp_path, monkeypatch):
    clean = tmp_path / "fleet-models.toml"
    clean.write_text('[roles]\njudge = "fast"\n[models.fast]\nprovider = "agy"\nid = "x"\nstatus = "live"\n',
                     encoding="utf-8")
    monkeypatch.setattr(fleet_models, "FILE", clean)
    monkeypatch.setattr(fleet_models, "INSTALLED", tmp_path / "not-installed.toml")

    assert fleet_models.main(["--check"]) == 0


def test_t5_the_reviewer_constant_and_the_default_profile_read_the_switch():
    from assemblyzero.core import config, seats
    from assemblyzero.core.llm_provider import GeminiProvider

    assert config.REVIEWER_MODEL == model_for("reviewer").id
    assert config.FORBIDDEN_MODELS == list(fleet_models.forbidden())
    assert GeminiProvider.MODEL_MAP["3.1-pro"] == model_for("workflow").id
    spec = seats.load_profile(seats.builtin_path("gemini"))["defaults"]["spec"]
    assert GeminiProvider.MODEL_MAP[spec.split(":", 1)[1]] == model_for("workflow").id


def test_t6_the_real_file_defines_every_model_each_role_names():
    table = fleet_models.load(fleet_models.FILE)
    for role in table["roles"]:
        for name in fleet_models.names_of(table, role):
            assert name in table["models"], f"{role} names {name}"
    for name, entry in table["models"].items():
        assert entry["provider"] in fleet_models.PROVIDERS, name
        assert entry["status"] in fleet_models.STATUSES, name
        assert entry["id"], name


def test_t6_the_real_file_says_how_to_go_back_to_codex():
    text = fleet_models.FILE.read_text(encoding="utf-8")

    assert 'second-eye = "codex-sol"' in text
    assert 'status = "live"' in text
    assert "To go back to Codex" in text


# Interactive Claude Code sessions read their model from the switch, under the claude-session role
# (#5098). The tests below read the real file, so removing or misconfiguring either entry fails them.

SCRIPT = Path(fleet_models.__file__).resolve()
FABLE_ENTRY = 'id = "claude-fable-5-2"\nstatus = "live"'

# The CLI takes no path, so the subprocess points the module at this repository's file and at an
# installed path that holds nothing, then runs its own main(). No installed copy is read (#5101).
CLI_CODE = (
    "import sys; from pathlib import Path; from assemblyzero import fleet_models as f; "
    "f.FILE = Path(sys.argv[1]); f.INSTALLED = Path(sys.argv[1]).parent / 'no-installed-copy-here.toml'; "
    "sys.exit(f.main(sys.argv[2:]))"
)


def run_cli(*args):
    return subprocess.run(
        [sys.executable, "-c", CLI_CODE, str(fleet_models.FILE), *args],
        capture_output=True, text=True, check=False, cwd=SCRIPT.parent.parent,
    )


def test_5098_t1_the_real_file_has_a_live_claude_fable_entry_no_policy_refuses():
    table = fleet_models.load(fleet_models.FILE)
    entry = table["models"]["claude-fable"]

    assert entry["provider"] == "claude"
    assert entry["id"] == "claude-fable-5-2"
    assert entry["status"] == "live"
    assert not [family for family in fleet_models.forbidden(fleet_models.FILE) if family.lower() in entry["id"].lower()]
    assert fleet_models.fault(table, "claude-session", "claude-fable") is None


def test_5098_t2_the_claude_session_role_is_played_by_claude_fable():
    assert model_for("claude-session", fleet_models.FILE) == Model(
        role="claude-session", name="claude-fable", provider="claude", id="claude-fable-5-2"
    )


def test_5098_t3_the_check_passes_and_the_cli_prints_the_session_model():
    assert problems(fleet_models.FILE) == []

    check = run_cli("--check")
    role = run_cli("claude-session")

    assert check.returncode == 0, check.stdout + check.stderr
    assert "NO LIVE MODEL" not in check.stdout
    assert role.returncode == 0, role.stdout + role.stderr
    assert role.stdout == "claude claude-fable-5-2\n"


def test_5098_t3_retiring_claude_fable_stops_the_session_role_with_no_fallback(tmp_path):
    text = fleet_models.FILE.read_text(encoding="utf-8")
    assert text.count(FABLE_ENTRY) == 1
    copy = tmp_path / "fleet-models.toml"
    copy.write_text(text.replace(FABLE_ENTRY, 'id = "claude-fable-5-2"\nstatus = "retired"'), encoding="utf-8")

    with pytest.raises(ModelSwitchError) as stopped:
        model_for("claude-session", copy)

    assert "claude-session" in str(stopped.value)
    assert "claude-fable-5-2" in str(stopped.value)
    assert "retired" in str(stopped.value)


def test_5098_t4_the_subagent_and_headless_claude_roles_are_unchanged():
    roles = fleet_models.load(fleet_models.FILE)["roles"]

    assert roles["harness-test"] == "claude-haiku"
    assert roles["writer-deep"] == "claude-opus"
    assert roles["writer-fast"] == "claude-sonnet"
    assert roles["writer-light"] == "claude-haiku"


# Worker sessions on Claude reached through agy read their model from the switch, under the worker-3p
# and worker-3p-fast roles (#5149). The tests below read this repository's file by its path, so removing
# or misconfiguring an entry fails them whatever an installed copy holds.

WORKERS = [
    ("worker-3p", "agy-claude-opus-high", "claude-opus-5-5-high"),
    ("worker-3p-fast", "agy-claude-sonnet-high", "claude-sonnet-5-5-high"),
]
# The roles that remain on their pre-#5149 models (`judge` moved under #5162; `vision` moved under #5166).
ROLES_BEFORE_5149 = {
    "reviewer": "gemini-neon-high",
    "workflow": "gemini-neon-high",
    "listener": "gemini-hydrogen-low",
    "claude-session": "claude-fable",
}
AGY_CLAUDE_ROLES = {"worker-3p", "worker-3p-fast", "judge", "prose-judge", "translate", "boundary-judge"}
AGY_CATALOG = Path(__file__).parent.parent / "fixtures" / "agy_models.txt"

# config's Gemini id set is built when config is imported, from whichever switch is read then. The
# subprocess points the module at this repository's file, builds the set again and prints it.
GEMINI_IDS_CODE = (
    "import importlib, sys; from pathlib import Path; from assemblyzero import fleet_models as f; "
    "f.FILE = Path(sys.argv[1]); f.INSTALLED = Path(sys.argv[1]).parent / 'no-installed-copy-here.toml'; "
    "from assemblyzero.core import config; config = importlib.reload(config); "
    "print('\\n'.join(sorted(config.AGY_GEMINI_MODELS)))"
)


@pytest.mark.parametrize(("role", "name", "model_id"), WORKERS)
def test_5149_t1_the_real_file_has_each_agy_claude_entry_live_allowed_and_in_agys_catalog(role, name, model_id):
    table = fleet_models.load(fleet_models.FILE)
    catalog = {
        line.partition("\t")[0].strip()
        for line in AGY_CATALOG.read_text(encoding="utf-8").splitlines() if "\t" in line
    }

    assert table["models"][name] == {"provider": "agy", "id": model_id, "status": "live"}
    assert not [family for family in fleet_models.forbidden(fleet_models.FILE) if family.lower() in model_id.lower()]
    assert fleet_models.fault(table, role, name) is None
    assert model_id in catalog


@pytest.mark.parametrize(("role", "name", "model_id"), WORKERS)
def test_5149_t2_each_worker_role_is_played_by_its_agy_claude_model(role, name, model_id):
    assert model_for(role, fleet_models.FILE) == Model(role=role, name=name, provider="agy", id=model_id)

    printed = run_cli(role)

    assert printed.returncode == 0, printed.stdout + printed.stderr
    assert printed.stdout == f"agy {model_id}\n"


def test_5149_t2_the_check_passes_with_the_worker_roles():
    assert problems(fleet_models.FILE) == []

    check = run_cli("--check")

    assert check.returncode == 0, check.stdout + check.stderr
    assert "NO LIVE MODEL" not in check.stdout


@pytest.mark.parametrize(("role", "name", "model_id"), WORKERS)
def test_5149_t2_retiring_a_worker_model_stops_its_role_with_no_fallback(role, name, model_id, tmp_path):
    text = fleet_models.FILE.read_text(encoding="utf-8")
    live = f'id = "{model_id}"\nstatus = "live"'
    assert text.count(live) == 1
    copy = tmp_path / "fleet-models.toml"
    copy.write_text(text.replace(live, f'id = "{model_id}"\nstatus = "retired"'), encoding="utf-8")

    with pytest.raises(ModelSwitchError) as stopped:
        model_for(role, copy)

    assert f"role {role!r}" in str(stopped.value)
    assert model_id in str(stopped.value)
    assert "retired" in str(stopped.value)
    assert [problem for problem in problems(copy) if f"role {role!r}" in problem]


def test_5149_t3_no_named_role_changes_and_only_expected_roles_name_the_agy_claude_models():
    table = fleet_models.load(fleet_models.FILE)
    roles = table["roles"]

    assert {role: roles[role] for role in ROLES_BEFORE_5149} == ROLES_BEFORE_5149
    assert roles["judge"] == "agy-claude-opus-high"
    new_models = {name for _, name, _ in WORKERS}
    assert {role for role in roles if new_models & set(fleet_models.names_of(table, role))} == AGY_CLAUDE_ROLES


def test_5149_t4_the_gemini_id_set_holds_no_claude_id_so_a_claude_reply_is_still_refused(monkeypatch):
    from assemblyzero.core import config
    from assemblyzero.workflows.testing.adversarial_gemini import (
        AdversarialGeminiClient,
        GeminiModelDowngradeError,
    )

    built = subprocess.run(
        [sys.executable, "-c", GEMINI_IDS_CODE, str(fleet_models.FILE)],
        capture_output=True, text=True, check=False, cwd=SCRIPT.parent.parent,
    )
    assert built.returncode == 0, built.stdout + built.stderr
    gemini_ids = set(built.stdout.split())
    agy_ids = set(fleet_models.of_provider("agy", fleet_models.FILE))
    claude_ids = {model_id for _, _, model_id in WORKERS}
    workflow_id = model_for("workflow", fleet_models.FILE).id

    assert claude_ids <= agy_ids
    assert gemini_ids == agy_ids - claude_ids
    assert workflow_id in gemini_ids

    monkeypatch.setattr(config, "AGY_GEMINI_MODELS", frozenset(gemini_ids))
    client = AdversarialGeminiClient.__new__(AdversarialGeminiClient)
    for model_id in sorted(claude_ids):
        with pytest.raises(GeminiModelDowngradeError):
            client.verify_model_is_pro({"model": model_id})
    assert client.verify_model_is_pro({"model": workflow_id}) is True


def test_5149_t4_the_check_report_keeps_every_column_apart():
    table = fleet_models.load(fleet_models.FILE)
    lines = fleet_models.report(fleet_models.FILE)

    assert len(lines) == sum(len(fleet_models.names_of(table, role)) for role in table["roles"])
    for line in lines:
        role, name, provider, model_id, status = line.split()
        assert name in fleet_models.names_of(table, role)
        entry = table["models"][name]
        assert (provider, model_id, status) == (entry["provider"], entry["id"], entry["status"])


# #5101: the #5098 tests read this repository's file, never an installed copy. INSTALLED is pointed at a
# valid file that holds none of the #5098 entries, then each test's assertions are run.

NO_5098_ENTRIES = (
    '[roles]\njudge = "fast"\nharness-test = "fast"\nwriter-deep = "fast"\n\n'
    '[models.fast]\nprovider = "agy"\nid = "x"\nstatus = "live"\n'
)


def test_5101_the_5098_tests_pass_with_an_installed_copy_lacking_their_entries(tmp_path, monkeypatch):
    installed = tmp_path / "fleet-models.toml"
    installed.write_text(NO_5098_ENTRIES, encoding="utf-8")
    monkeypatch.setattr(fleet_models, "INSTALLED", installed)
    assert fleet_models.default_file() == installed
    with pytest.raises(ModelSwitchError):
        model_for("claude-session")

    test_5098_t1_the_real_file_has_a_live_claude_fable_entry_no_policy_refuses()
    test_5098_t2_the_claude_session_role_is_played_by_claude_fable()
    test_5098_t3_the_check_passes_and_the_cli_prints_the_session_model()
    test_5098_t4_the_subagent_and_headless_claude_roles_are_unchanged()


# #5142: #5101 required the #5098 tests to fail when the repository file loses its claude-session role.
# FILE is pointed at a copy of the repository file with that one line removed, and the tests are run.

SESSION_ROLE = 'claude-session = "claude-fable"\n'


def test_5142_the_5098_tests_fail_when_the_repository_file_loses_the_claude_session_role(tmp_path, monkeypatch):
    text = fleet_models.FILE.read_text(encoding="utf-8")
    assert text.count(SESSION_ROLE) == 1
    copy = tmp_path / "fleet-models.toml"
    copy.write_text(text.replace(SESSION_ROLE, ""), encoding="utf-8")
    assert copy.read_text(encoding="utf-8").splitlines() == [
        line for line in text.splitlines() if line != SESSION_ROLE.strip()
    ]
    monkeypatch.setattr(fleet_models, "FILE", copy)

    with pytest.raises(ModelSwitchError) as t2:
        test_5098_t2_the_claude_session_role_is_played_by_claude_fable()
    assert "claude-session" in str(t2.value)

    with pytest.raises(AssertionError) as t3:
        test_5098_t3_the_check_passes_and_the_cli_prints_the_session_model()
    assert "claude-session" in str(t3.value)


# #5166: automated bulk judging, translation, boundary-checking, and vision roles stay off interactive
# gemini-neon-high so overnight sweeps never compete with interactive sessions.

BULK_ROLES_5166 = {
    "prose-judge": ("agy-claude-sonnet-high", "agy", "claude-sonnet-5-5-high"),
    "translate": ("agy-claude-sonnet-high", "agy", "claude-sonnet-5-5-high"),
    "boundary-judge": ("agy-claude-sonnet-high", "agy", "claude-sonnet-5-5-high"),
    "vision": ("gemini-hydrogen-low", "agy", "gemini-4-hydrogen-low"),
}


@pytest.mark.parametrize(("role", "expected"), sorted(BULK_ROLES_5166.items()))
def test_5166_bulk_roles_resolve_live_and_off_interactive_gemini_neon_high(role, expected):
    name, provider, model_id = expected
    resolved = model_for(role, fleet_models.FILE)

    assert resolved == Model(role=role, name=name, provider=provider, id=model_id)
    assert resolved.name != "gemini-neon-high"
    assert problems(fleet_models.FILE) == []
