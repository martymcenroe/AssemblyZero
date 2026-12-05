"""The tools config loader refuses a relative or `..` path at load, and never
rewrites or blanks one (#3101, #3102).

- #3101: a path the sanitizer rejected came back as the empty string, which a
  caller joins onto as the current directory. A rejected path is now a
  validation error: `load_error` names the key, the format and the reason, and
  every getter returns its default.
- #3102: the sanitizer deleted `..` text, so a `..` path became a different
  valid path, and it resolved a relative remnant against the current
  directory. A value is now refused, never rewritten, when it holds a `..` part
  or is not absolute, by one parser for both formats.

Every test points CONFIG_PATH at a file under tmp_path; none reads the real
config. Paths are another user's (`dev`), never a real one.

Issues: #3101, #3102
"""

import copy
import json
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

import assemblyzero_config
from assemblyzero_config import DEFAULTS

FLEET_KEYS = ("assemblyzero_root", "projects_root", "user_claude_dir")

#: Clean absolute values in both formats for every key the loader reads.
CLEAN = {
    "assemblyzero_root": {
        "windows": "C:\\Users\\dev\\Projects\\AssemblyZero",
        "unix": "/home/dev/Projects/AssemblyZero",
    },
    "projects_root": {"windows": "C:\\Users\\dev\\Projects", "unix": "/home/dev/Projects"},
    "user_claude_dir": {"windows": "C:\\Users\\dev\\.claude", "unix": "/home/dev/.claude"},
    "new_repo_root": {"windows": "D:\\Repos", "unix": "/srv/dev/repos"},
    "projects_roots_file": {
        "windows": "C:\\Users\\dev\\fleet\\roots.json",
        "unix": "/home/dev/fleet/roots.json",
    },
}


def _config_from(tmp_path, monkeypatch, paths):
    """A config read by the real loader from a JSON file under tmp_path, on a
    machine read as Ubuntu."""
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"version": "1.0", "paths": paths}), encoding="utf-8")
    monkeypatch.setattr(assemblyzero_config, "CONFIG_PATH", path)
    monkeypatch.setattr(assemblyzero_config.AssemblyZeroConfig, "_detected_os", "unix")
    return path, assemblyzero_config.AssemblyZeroConfig()


def _no_file_config(tmp_path, monkeypatch):
    monkeypatch.setattr(assemblyzero_config, "CONFIG_PATH", tmp_path / "absent.json")
    monkeypatch.setattr(assemblyzero_config.AssemblyZeroConfig, "_detected_os", "unix")
    return assemblyzero_config.AssemblyZeroConfig()


# ---------------------------------------------------------------------------
# #3101: a rejected path is a load error and the key gets its default, never ""
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["x..y", ""], ids=["two-dots-in-a-relative-name", "empty"])
def test_a_rejected_path_is_a_load_error_and_the_key_gets_its_default(
    tmp_path, monkeypatch, value
):
    path, config = _config_from(tmp_path, monkeypatch, {
        "assemblyzero_root": {"windows": "C:\\Users\\dev\\AZ", "unix": value},
    })
    assert config.load_error is not None
    assert str(path) in config.load_error
    assert "Path 'assemblyzero_root' format 'unix' is not an absolute path" in config.load_error
    assert config.assemblyzero_root("unix") == DEFAULTS["assemblyzero_root"]["unix"]
    assert config.assemblyzero_root("unix") != ""


def test_a_directory_name_holding_two_dots_is_kept_as_written(tmp_path, monkeypatch):
    """`a..b` is a name, not a `..` part; it was blanked to "" before."""
    _, config = _config_from(tmp_path, monkeypatch, {
        "assemblyzero_root": {"windows": "C:\\srv\\a..b", "unix": "/srv/a..b"},
    })
    assert config.load_error is None
    assert config.assemblyzero_root("unix") == "/srv/a..b"
    assert config.assemblyzero_root("windows") == "C:\\srv\\a..b"
    assert config.assemblyzero_root("auto") == "/srv/a..b"


# ---------------------------------------------------------------------------
# #3102: a `..` path is refused, never rewritten into another path
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key, fmt, value, getter_default", [
    ("assemblyzero_root", "windows", "C:\\Users\\dev\\Projects\\..\\Documents",
     DEFAULTS["assemblyzero_root"]["windows"]),
    ("projects_root", "unix", "/home/dev/Projects/../Documents",
     DEFAULTS["projects_root"]["unix"]),
    ("new_repo_root", "unix", "/home/dev/../x", DEFAULTS["projects_root"]["unix"]),
    ("projects_roots_file", "windows", "/srv/../roots.json", None),
], ids=["windows-drive", "unix", "new-repo-root", "roots-file-pointer"])
def test_a_dot_dot_part_is_refused_and_never_stripped(
    tmp_path, monkeypatch, key, fmt, value, getter_default
):
    paths = copy.deepcopy({k: CLEAN[k] for k in FLEET_KEYS})
    if key in FLEET_KEYS:
        paths[key][fmt] = value
    else:
        paths[key] = {fmt: value}
    _, config = _config_from(tmp_path, monkeypatch, paths)
    assert config.load_error is not None
    assert f"Path '{key}' format '{fmt}' holds a '..' part" in config.load_error
    # Generic message: the value itself is not repeated.
    assert value not in config.load_error
    assert getattr(config, key)(fmt) == getter_default


def test_a_relative_path_is_refused_not_anchored_to_the_current_directory(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    _, config = _config_from(tmp_path, monkeypatch, {
        "projects_root": {"windows": "foo\\bar", "unix": "foo/bar"},
    })
    assert config.load_error is not None
    for fmt in ("windows", "unix"):
        assert f"Path 'projects_root' format '{fmt}' is not an absolute path" in config.load_error
    for key in FLEET_KEYS + ("new_repo_root",):
        for fmt in ("windows", "unix", "auto"):
            got = getattr(config, key)(fmt)
            assert not got.startswith(str(tmp_path)), (key, fmt, got)


#: The eight inputs the Windows-only TestSanitizePath strips, with the reason
#: each is refused for.
REFUSED = [
    ("/foo/../bar/../baz", "holds a '..' part"),
    ("C:\\foo\\..\\bar\\..\\baz", "holds a '..' part"),
    ("....//etc/passwd", "is not an absolute path"),
    ("..../secret", "is not an absolute path"),
    ("foo/....//bar", "is not an absolute path"),
    ("......///etc", "is not an absolute path"),
    ("C:\\foo\\....\\\\..\\bar", "holds a '..' part"),
    ("a/../b/../c/../d/../e", "holds a '..' part"),
]


@pytest.mark.parametrize("value, reason", REFUSED)
def test_sanitize_path_raises_for_each_traversal_input(tmp_path, monkeypatch, value, reason):
    config = _no_file_config(tmp_path, monkeypatch)
    with pytest.raises(assemblyzero_config.ConfigError) as e:
        config._sanitize_path(value)
    assert reason in str(e.value)


@pytest.mark.parametrize("value", [
    "C:\\Users\\dev\\Projects",
    "/c/Users/dev/Projects",
    "/home/dev/Projects",
    "\\\\server\\share\\x",
], ids=["windows-drive", "git-bash", "posix", "unc"])
def test_sanitize_path_returns_a_clean_absolute_path_unchanged_and_silent(
    tmp_path, monkeypatch, caplog, value
):
    config = _no_file_config(tmp_path, monkeypatch)
    with caplog.at_level(logging.WARNING, logger="assemblyzero_config"):
        assert config._sanitize_path(value) == value
    assert caplog.records == []


def test_clean_absolute_values_load_and_come_back_as_written(tmp_path, monkeypatch):
    _, config = _config_from(tmp_path, monkeypatch, copy.deepcopy(CLEAN))
    assert config.load_error is None
    for key, formats in CLEAN.items():
        for fmt, value in formats.items():
            assert getattr(config, key)(fmt) == value, (key, fmt)
