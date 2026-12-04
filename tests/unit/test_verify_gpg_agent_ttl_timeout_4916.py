"""verify_gpg_agent_ttl.py bounds both gpgconf calls with a timeout (#4916).

A wedged gpgconf used to block the tool forever, so it never reached exit 2
("could not check"). Each test puts a stand-in ``gpgconf`` on PATH: a real
executable run as a real child process, which sleeps on the call under test.
The stand-in is the only gpgconf these tests can reach; nothing here runs gpg,
gpg-agent or pinentry.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

_TOOL = Path(__file__).resolve().parents[2] / "tools" / "verify_gpg_agent_ttl.py"

# The stand-in sleeps this long on a "hung" call. It is longer than the
# shortened timeout below, and short enough that the old code, which had no
# timeout, fails the test in seconds instead of hanging the suite.
_HANG_SECONDS = 5
_SHORT_TIMEOUT = 1

_STANDIN = """#!{python}
import sys
import time

args = sys.argv[1:]
if args == ["--list-dirs", "homedir"]:
    if {hang_homedir!r}:
        time.sleep({hang})
    print({home!r})
    sys.exit(0)
if args == ["--list-options", "gpg-agent"]:
    if {hang_options!r}:
        time.sleep({hang})
    for name in ("default-cache-ttl", "max-cache-ttl",
                 "default-cache-ttl-ssh", "max-cache-ttl-ssh"):
        print(name + ":16:0:cache ttl:3:3:N:600::{ttl}")
    sys.exit(0)
sys.exit(3)
"""


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_gpg_agent_ttl_4916", _TOOL)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_standin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    hang_homedir: bool = False,
    hang_options: bool = False,
    ttl: str = "0",
) -> Path:
    """Write a stand-in gpgconf first on PATH; return the gpg home it reports."""
    home = tmp_path / "gnupg"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "gpgconf"
    script.write_text(
        _STANDIN.format(
            python=sys.executable,
            hang_homedir=hang_homedir,
            hang_options=hang_options,
            hang=_HANG_SECONDS,
            home=str(home),
            ttl=ttl,
        ),
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    return home


def _shorten_timeout(mod: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    # raising=False: on the code before #4916 the constant does not exist, and
    # the test must then fail on behaviour (no exit 2), not on a missing name.
    monkeypatch.setattr(mod, "GPGCONF_TIMEOUT_SECONDS", _SHORT_TIMEOUT, raising=False)


class TestHungGpgconfExits2:
    def test_t1_hung_list_dirs_exits_2_within_the_bound(
        self, tmp_path, monkeypatch, operator_alerts, capsys
    ) -> None:
        _install_standin(tmp_path, monkeypatch, hang_homedir=True)
        mod = _load_tool()
        _shorten_timeout(mod, monkeypatch)

        start = time.monotonic()
        with pytest.raises(SystemExit) as exc:
            mod.gpg_homedir()
        elapsed = time.monotonic() - start

        assert exc.value.code == 2
        assert elapsed <= _SHORT_TIMEOUT + 1, f"took {elapsed:.2f}s"
        assert len(operator_alerts) == 1

    def test_t2_hung_list_options_exits_2_within_the_bound(
        self, tmp_path, monkeypatch, operator_alerts, capsys
    ) -> None:
        _install_standin(tmp_path, monkeypatch, hang_options=True)
        mod = _load_tool()
        _shorten_timeout(mod, monkeypatch)

        start = time.monotonic()
        with pytest.raises(SystemExit) as exc:
            mod.query_running_agent()
        elapsed = time.monotonic() - start

        assert exc.value.code == 2
        assert elapsed <= _SHORT_TIMEOUT + 1, f"took {elapsed:.2f}s"
        assert len(operator_alerts) == 1

    @pytest.mark.parametrize(
        ("hang", "command"),
        [
            ("homedir", "gpgconf --list-dirs homedir"),
            ("options", "gpgconf --list-options gpg-agent"),
        ],
    )
    def test_t3_message_names_the_command_and_the_timeout(
        self, tmp_path, monkeypatch, operator_alerts, capsys, hang, command
    ) -> None:
        _install_standin(
            tmp_path,
            monkeypatch,
            hang_homedir=hang == "homedir",
            hang_options=hang == "options",
        )
        mod = _load_tool()
        _shorten_timeout(mod, monkeypatch)

        call = mod.gpg_homedir if hang == "homedir" else mod.query_running_agent
        with pytest.raises(SystemExit):
            call()
        err = capsys.readouterr().err
        assert command in err
        assert f"{_SHORT_TIMEOUT}s" in err


class TestExitOneIsUnchanged:
    def test_t4_non_compliant_ttl_still_exits_1(
        self, tmp_path, monkeypatch, operator_alerts, capsys
    ) -> None:
        home = _install_standin(tmp_path, monkeypatch, ttl="600")
        (home / "gpg-agent.conf").write_text(
            "default-cache-ttl 600\nmax-cache-ttl 600\n"
            "default-cache-ttl-ssh 600\nmax-cache-ttl-ssh 600\n",
            encoding="utf-8",
        )
        mod = _load_tool()

        assert mod.main() == 1
        assert "Remediation:" in capsys.readouterr().out

    def test_t4_a_timeout_in_main_exits_2_and_prints_no_remediation(
        self, tmp_path, monkeypatch, operator_alerts, capsys
    ) -> None:
        home = _install_standin(tmp_path, monkeypatch, hang_options=True)
        (home / "gpg-agent.conf").write_text(
            "default-cache-ttl 0\nmax-cache-ttl 0\n"
            "default-cache-ttl-ssh 0\nmax-cache-ttl-ssh 0\n",
            encoding="utf-8",
        )
        mod = _load_tool()
        _shorten_timeout(mod, monkeypatch)

        with pytest.raises(SystemExit) as exc:
            mod.main()
        assert exc.value.code == 2
        assert "Remediation:" not in capsys.readouterr().out
