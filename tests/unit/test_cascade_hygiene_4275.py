"""Regression tests for cascade detector hygiene (#4275, #4276, #4277).

- #4275: CP-024 matches its examples in linear time without quadratic backtracking.
- #4276: load_user_patterns caches unchanged configs by (path, mtime_ns, size),
  reloads on modification, and never caches errors (ADR 0236).
- #4277: _DEFAULT_CONFIG_PATH is absolute and resolved from the checkout root,
  not the current working directory.
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

import pytest

from assemblyzero.hooks import cascade_patterns
from assemblyzero.hooks.cascade_detector import MAX_INPUT_LENGTH, detect_cascade_risk
from assemblyzero.hooks.cascade_patterns import (
    CascadePatternError,
    clear_user_pattern_cache,
    load_default_patterns,
    load_user_patterns,
)
from tests.unit.test_cascade_detector import _assert_no_blowup

SAMPLE_PATTERN = {
    "id": "U-4276",
    "category": "continuation_offer",
    "regex": r"(?i)\bcustom trigger one\b",
    "description": "first custom pattern",
    "risk_weight": 0.8,
}


def _fresh_default_config_path() -> Path:
    """Read _DEFAULT_CONFIG_PATH from a fresh load of cascade_patterns before test redirect."""
    spec = importlib.util.spec_from_file_location(
        "_cascade_patterns_4277_check", cascade_patterns.__file__
    )
    assert spec is not None and spec.loader is not None
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    return fresh._DEFAULT_CONFIG_PATH


class TestCp024LinearMatching4275:
    """#4275: CP-024 is linear on repeated 'Done. ' and keeps its matches."""

    def test_t1_repeated_done_is_linear_under_blowup_bound(self) -> None:
        adversarial = ("Done. " * 2000)[:MAX_INPUT_LENGTH]
        _assert_no_blowup(detect_cascade_risk, adversarial, rounds=15)

    def test_t2_examples_still_match_and_bare_done_does_not(self) -> None:
        cp024 = next(p for p in load_default_patterns() if p["id"] == "CP-024")
        for example in cp024["examples"]:
            result = detect_cascade_risk(example)
            assert "CP-024" in result["matched_patterns"], example
            assert result["detected"] is True

        bare = detect_cascade_risk("Done. Finished. Complete. All set.")
        assert "CP-024" not in bare["matched_patterns"]


class TestUserPatternCaching4276:
    """#4276: user config is read once per process until mtime/size changes, never caching errors."""

    def test_t1_unchanged_config_is_read_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clear_user_pattern_cache()
        cfg = tmp_path / "cascade_block_patterns.json"
        cfg.write_text(json.dumps({"enabled": True, "patterns": [SAMPLE_PATTERN]}), encoding="utf-8")
        monkeypatch.setattr(cascade_patterns, "_DEFAULT_CONFIG_PATH", cfg)

        reads = 0
        real_read_text = Path.read_text

        def counting_read(self: Path, *args, **kwargs) -> str:
            nonlocal reads
            if self.resolve() == cfg.resolve():
                reads += 1
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", counting_read)

        first = detect_cascade_risk("custom trigger one")
        second = detect_cascade_risk("custom trigger one")

        assert first["detected"] is True and "U-4276" in first["matched_patterns"]
        assert second["detected"] is True and "U-4276" in second["matched_patterns"]
        assert reads == 1, f"expected 1 disk read for unchanged config, got {reads}"

    def test_t2_modified_config_reloads_on_next_call(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clear_user_pattern_cache()
        cfg = tmp_path / "cascade_block_patterns.json"
        cfg.write_text(json.dumps({"enabled": True, "patterns": [SAMPLE_PATTERN]}), encoding="utf-8")
        monkeypatch.setattr(cascade_patterns, "_DEFAULT_CONFIG_PATH", cfg)

        assert "U-4276" in detect_cascade_risk("custom trigger one")["matched_patterns"]

        updated_pattern = {
            **SAMPLE_PATTERN,
            "id": "U-4276-B",
            "regex": r"(?i)\bcustom trigger two\b",
        }
        cfg.write_text(json.dumps({"enabled": True, "patterns": [updated_pattern]}), encoding="utf-8")
        stat = cfg.stat()
        os.utime(cfg, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

        res = detect_cascade_risk("custom trigger two")
        assert res["detected"] is True
        assert "U-4276-B" in res["matched_patterns"]
        assert "U-4276" not in detect_cascade_risk("custom trigger one")["matched_patterns"]

    def test_r2_corrupt_config_is_never_cached(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clear_user_pattern_cache()
        cfg = tmp_path / "cascade_block_patterns.json"
        cfg.write_text("{corrupt json", encoding="utf-8")
        monkeypatch.setattr(cascade_patterns, "_DEFAULT_CONFIG_PATH", cfg)

        with pytest.raises(CascadePatternError):
            load_user_patterns()
        with pytest.raises(CascadePatternError):
            load_user_patterns()


class TestAbsoluteDefaultConfigPath4277:
    """#4277: _DEFAULT_CONFIG_PATH is absolute and independent of cwd."""

    def test_t2_default_config_path_is_absolute(self) -> None:
        path = _fresh_default_config_path()
        assert path.is_absolute(), f"expected absolute default config path, got {path}"
        expected_root = Path(cascade_patterns.__file__).resolve().parents[2]
        assert path.is_relative_to(expected_root)

    def test_t1_load_from_empty_cwd_reads_checkout_relative_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clear_user_pattern_cache()
        fake_checkout = tmp_path / "checkout"
        rel = _fresh_default_config_path().relative_to(
            Path(cascade_patterns.__file__).resolve().parents[2]
        )
        cfg = fake_checkout / rel
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps({"enabled": True, "patterns": [SAMPLE_PATTERN]}), encoding="utf-8")
        monkeypatch.setattr(cascade_patterns, "_DEFAULT_CONFIG_PATH", cfg)

        empty_cwd = tmp_path / "other-repo"
        empty_cwd.mkdir()
        monkeypatch.chdir(empty_cwd)

        loaded = load_user_patterns()
        assert [p["id"] for p in loaded] == ["U-4276"]
