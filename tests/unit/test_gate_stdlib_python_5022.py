"""tools/_gate.py loads and refuses under the stdlib /usr/bin/python3 (#5022).

Commit 8f64a99e made the gate import ``assemblyzero.core.alert``. Importing
it ran ``assemblyzero/core/__init__.py``, whose eager re-exports loaded
``gemini_client``, then ``assemblyzero.telemetry``, then ``orjson``, which the
system interpreter does not have, so every tool that gates on
``require_confirmation`` under ``/usr/bin/python3`` stopped at its import.

Each test here starts the real ``/usr/bin/python3 -I -B``: ``-I`` ignores
PYTHONPATH and the user site, the PATH holds system directories only, HOME is
the test's own folder, and the child reports its ``sys.path`` so the test can
prove no entry of the project's virtual environment is on it. The child puts
``tools/`` first on ``sys.path``, as such a caller does, and:

* runs ``from _gate import require_confirmation`` (requirement 1);
* lists every module that import loaded and fails on any that is neither
  stdlib nor ``assemblyzero`` itself, so a new third-party import on the
  gate's chain fails here even on a host whose system interpreter has that
  package installed (requirement 3);
* feeds a wrong phrase on stdin, and the refusal exits 2 having reached
  ``alert_operator``: its record is in the child's own
  ``~/.assemblyzero/alerts.jsonl`` and its email reached the SES client
  (requirement 2).

The child's SES client is a recorder put where ``alert._ses_client`` is, the
seam the unit tier replaces in-process (#3728). ``-I`` ignores PYTHONPATH, so
the pytest-wide stub of #4948 does not reach this child, and no real mail may
leave a test.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
SYSTEM_PYTHON = Path("/usr/bin/python3")

needs_system_python = pytest.mark.skipif(
    not SYSTEM_PYTHON.is_file(),
    reason=(
        "SKIPPED_NO_SYSTEM_PYTHON: /usr/bin/python3 does not exist on this host, "
        "so the stdlib-interpreter check of tools/_gate.py (#5022) cannot run here"
    ),
)

OPERATION = "rewrite-history"
TARGET = "example/repo"

# The child program. It is written to a file and run by path: argv[1] is the
# tools directory, argv[2] the report it writes, argv[3] the module to import
# ("_gate" or a tool that calls it), argv[4] "refuse" to also run the gate.
CHILD = '''
import json
import sys

baseline = set(sys.modules)
tools_dir, report_path, module_name, mode = sys.argv[1:5]
sys.path.insert(0, tools_dir)

report = {"sys_path": list(sys.path), "executable": sys.executable}


def write_report():
    with open(report_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle)


if module_name == "_gate":
    from _gate import require_confirmation
else:
    __import__(module_name)
    import _gate

    require_confirmation = _gate.require_confirmation

loaded = sorted(set(sys.modules) - baseline)
repo_root = tools_dir.rsplit("/", 1)[0] + "/"
report["loaded"] = loaded
# A loaded top-level name is foreign unless it is stdlib or a file of this
# repository (assemblyzero, _gate, the tool, a sibling under tools/).
report["foreign"] = sorted(
    name
    for name in {name.split(".")[0] for name in loaded} - set(sys.stdlib_module_names)
    if not str(getattr(sys.modules.get(name), "__file__", None) or "").startswith(repo_root)
)
report["gate_file"] = sys.modules["_gate"].__file__
report["alert_file"] = sys.modules["assemblyzero.core.alert"].__file__
write_report()

if mode != "refuse":
    raise SystemExit(0)

sends = []


class RecordingSesClient:
    def send_email(self, **kwargs):
        sends.append(kwargs)
        return {"MessageId": "recorded-by-test"}


sys.modules["assemblyzero.core.alert"]._ses_client = RecordingSesClient
try:
    require_confirmation(sys.argv[5], sys.argv[6])
except SystemExit as exc:
    report["exit"] = exc.code
    report["sends"] = sends
    write_report()
    raise
report["exit"] = "returned"
write_report()
'''


def _run_child(tmp_path: Path, module_name: str, mode: str, stdin: str = "") -> tuple:
    home = tmp_path / "home"
    home.mkdir()
    program = tmp_path / "child_5022.py"
    program.write_text(CHILD, encoding="utf-8")
    report_path = tmp_path / "report.json"
    env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "AZ_OPERATOR_EMAIL_FROM": "gate-test@example.invalid",
    }
    result = subprocess.run(
        [
            str(SYSTEM_PYTHON), "-I", "-B", str(program), str(TOOLS_DIR),
            str(report_path), module_name, mode, OPERATION, TARGET,
        ],
        cwd=tmp_path, env=env, input=stdin, capture_output=True, text=True,
        timeout=60, check=False,
    )
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
    return result, report, home


def _assert_clean_stdlib_load(result, report) -> None:
    """The import worked, under the system interpreter, with stdlib alone."""
    assert "No module named" not in result.stderr, result.stderr
    assert report, f"the child wrote no report:\n{result.stderr}"
    assert report["executable"] == str(SYSTEM_PYTHON)
    if sys.prefix != sys.base_prefix:  # the suite itself runs in a venv
        venv_entries = [p for p in report["sys_path"] if p.startswith(sys.prefix)]
        assert venv_entries == [], venv_entries
    assert report["foreign"] == [], (
        f"non-stdlib modules on the import chain: {report['foreign']}"
    )
    assert Path(report["gate_file"]) == TOOLS_DIR / "_gate.py"
    assert Path(report["alert_file"]) == REPO_ROOT / "assemblyzero" / "core" / "alert.py"


@needs_system_python
def test_the_gate_imports_under_the_system_interpreter(tmp_path):
    """R1 and R3: the import exits 0 and loads stdlib and assemblyzero only."""
    result, report, _home = _run_child(tmp_path, "_gate", "import")

    assert result.returncode == 0, result.stderr
    _assert_clean_stdlib_load(result, report)


@needs_system_python
def test_a_refusal_exits_2_and_reaches_the_alert(tmp_path):
    """R2: a wrong phrase exits 2, and alert_operator ran every step."""
    result, report, home = _run_child(tmp_path, "_gate", "refuse", stdin="approve nothing\n")

    assert result.returncode == 2, result.stderr
    _assert_clean_stdlib_load(result, report)
    assert report["exit"] == 2
    for absent in ("Traceback", "ImportError", "NOT DELIVERED"):
        assert absent not in result.stderr, result.stderr
    assert "ERROR [ALERT] typed-confirmation gate refused" in result.stderr

    alerts = (home / ".assemblyzero" / "alerts.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(alerts) == 1
    record = json.loads(alerts[0])
    assert record["where"] == "tools/_gate.py:require_confirmation"
    assert record["what"] == f"typed-confirmation gate refused '{OPERATION}' on '{TARGET}'"

    assert len(report["sends"]) == 1
    assert report["sends"][0]["FromEmailAddress"] == "gate-test@example.invalid"

    gate_log = home / ".cache" / "classic-pat-tools" / "gate-refusals.jsonl"
    outcome = json.loads(gate_log.read_text(encoding="utf-8").splitlines()[-1])
    assert outcome["outcome"] == "refused"
    assert outcome["got"] == "approve nothing"


def test_every_name_the_core_package_exports_loads_from_its_module():
    """The lazy package still exports each name it did, as the same object."""
    import importlib

    from assemblyzero import core

    assert sorted(core.__all__) == sorted(core._EXPORTS)
    for name in core.__all__:
        home = importlib.import_module(core._EXPORTS[name])
        assert getattr(core, name) is getattr(home, name), name
    with pytest.raises(AttributeError):
        core.no_such_export_5022  # noqa: B018


@needs_system_python
@pytest.mark.parametrize(
    "tool",
    [
        "batch_deploy_hooks",
        "batch_cleanup_quality_hooks",
        "batch_cleanup_security_hooks",
        "speedrun_reset",
    ],
)
def test_each_tool_that_calls_the_gate_imports_under_the_system_interpreter(tmp_path, tool):
    """The tools that call require_confirmation load there too, with the gate."""
    result, report, _home = _run_child(tmp_path, tool, "import")

    assert result.returncode == 0, result.stderr
    _assert_clean_stdlib_load(result, report)
