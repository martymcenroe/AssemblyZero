"""The derived Projects root (#3609, #4773, #4826)."""

import json
from pathlib import Path

import pytest

from assemblyzero.core import projects_root as pr
from assemblyzero.core.projects_root import REPO_ROOT, spellings


def test_repo_root_is_this_checkout():
    assert (REPO_ROOT / "pyproject.toml").is_file()
    assert (REPO_ROOT / "assemblyzero" / "core" / "projects_root.py").is_file()


def test_projects_is_the_checkouts_parent_when_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setattr(pr, "CONFIG_PATH", tmp_path / "no-config.json")
    assert pr.PROJECTS == REPO_ROOT.parent


def test_projects_is_first_configured_root(tmp_path, monkeypatch):
    first = tmp_path / "first-projects"
    second = tmp_path / "second-projects"
    roots_file = tmp_path / "projects-roots.json"
    roots_file.write_text(json.dumps({"roots": [str(first), str(second)]}), encoding="utf-8")
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"version": "1.0", "paths": {"projects_roots_file": {"unix": str(roots_file)}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(pr, "CONFIG_PATH", cfg)
    monkeypatch.setattr(pr, "_windows", lambda: False)
    assert pr.PROJECTS == first
    assert pr.PROJECTS_ROOTS == [first, second]


@pytest.mark.parametrize(
    "path",
    [
        "C:\\Users\\dev\\Projects",
        "C:/Users/dev/Projects",
        "c:\\Users\\dev\\Projects\\",
        "/c/Users/dev/Projects",
        "/mnt/c/Users/dev/Projects",
        "/mnt/c/Users/dev/Projects/",
    ],
)
def test_every_drive_spelling_gives_the_same_three(path):
    assert spellings(path) == {
        "windows": "C:\\Users\\dev\\Projects",
        "git_bash": "/c/Users/dev/Projects",
        "wsl": "/mnt/c/Users/dev/Projects",
    }


def test_a_path_on_no_drive_has_one_spelling():
    assert spellings("/home/runner/work/AssemblyZero") == {
        "windows": "/home/runner/work/AssemblyZero",
        "git_bash": "/home/runner/work/AssemblyZero",
        "wsl": "/home/runner/work/AssemblyZero",
    }


def test_a_longer_top_directory_is_not_a_drive():
    assert spellings("/home/dev")["git_bash"] == "/home/dev"
    assert spellings("/mnt/data/x")["wsl"] == "/mnt/data/x"


def test_the_default_is_the_checkouts_parent(tmp_path, monkeypatch):
    monkeypatch.setattr(pr, "CONFIG_PATH", tmp_path / "no-config.json")
    assert spellings() == spellings(REPO_ROOT.parent)
    assert spellings() == spellings(pr.PROJECTS)
    assert Path(spellings()["wsl"]).name == REPO_ROOT.parent.name or spellings()["wsl"].endswith(
        REPO_ROOT.parent.name
    )


# --- #5110: the roots setting's live_copies names the copy to use ------------


def _two_copies(tmp_path, name="twin", second_is_checkout=True):
    """Two roots, each holding ``name``; the second copy is a git checkout unless told not to."""
    first = tmp_path / "first-projects"
    second = tmp_path / "second-projects"
    (first / name / ".git").mkdir(parents=True)
    (second / name).mkdir(parents=True)
    if second_is_checkout:
        (second / name / ".git").mkdir()
    return first, second, [first / name, second / name]


def _setting(tmp_path, roots, live_copies=None):
    data = {"roots": [str(root) for root in roots]}
    if live_copies is not None:
        data["live_copies"] = live_copies
    setting = tmp_path / "projects-roots.json"
    setting.write_text(json.dumps(data), encoding="utf-8")
    return setting


def test_a_live_copies_entry_picks_the_copy_it_names(tmp_path):
    first, second, copies = _two_copies(tmp_path)
    setting = _setting(
        tmp_path, [first, second],
        {"twin": {"path": str(second / "twin"), "word": "a test ruling"}},
    )
    assert pr.live_copy_named(setting, "twin", windows=False) == second / "twin"
    assert pr.live_copy("twin", copies, setting, windows=False) == second / "twin"


def test_a_live_copies_entry_is_spelled_for_the_side(tmp_path):
    setting = _setting(
        tmp_path, ["/home/example/Projects"],
        {
            "ubuntu-side": {"path": "/home/example/Projects/ubuntu-side"},
            "drive-side": {"path": "/mnt/c/Users/example/Projects/drive-side"},
        },
    )
    assert pr.live_copy_named(setting, "ubuntu-side", windows=True) == Path(
        "//wsl.localhost/Ubuntu/home/example/Projects/ubuntu-side"
    )
    assert pr.live_copy_named(setting, "drive-side", windows=True) == Path("C:/Users/example/Projects/drive-side")
    assert pr.live_copy_named(setting, "ubuntu-side", windows=False) == Path("/home/example/Projects/ubuntu-side")


def test_two_copies_with_no_live_copies_entry_are_still_refused(tmp_path):
    first, second, copies = _two_copies(tmp_path)
    setting = _setting(tmp_path, [first, second], {"someone-else": {"path": str(second / "someone-else")}})
    assert pr.live_copy_named(setting, "twin", windows=False) is None
    with pytest.raises(pr.DuplicateCopies) as caught:
        pr.live_copy("twin", copies, setting, windows=False)
    assert str(first / "twin") in str(caught.value)
    assert str(second / "twin") in str(caught.value)

    no_map = _setting(tmp_path, [first, second])
    with pytest.raises(pr.DuplicateCopies):
        pr.live_copy("twin", copies, no_map, windows=False)
    with pytest.raises(pr.DuplicateCopies):
        pr.live_copy("twin", copies, None, windows=False)


def test_an_entry_naming_a_folder_that_is_not_a_copy_found_is_refused(tmp_path):
    first, second, copies = _two_copies(tmp_path)
    elsewhere = tmp_path / "elsewhere" / "twin"
    (elsewhere / ".git").mkdir(parents=True)
    setting = _setting(tmp_path, [first, second], {"twin": {"path": str(elsewhere)}})
    with pytest.raises(pr.LiveCopyRefused) as caught:
        pr.live_copy("twin", copies, setting, windows=False)
    message = str(caught.value)
    assert str(elsewhere) in message
    assert "not one of the copies found" in message
    assert str(first / "twin") in message and str(second / "twin") in message


def test_an_entry_naming_a_copy_that_is_not_a_git_checkout_is_refused(tmp_path):
    first, second, copies = _two_copies(tmp_path, second_is_checkout=False)
    setting = _setting(tmp_path, [first, second], {"twin": {"path": str(second / "twin")}})
    with pytest.raises(pr.LiveCopyRefused) as caught:
        pr.live_copy("twin", copies, setting, windows=False)
    assert str(second / "twin") in str(caught.value)
    assert "not a git checkout" in str(caught.value)


@pytest.mark.parametrize(
    ("live_copies", "reason"),
    [
        (["twin"], "'live_copies' that is not an object"),
        ({"twin": "/somewhere/twin"}, "entry for twin that is not an object"),
        ({"twin": {"word": "no path"}}, "no 'path'"),
        ({"twin": {"path": 7}}, "no 'path'"),
        ({"twin": {"path": "relative/twin"}}, "not an absolute path in Ubuntu's spelling"),
        ({"twin": {"path": "/somewhere/../twin"}}, "holds '..'"),
    ],
)
def test_a_malformed_live_copies_entry_is_refused_naming_the_setting(tmp_path, live_copies, reason):
    first, second, copies = _two_copies(tmp_path)
    setting = _setting(tmp_path, [first, second], live_copies)
    with pytest.raises(pr.LiveCopyRefused) as caught:
        pr.live_copy("twin", copies, setting, windows=False)
    assert str(setting) in str(caught.value)
    assert reason in str(caught.value)


def _configured(tmp_path, monkeypatch, setting):
    """Point the module's config at ``setting``, read on Ubuntu's side."""
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"paths": {"projects_roots_file": {"unix": str(setting)}}}), encoding="utf-8")
    monkeypatch.setattr(pr, "CONFIG_PATH", cfg)
    monkeypatch.setattr(pr, "_windows", lambda: False)


def _with_solo(first):
    """A repository held under the first root only, which live_copies never touches."""
    (first / "solo" / ".git").mkdir(parents=True)
    return first / "solo"


def test_locate_repo_gives_the_live_copy_of_a_mapped_repository(tmp_path, monkeypatch):
    first, second, _ = _two_copies(tmp_path)
    setting = _setting(tmp_path, [first, second], {"twin": {"path": str(second / "twin")}})
    _configured(tmp_path, monkeypatch, setting)
    assert pr.read_roots_setting(setting, windows=False) == [first, second]
    assert pr.PROJECTS_ROOTS == [first, second]
    assert pr.locate_repo("twin") == second / "twin"
    assert pr.locate_repo("twin", [first, second]) == second / "twin"


def test_locate_repo_still_refuses_an_unmapped_duplicate(tmp_path, monkeypatch):
    first, second, _ = _two_copies(tmp_path)
    setting = _setting(tmp_path, [first, second], {"someone-else": {"path": str(second / "someone-else")}})
    _configured(tmp_path, monkeypatch, setting)
    for roots in (None, [first, second]):
        with pytest.raises(pr.DuplicateCopies) as caught:
            pr.locate_repo("twin", roots)
        message = str(caught.value)
        assert "more than one Projects root" in message
        assert str(first / "twin") in message and str(second / "twin") in message


def test_repositories_lists_only_the_live_copy_of_a_mapped_repository(tmp_path, monkeypatch):
    first, second, _ = _two_copies(tmp_path)
    solo = _with_solo(first)
    setting = _setting(tmp_path, [first, second], {"twin": {"path": str(second / "twin")}})
    _configured(tmp_path, monkeypatch, setting)
    for roots in (None, [first, second]):
        found, twice = pr.repositories(roots)
        assert found == [solo, second / "twin"]
        assert twice == {}


def test_repositories_still_holds_back_an_unmapped_duplicate(tmp_path, monkeypatch):
    first, second, _ = _two_copies(tmp_path)
    solo = _with_solo(first)
    setting = _setting(tmp_path, [first, second], {"someone-else": {"path": str(second / "someone-else")}})
    _configured(tmp_path, monkeypatch, setting)
    for roots in (None, [first, second]):
        found, twice = pr.repositories(roots)
        assert found == [solo]
        assert twice == {"twin": [first, second]}


def test_roots_other_than_the_configured_ones_read_no_live_copies(tmp_path, monkeypatch):
    first, second, _ = _two_copies(tmp_path)
    setting = _setting(tmp_path, [first, second], {"twin": {"path": str(second / "twin")}})
    _configured(tmp_path, monkeypatch, setting)
    other_first, other_second, _ = _two_copies(tmp_path / "other")
    with pytest.raises(pr.DuplicateCopies):
        pr.locate_repo("twin", [other_first, other_second])
    found, twice = pr.repositories([other_first, other_second])
    assert found == []
    assert twice == {"twin": [other_first, other_second]}
    # a subset of the configured roots still reads them
    assert pr.locate_repo("twin", [second, first]) == second / "twin"


@pytest.mark.parametrize("lookup", ["locate_repo", "repositories"])
@pytest.mark.parametrize(
    ("which", "reason"),
    [
        ("malformed", "not an absolute path in Ubuntu's spelling"),
        ("not-a-copy", "not one of the copies found"),
        ("not-a-checkout", "not a git checkout"),
    ],
)
def test_each_lookup_refuses_a_bad_live_copies_entry_with_its_reason(tmp_path, monkeypatch, lookup, which, reason):
    first, second, _ = _two_copies(tmp_path)
    third = tmp_path / "third-projects"
    (third / "twin").mkdir(parents=True)  # a folder named like the repository, not a git checkout
    elsewhere = tmp_path / "elsewhere" / "twin"
    (elsewhere / ".git").mkdir(parents=True)
    path = {"malformed": "relative/twin", "not-a-copy": str(elsewhere), "not-a-checkout": str(third / "twin")}[which]
    roots = [first, second, third]
    setting = _setting(tmp_path, roots, {"twin": {"path": path}})
    _configured(tmp_path, monkeypatch, setting)
    calls = {"locate_repo": lambda given: pr.locate_repo("twin", given), "repositories": pr.repositories}
    for given in (None, roots):
        with pytest.raises(pr.LiveCopyRefused) as caught:
            calls[lookup](given)
        assert str(setting) in str(caught.value)
        assert reason in str(caught.value)
