"""An unreadable flag config file gets its own status and the run goes on (#3130).

`needs_flip` raises `ValueError` for a file it cannot read or parse (#4662).
`process_repo` turns that into `ERROR_UNREADABLE_CONFIG`, so `main` lists it
in the summary, alerts once, exits 2 and still classifies the repositories
after the bad one. Real directories in `tmp_path`; no git, no GitHub. The
config file's name is read off the path `process_repo` itself checks.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import tools.backfill_assemblyzero_flag as flag_mod


@pytest.fixture
def config_name(tmp_path: Path) -> str:
    """The file name `process_repo` checks for in a repository directory.

    A path subclass records each path the real `process_repo` asks
    `exists()` of, on a probe directory that holds no config file.
    """
    asked: list[Path] = []

    class Asking(type(tmp_path)):
        def exists(self, *, follow_symlinks: bool = True) -> bool:
            asked.append(Path(self))
            return super().exists(follow_symlinks=follow_symlinks)

    probe = tmp_path / "probe"
    probe.mkdir()
    flag_mod.process_repo(Asking(probe), dry_run=True)
    names = [p.name for p in asked if p.parent == probe]
    assert len(names) == 1, asked
    return names[0]


def _mk_repo(root: Path, name: str, config: str | None, config_name: str) -> Path:
    """A plain directory holding the flag config file with the given text.

    `config=None` makes the config file a directory, so reading it fails.
    """
    repo = root / name
    repo.mkdir(parents=True)
    target = repo / config_name
    if config is None:
        target.mkdir()
    else:
        target.write_text(config, encoding="utf-8")
    return repo


@pytest.mark.parametrize("dry_run", [True, False], ids=["preview", "apply"])
def test_corrupt_config_is_error_unreadable_config(
    tmp_path: Path, dry_run: bool, config_name: str
) -> None:
    repo = _mk_repo(tmp_path, "repo-a", "{corrupt", config_name)
    result = flag_mod.process_repo(repo, dry_run=dry_run)
    assert result.name == "repo-a"
    assert result.status == "ERROR_UNREADABLE_CONFIG"
    assert "cannot read or parse" in result.detail


@pytest.mark.parametrize("dry_run", [True, False], ids=["preview", "apply"])
def test_unreadable_config_is_error_unreadable_config(
    tmp_path: Path, dry_run: bool, config_name: str
) -> None:
    repo = _mk_repo(tmp_path, "repo-a", None, config_name)
    result = flag_mod.process_repo(repo, dry_run=dry_run)
    assert result.status == "ERROR_UNREADABLE_CONFIG"
    assert "cannot read or parse" in result.detail


def test_run_lists_unreadable_config_and_classifies_the_rest(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    operator_alerts: list,
    config_name: str,
) -> None:
    _mk_repo(tmp_path, "repo-a", '{"assemblyZero": true}\n', config_name)
    _mk_repo(tmp_path, "repo-b", "{corrupt", config_name)
    _mk_repo(tmp_path, "repo-c", "{}\n", config_name)

    rc = flag_mod.main(["--root", str(tmp_path)])
    out, err = capsys.readouterr()

    assert rc == 2
    assert "--- repo-c ---" in out
    assert "ALREADY_TRUE: 1" in out
    assert "ERROR_UNREADABLE_CONFIG: 1" in out
    assert "NEEDS_FLIP: 1" in out
    assert "ERROR: repo-b: ERROR_UNREADABLE_CONFIG: cannot read or parse" in err
    assert len(operator_alerts) == 1
