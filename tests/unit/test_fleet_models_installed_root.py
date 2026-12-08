"""The installed model switch at the Projects root is read first, and a broken one stops the run (#5099).

Every test builds a fake Projects root under tmp_path. No test reads or writes the real installed file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from assemblyzero import fleet_models
from assemblyzero.fleet_models import ModelSwitchError, load, model_for

MODULE = Path(fleet_models.__file__).resolve()
AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


def switch(model_id: str, status: str = "live") -> str:
    return (f'[roles]\njudge = "fast"\n\n[models.fast]\nprovider = "agy"\nid = "{model_id}"\n'
            f'status = "{status}"\n')


INSTALLED_TEXT = switch("installed-model")
CHECKOUT_TEXT = switch("checkout-model")


@pytest.fixture
def projects(tmp_path, monkeypatch):
    """A fake Projects root holding a checkout and its own switch, with the reader pointed at both."""
    root = tmp_path / "Projects"
    config = root / "AssemblyZero" / "config"
    config.mkdir(parents=True)
    (config / "fleet-models.toml").write_text(CHECKOUT_TEXT, encoding="utf-8")
    monkeypatch.setattr(fleet_models, "FILE", config / "fleet-models.toml")
    monkeypatch.setattr(fleet_models, "INSTALLED", root / "fleet-models.toml")
    return root


def test_the_installed_path_is_the_switch_beside_this_checkout():
    assert fleet_models.INSTALLED == MODULE.parent.parent.parent / "fleet-models.toml"
    assert fleet_models.INSTALLED.parent == fleet_models.FILE.parent.parent.parent


# R1: the installed switch is read ahead of the checkout's copy.
def test_r1_the_installed_switch_is_read_ahead_of_the_checkout_copy(projects):
    (projects / "fleet-models.toml").write_text(INSTALLED_TEXT, encoding="utf-8")

    assert fleet_models.default_file() == projects / "fleet-models.toml"
    assert model_for("judge").id == "installed-model"
    assert load()["models"]["fast"]["id"] == "installed-model"


# R2: with nothing installed, the checkout's copy is read.
def test_r2_with_nothing_installed_the_checkout_copy_is_read(projects):
    assert not (projects / "fleet-models.toml").exists()

    assert fleet_models.default_file() == fleet_models.FILE
    assert model_for("judge").id == "checkout-model"


# R3: an installed switch that is not valid TOML stops the run, with no fallback.
def test_r3_a_malformed_installed_switch_stops_the_run(projects):
    installed = projects / "fleet-models.toml"
    installed.write_text("[roles\n", encoding="utf-8")

    with pytest.raises(ModelSwitchError) as stopped:
        model_for("judge")

    assert "not valid TOML" in str(stopped.value)
    assert str(installed) in str(stopped.value)
    assert str(stopped.value).startswith("STOPPED:")


# R4: an installed switch that is there and cannot be read stops the run, with no fallback.
def _unreadable_file(installed: Path) -> None:
    installed.write_text(INSTALLED_TEXT, encoding="utf-8")
    installed.chmod(0)


def _directory(installed: Path) -> None:
    installed.mkdir()


def _dangling_link(installed: Path) -> None:
    installed.symlink_to(installed.with_name("nowhere.toml"))


@pytest.mark.parametrize("make", [
    pytest.param(_unreadable_file, id="no-read-permission",
                 marks=pytest.mark.skipif(AS_ROOT, reason="root reads a mode-000 file")),
    pytest.param(_directory, id="directory"),
    pytest.param(_dangling_link, id="dangling-link"),
])
def test_r4_an_unreadable_installed_switch_stops_the_run(projects, make):
    installed = projects / "fleet-models.toml"
    make(installed)
    try:
        with pytest.raises(ModelSwitchError) as stopped:
            model_for("judge")
    finally:
        if installed.is_file() and not installed.is_symlink():
            installed.chmod(0o644)

    assert "cannot be read" in str(stopped.value)
    assert str(installed) in str(stopped.value)


# R5: an explicit path is read as given, whatever stands at the Projects root.
def test_r5_an_explicit_path_overrides_a_valid_installed_switch(projects, tmp_path):
    (projects / "fleet-models.toml").write_text(INSTALLED_TEXT, encoding="utf-8")
    explicit = tmp_path / "explicit.toml"
    explicit.write_text(switch("explicit-model"), encoding="utf-8")

    assert model_for("judge", explicit).id == "explicit-model"


def test_r5_an_explicit_path_is_read_even_when_the_installed_switch_is_broken(projects, tmp_path):
    (projects / "fleet-models.toml").write_text("[roles\n", encoding="utf-8")
    explicit = tmp_path / "explicit.toml"
    explicit.write_text(switch("explicit-model"), encoding="utf-8")

    assert model_for("judge", explicit).id == "explicit-model"
    assert load(explicit)["models"]["fast"]["id"] == "explicit-model"


# R6: the command line reads the same default.
def test_r6_the_role_lookup_prints_the_installed_model(projects, capsys):
    (projects / "fleet-models.toml").write_text(INSTALLED_TEXT, encoding="utf-8")

    assert fleet_models.main(["judge"]) == 0
    assert capsys.readouterr().out == "agy installed-model\n"


def test_r6_check_follows_the_installed_switch_not_the_checkout_copy(projects, capsys):
    (projects / "fleet-models.toml").write_text(switch("installed-model", "retired"), encoding="utf-8")

    assert fleet_models.main(["--check"]) == 1
    assert "NO LIVE MODEL: role 'judge': model 'fast' (installed-model) is retired" in capsys.readouterr().out

    (projects / "fleet-models.toml").unlink()

    assert fleet_models.main(["--check"]) == 0
    assert "checkout-model" in capsys.readouterr().out


# R6 and R7: the module, copied alone into a fake Projects tree and run by its path in an isolated
# interpreter, finds the installed switch beside its checkout and needs nothing but the standard library.
@pytest.fixture
def copied(tmp_path):
    root = tmp_path / "Projects"
    package = root / "Checkout" / "assemblyzero"
    package.mkdir(parents=True)
    (root / "Checkout" / "config").mkdir()
    (root / "Checkout" / "config" / "fleet-models.toml").write_text(CHECKOUT_TEXT, encoding="utf-8")
    script = package / "fleet_models.py"
    shutil.copyfile(MODULE, script)
    return root, script


def run(script: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(script), *args], capture_output=True, text=True,
                          cwd=script.parent.parent.parent, check=False, timeout=60)


def test_r6_r7_the_module_run_by_path_reads_the_installed_switch_first(copied):
    root, script = copied
    (root / "fleet-models.toml").write_text(INSTALLED_TEXT, encoding="utf-8")

    role = run(script, "judge")
    check = run(script, "--check")

    assert role.returncode == 0, role.stderr
    assert role.stdout == "agy installed-model\n"
    assert check.returncode == 0, check.stderr
    assert "installed-model" in check.stdout
    assert "checkout-model" not in check.stdout
    assert "Error" not in role.stderr + check.stderr


def test_r6_r7_the_module_run_by_path_falls_back_and_checks_the_installed_switch(copied):
    root, script = copied

    role = run(script, "judge")

    assert role.returncode == 0, role.stderr
    assert role.stdout == "agy checkout-model\n"

    (root / "fleet-models.toml").write_text(switch("installed-model", "retired"), encoding="utf-8")
    check = run(script, "--check")

    assert check.returncode == 1
    assert "NO LIVE MODEL: role 'judge'" in check.stdout


def test_r6_r7_the_module_run_by_path_stops_on_a_broken_installed_switch(copied):
    root, script = copied
    (root / "fleet-models.toml").write_text("[roles\n", encoding="utf-8")

    check = run(script, "--check")

    assert check.returncode == 1
    assert check.stdout == ""
    assert "STOPPED:" in check.stderr
    assert "not valid TOML" in check.stderr
    assert "Traceback" not in check.stderr
