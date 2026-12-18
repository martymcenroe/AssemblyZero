"""A pytest child without the alert isolation cannot reach the real alerts log (#5090).

The isolation of #4948 works through the environment, so three kinds of child
slipped past it:

* a Python child started with an explicit ``env=`` that leaves ``HOME`` out,
  whose ``Path.home()`` then falls back to the password database and the real
  home (requirements 1 and 2);
* a nested pytest that inherits ``ASSEMBLYZERO_TEST_ALERT_DIR`` but not the
  isolation behind it (requirement 4);
* a child whose ``sitecustomize`` failed to patch ``assemblyzero.core.alert``
  and said nothing (requirement 5).

Each test runs a child pytest in a suite under ``tmp_path`` whose conftest
loads this repository's ``pytest_sessionstart`` and ``pytest_sessionfinish``.
No child here imports the real alert module, and no child's home is the real
one: requirement 3 is the fixture below, which reads only the real log's line
count, byte size and SHA-256 before and after each test, never its lines.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the home redirect is the POSIX side (#4948, #5089)"
)

ROOT = Path(__file__).resolve().parents[2]
SITE_DIR = ROOT / "tests" / "alert_isolation_site"
REAL_HOME_ENV = "ASSEMBLYZERO_TEST_REAL_HOME"
ALERT_DIR_ENV = "ASSEMBLYZERO_TEST_ALERT_DIR"

CHILD_CONFTEST = f"""
import sys
sys.path.insert(0, {str(ROOT)!r})
from tests.conftest import pytest_sessionfinish, pytest_sessionstart  # noqa: F401
"""


def _real_home() -> str:
    """The operator's home, never a stand-in: what the outer run recorded,
    else the password database."""
    recorded = os.environ.get(REAL_HOME_ENV)
    if recorded:
        return os.path.realpath(recorded)
    import pwd

    return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)


def _fingerprint(path: Path) -> tuple[int, int, str] | None:
    """Line count, byte size and SHA-256 of ``path``; None when absent."""
    if not path.is_file():
        return None
    data = path.read_bytes()
    return data.count(b"\n"), len(data), hashlib.sha256(data).hexdigest()


@pytest.fixture(autouse=True)
def real_alerts_log_unchanged():
    """Requirement 3: the real alerts log is byte-for-byte the same after each
    test. Nothing starts unless this process already runs off the real home."""
    if os.path.realpath(os.path.expanduser("~")) == _real_home():
        pytest.fail("not starting a child: HOME is the real home")
    if not os.environ.get(ALERT_DIR_ENV):
        pytest.fail(f"not starting a child: {ALERT_DIR_ENV} is not set")
    log = Path(_real_home()) / ".assemblyzero" / "alerts.jsonl"
    before = _fingerprint(log)
    yield
    assert _fingerprint(log) == before


def _run_child_pytest(tmp_path: Path, source: str, env: dict[str, str]):
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "conftest.py").write_text(CHILD_CONFTEST, encoding="utf-8")
    (suite / "test_child_5090.py").write_text(textwrap.dedent(source), encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(suite), "--rootdir", str(suite),
         "-p", "no:cacheprovider", "-q"],
        cwd=str(suite), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=300, check=False,
    )


def test_a_python_child_whose_env_has_no_home_fails_the_test_that_starts_it(tmp_path):
    """Requirement 1: the child pytest fails, naming the test and the missing HOME."""
    result = _run_child_pytest(tmp_path, """
        import os
        import subprocess
        import sys

        def test_starts_a_python_child_with_no_home_5090():
            subprocess.run([sys.executable, "-c", "pass"],
                           env={"PATH": os.environ["PATH"]}, check=True)
        """, dict(os.environ))

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "test_starts_a_python_child_with_no_home_5090" in output, output
    assert "HOME is missing" in output, output
    assert "#5090" in output, output


def test_a_python_child_with_a_temp_home_or_the_inherited_env_passes(tmp_path):
    """Requirement 2: a temp HOME, or an env built from os.environ, passes."""
    result = _run_child_pytest(tmp_path, """
        import os
        import subprocess
        import sys

        def test_a_temp_home(tmp_path):
            subprocess.run([sys.executable, "-c", "pass"], check=True,
                           env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)})

        def test_the_inherited_env():
            subprocess.run([sys.executable, "-c", "pass"], env=dict(os.environ), check=True)
        """, dict(os.environ))

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "2 passed" in output, output


def test_a_nested_pytest_under_the_marker_without_the_isolation_installs_it_again(tmp_path):
    """Requirement 4: the marker is inherited, but HOME is the recorded home and
    the site folder is off PYTHONPATH. The child's session puts both back.
    The recorded home is a folder under tmp_path, never the real one."""
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    site = os.path.realpath(SITE_DIR)
    kept = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep)
            if p and os.path.realpath(p) != site]
    env = {**os.environ, REAL_HOME_ENV: str(fake_home), "HOME": str(fake_home)}
    env.pop("PYTHONPATH", None)
    if kept:
        env["PYTHONPATH"] = os.pathsep.join(kept)

    result = _run_child_pytest(tmp_path, f"""
        import os
        from pathlib import Path

        FAKE_HOME = {str(fake_home)!r}
        SITE = {site!r}

        def test_the_isolation_is_back_5090():
            assert os.path.realpath(Path.home()) != os.path.realpath(FAKE_HOME)
            first = os.environ["PYTHONPATH"].split(os.pathsep)[0]
            assert os.path.realpath(first) == SITE
        """, env)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "1 passed" in output, output


def test_a_failed_patch_in_a_grandchild_fails_the_child_session(tmp_path):
    """Requirement 5: a grandchild whose alert module has no ``_state_dir``
    makes ``_patch`` raise; it still exits 0, and the child pytest fails naming
    it and #4948. The alert module it imports is a stand-in under tmp_path, and
    the child records into its own alert folder, not this run's."""
    stub = tmp_path / "stub"
    (stub / "assemblyzero" / "core").mkdir(parents=True)
    (stub / "assemblyzero" / "__init__.py").write_text("", encoding="utf-8")
    (stub / "assemblyzero" / "core" / "__init__.py").write_text("", encoding="utf-8")
    (stub / "assemblyzero" / "core" / "alert.py").write_text(
        'MARK = "stand-in alert module 5090"\n_ses_client = None\n_toast_runner = None\n',
        encoding="utf-8",
    )
    grandchild = tmp_path / "grandchild" / "grandchild_5090.py"
    grandchild.parent.mkdir()
    grandchild.write_text(
        "import assemblyzero.core.alert as alert\nprint(alert.MARK)\n", encoding="utf-8"
    )
    env = {**os.environ, ALERT_DIR_ENV: str(tmp_path / "child-alert-dir")}

    result = _run_child_pytest(tmp_path, f"""
        import os
        import subprocess
        import sys

        def test_a_grandchild_whose_alert_module_cannot_be_patched_5090():
            env = dict(os.environ, PYTHONPATH=os.pathsep.join([{str(SITE_DIR)!r}, {str(stub)!r}]))
            result = subprocess.run([sys.executable, {str(grandchild)!r}], env=env,
                                    cwd={str(stub)!r}, capture_output=True, text=True,
                                    timeout=120, check=False)
            assert result.returncode == 0, result.stderr
            assert "stand-in alert module 5090" in result.stdout, result.stdout
        """, env)

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "1 passed" in output, output
    assert "#4948" in output, output
    assert "grandchild_5090.py" in output, output
    assert "AttributeError" in output, output
