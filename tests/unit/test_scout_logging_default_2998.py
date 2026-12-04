"""#2998: Scout's file log defaults under the repo's gitignored data/, the
handler is attached once, and setup_tracing returns it so a caller can detach it.

Every test points HOME at a tmp_path folder first, so no run (failing or
passing) can write under the real home directory, and every handler a test
attaches is removed and closed afterwards so no other test sees it.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

import assemblyzero
from assemblyzero.workflows.scout import instrumentation
from assemblyzero.workflows.scout.instrumentation import setup_tracing

SCOUT_LOGGER = "assemblyzero.workflows.scout"
LOG_NAME = "scout-workflow.log"


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "fake-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("ASSEMBLYZERO_ROOT", raising=False)
    assert Path.home() == home
    return home


@pytest.fixture
def scout_logger():
    """The real scout logger; handlers a test adds are removed and closed."""
    log = logging.getLogger(SCOUT_LOGGER)
    before = list(log.handlers)
    yield log
    for handler in list(log.handlers):
        if handler not in before:
            log.removeHandler(handler)
            handler.close()


def _file_handlers_for(log: logging.Logger, path: Path) -> list[logging.FileHandler]:
    target = os.path.abspath(path)
    return [
        h
        for h in log.handlers
        if isinstance(h, logging.FileHandler) and h.baseFilename == target
    ]


def _files_under(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if p.is_file()]


def test_default_log_dir_is_root_data_telemetry_scout(
    tmp_path: Path, fake_home: Path, scout_logger: logging.Logger
) -> None:
    """(a) log_dir omitted: the log is <root>/data/telemetry/scout/scout-workflow.log."""
    root = tmp_path / "az-root"
    root.mkdir()

    config = setup_tracing(
        enable_langsmith=False, log_to_file=True, assemblyzero_root=root
    )

    expected = root / "data" / "telemetry" / "scout" / LOG_NAME
    assert config["file_logging_enabled"] is True
    assert config["log_file"] == str(expected)
    assert expected.is_file()
    assert fake_home not in expected.parents


def test_nothing_written_under_home_when_root_given(
    tmp_path: Path, fake_home: Path, scout_logger: logging.Logger
) -> None:
    """(b) With a root given, the home directory receives no file at all."""
    root = tmp_path / "az-root"
    root.mkdir()

    setup_tracing(enable_langsmith=False, log_to_file=True, assemblyzero_root=root)
    logging.getLogger(SCOUT_LOGGER + ".nodes").warning("2998 home guard line")

    assert _files_under(fake_home) == []
    assert not (fake_home / ".assemblyzero").exists()


def test_root_from_env_when_not_threaded(
    tmp_path: Path,
    fake_home: Path,
    scout_logger: logging.Logger,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(a, root None) ASSEMBLYZERO_ROOT anchors the default, as the spec runner's root rule does."""
    env_root = tmp_path / "env-root"
    env_root.mkdir()
    monkeypatch.setenv("ASSEMBLYZERO_ROOT", str(env_root))

    config = setup_tracing(enable_langsmith=False, log_to_file=True)

    expected = env_root.resolve() / "data" / "telemetry" / "scout" / LOG_NAME
    assert config["log_file"] == str(expected)
    assert expected.is_file()
    assert _files_under(fake_home) == []


def test_root_from_package_location_without_env(fake_home: Path) -> None:
    """(a, root None, no env) the default is the package's own repo root, never home."""
    package_root = Path(assemblyzero.__file__).resolve().parent.parent

    default = instrumentation.default_log_dir(None)
    assert default == package_root / "data" / "telemetry" / "scout"
    assert default != Path.home() / ".assemblyzero" / "logs" / "scout"


def test_second_call_reuses_the_handler(
    tmp_path: Path, fake_home: Path, scout_logger: logging.Logger
) -> None:
    """(c) Two calls with one log_dir: one FileHandler, each line written once."""
    log_dir = tmp_path / "logs"

    setup_tracing(enable_langsmith=False, log_dir=log_dir)
    setup_tracing(enable_langsmith=False, log_dir=log_dir)

    log_file = log_dir / LOG_NAME
    handlers = _file_handlers_for(scout_logger, log_file)
    assert len(handlers) == 1

    marker = "2998 single line marker"
    logging.getLogger(SCOUT_LOGGER + ".nodes").warning(marker)
    handlers[0].flush()
    assert log_file.read_text(encoding="utf-8").count(marker) == 1


def test_config_returns_the_attached_handler(
    tmp_path: Path, fake_home: Path, scout_logger: logging.Logger
) -> None:
    """(d) config["file_handler"] is the attached handler; removeHandler plus close detaches it."""
    config = setup_tracing(enable_langsmith=False, log_dir=tmp_path / "logs")

    handler = config["file_handler"]
    assert isinstance(handler, logging.FileHandler)
    assert handler in scout_logger.handlers
    assert handler.baseFilename == os.path.abspath(config["log_file"])

    scout_logger.removeHandler(handler)
    handler.close()
    assert handler not in scout_logger.handlers
    assert _file_handlers_for(scout_logger, Path(config["log_file"])) == []


def test_no_file_handler_when_file_logging_off(
    fake_home: Path, scout_logger: logging.Logger
) -> None:
    """(d) log_to_file=False returns no handler and attaches none."""
    before = list(scout_logger.handlers)

    config = setup_tracing(enable_langsmith=False, log_to_file=False)

    assert config["file_handler"] is None
    assert config["file_logging_enabled"] is False
    assert scout_logger.handlers == before


def test_langsmith_still_sets_process_env(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(f) Documented non-change: enabling LangSmith sets the two process variables."""
    monkeypatch.setenv("LANGSMITH_API_KEY", "not-a-real-key")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    monkeypatch.setenv("LANGCHAIN_PROJECT", "before-2998")

    config = setup_tracing(
        project_name="project-2998", enable_langsmith=True, log_to_file=False
    )

    assert config["langsmith_enabled"] is True
    assert os.environ["LANGCHAIN_TRACING_V2"] == "true"
    assert os.environ["LANGCHAIN_PROJECT"] == "project-2998"
