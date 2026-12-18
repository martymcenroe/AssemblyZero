"""The cascade patterns config is tracked outside data/unleashed (#5137).

``data/unleashed`` is where the session wrapper writes each session's raw
capture, and the fleet's tools never delete, move or rename it. While the
cascade patterns file was tracked there, every checkout and every worktree held
that folder, so the branch cleanup could not remove a landed worktree. The file
is now tracked at ``config/cascade_block_patterns.json``, the loader reads it
there by default, and nothing reads the old path.

- T1 (R1): the default patterns load from ``config/`` in a temporary checkout,
  and this checkout's own default config is there and loads.
- T2 (R2): a file only at the old path is not read and is left as it was; with
  the new file present, a file at the old path changes nothing.
- T3 (R3): git tracks no file under ``data/unleashed``, and tracks the config
  at its new path.

Real files throughout: each temporary checkout holds a copy of
``cascade_patterns.py``, imported from there, so its default path resolves
inside the temporary checkout and the suite's redirect of the imported
module's default (#4249) does not reach it.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path
from types import ModuleType

from assemblyzero.hooks import cascade_patterns

#: This checkout: tests/unit/<this file> is two folders below it.
CHECKOUT = Path(__file__).resolve().parents[2]

NEW_PATH = Path("config") / "cascade_block_patterns.json"
OLD_PATH = Path("data") / "unleashed" / "cascade_block_patterns.json"

PATTERN = {
    "category": "continuation_offer",
    "regex": r"(?i)\bcustom trigger 5137\b",
    "description": "a user pattern for #5137",
    "risk_weight": 0.8,
}


def _module_from(source: Path, checkout: Path | None = None) -> ModuleType:
    """Import ``source`` as a fresh module, after copying it into ``checkout``.

    With no ``checkout`` the file is imported where it is, so its default
    config path resolves in this checkout.
    """
    if checkout is not None:
        target = checkout / "assemblyzero" / "hooks" / "cascade_patterns.py"
        target.parent.mkdir(parents=True)
        shutil.copyfile(source, target)
        source = target
    spec = importlib.util.spec_from_file_location("_cascade_patterns_5137", source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_config(path: Path, pattern_id: str) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps({"enabled": True, "patterns": [dict(PATTERN, id=pattern_id)]}).encode()
    path.write_bytes(data)
    return data


def _ids(patterns: list[dict]) -> list[str]:
    return [p["id"] for p in patterns]


def _git_ls_files(*args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(CHECKOUT), "ls-files", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


class TestDefaultConfigPathIsConfig5137:
    """R1: the default config is config/cascade_block_patterns.json."""

    def test_t1_default_patterns_load_from_config_in_a_temporary_checkout(
        self, tmp_path: Path
    ) -> None:
        checkout = tmp_path / "checkout"
        module = _module_from(Path(cascade_patterns.__file__), checkout)
        _write_config(checkout / NEW_PATH, "U-5137-NEW")

        loaded = module.load_user_patterns()

        assert module._DEFAULT_CONFIG_PATH == checkout.resolve() / NEW_PATH
        assert _ids(loaded) == ["U-5137-NEW"]
        # Loading made no data/unleashed of its own (AC1).
        assert not (checkout / "data").exists()

    def test_t1_this_checkouts_default_config_is_under_config_and_loads(self) -> None:
        module = _module_from(Path(cascade_patterns.__file__))

        assert module._DEFAULT_CONFIG_PATH == CHECKOUT / NEW_PATH
        assert module._DEFAULT_CONFIG_PATH.is_file()
        # The tracked config is valid: a broken one raises (ADR 0236).
        assert isinstance(module.load_user_patterns(), list)


class TestOldPathIsNotRead5137:
    """R2: a copy at the old path is not read, and is never touched."""

    def test_t2_a_file_only_at_the_old_path_is_not_read_and_is_left_alone(
        self, tmp_path: Path
    ) -> None:
        checkout = tmp_path / "checkout"
        module = _module_from(Path(cascade_patterns.__file__), checkout)
        old = checkout / OLD_PATH
        written = _write_config(old, "U-5137-OLD")
        before = old.stat()
        listing = sorted(p.name for p in old.parent.iterdir())

        loaded = module.load_user_patterns()

        assert loaded == []
        assert old.read_bytes() == written
        after = old.stat()
        assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        )
        assert sorted(p.name for p in old.parent.iterdir()) == listing
        assert not (checkout / NEW_PATH).exists()

    def test_t2_with_the_new_file_present_the_old_file_changes_nothing(
        self, tmp_path: Path
    ) -> None:
        checkout = tmp_path / "checkout"
        module = _module_from(Path(cascade_patterns.__file__), checkout)
        _write_config(checkout / NEW_PATH, "U-5137-NEW")
        without_old = module.load_user_patterns()

        old = checkout / OLD_PATH
        written = _write_config(old, "U-5137-OLD")
        module.clear_user_pattern_cache()
        with_old = module.load_user_patterns()

        assert _ids(without_old) == ["U-5137-NEW"]
        assert with_old == without_old
        assert old.read_bytes() == written


class TestNoTrackedFileUnderDataUnleashed5137:
    """R3: git tracks nothing under data/unleashed, and the config at config/."""

    def test_t3_git_ls_files_data_unleashed_prints_nothing(self) -> None:
        assert _git_ls_files("data/unleashed") == ""

    def test_t3_git_tracks_the_config_at_its_new_path(self) -> None:
        tracked = _git_ls_files("--error-unmatch", NEW_PATH.as_posix())
        assert tracked.strip() == NEW_PATH.as_posix()
