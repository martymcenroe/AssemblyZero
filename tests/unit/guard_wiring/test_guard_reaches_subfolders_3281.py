"""The live-model-call guard is installed for a unit test in a subfolder (#3281).

`tests/conftest.py` used to test `path.parent.name != "unit"`, so a file in
`tests/unit/<sub>/` ran with no guard while `tests/unit/conftest.py` stubbed
the Gemini preflight to "reachable". This file lives in such a subfolder.

The command it runs is a harmless script named `claude` in `tmp_path`. With
the guard in place the spawn is refused before the script starts; without it
the script runs, exits 0, and these tests fail.
"""

import subprocess
from pathlib import Path

import pytest

import tests.conftest as root_conftest
from tests.model_call_guard import LiveModelCallInUnitTest


def in_unit_tier(path) -> bool:
    return root_conftest.in_unit_tier(path)


@pytest.fixture
def harmless_claude(tmp_path: Path) -> Path:
    """An executable named `claude` that does nothing and exits 0."""
    script = tmp_path / "claude"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    return script


def test_subprocess_run_is_refused_in_a_subfolder(harmless_claude: Path) -> None:
    with pytest.raises(LiveModelCallInUnitTest):
        subprocess.run([str(harmless_claude)], check=False)


def test_popen_is_refused_in_a_subfolder(harmless_claude: Path) -> None:
    with pytest.raises(LiveModelCallInUnitTest):
        subprocess.Popen([str(harmless_claude)]).wait()


def test_this_file_counts_as_the_unit_tier() -> None:
    here = Path(__file__)
    assert here.parent.name != "unit", "this test must sit in a subfolder"
    assert in_unit_tier(here)


def test_a_file_directly_in_tests_unit_is_still_guarded() -> None:
    assert in_unit_tier(root_conftest.UNIT_TIER / "test_model_call_guard.py")


def test_other_tiers_are_left_alone() -> None:
    tests_dir = root_conftest.UNIT_TIER.parent
    assert not in_unit_tier(tests_dir / "integration" / "test_x.py")
    assert not in_unit_tier(tests_dir / "e2e" / "test_x.py")


def test_a_folder_named_unit_elsewhere_does_not_count(tmp_path: Path) -> None:
    elsewhere = tmp_path / "unit" / "test_x.py"
    elsewhere.parent.mkdir()
    elsewhere.write_text("", encoding="utf-8")
    assert not in_unit_tier(elsewhere)
    tests_dir = root_conftest.UNIT_TIER.parent
    assert not in_unit_tier(tests_dir / "integration" / "unit" / "test_x.py")
