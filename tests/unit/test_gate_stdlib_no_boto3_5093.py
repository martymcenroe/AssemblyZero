"""A refused tools/_gate.py confirmation exits 2 under the stdlib python (#5093).

Under the real ``/usr/bin/python3 -I -B`` ``boto3`` is absent, so the email
step of ``alert_operator`` fails and raises ``AlertDeliveryError``. The gate
must still end with the refusal code, with no traceback, while the failed
delivery stays loud on stderr and in the alerts log. No SES recorder is
installed in the child: it first proves ``boto3`` cannot be imported, and the
test skips with a named reason if it can, so no mail can leave the test.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
SYSTEM_PYTHON = Path("/usr/bin/python3")

CHILD = '''
import importlib.util
import sys

if importlib.util.find_spec("boto3") is not None:
    raise SystemExit(77)
sys.path.insert(0, sys.argv[1])
from _gate import require_confirmation

require_confirmation("rewrite-history", "example/repo")
'''


@pytest.mark.skipif(
    not SYSTEM_PYTHON.is_file(),
    reason="SKIPPED_NO_SYSTEM_PYTHON: /usr/bin/python3 does not exist on this host",
)
def test_refusal_without_boto3_exits_2_and_stays_loud(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    program = tmp_path / "child_5093.py"
    program.write_text(CHILD, encoding="utf-8")
    env = {
        "HOME": str(home),
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "AZ_OPERATOR_EMAIL_FROM": "gate-test@example.invalid",
    }
    result = subprocess.run(
        [str(SYSTEM_PYTHON), "-I", "-B", str(program), str(TOOLS_DIR)],
        cwd=tmp_path, env=env, input="approve nothing\n", capture_output=True,
        text=True, timeout=60, check=False,
    )
    if result.returncode == 77:
        pytest.skip(
            "SKIPPED_BOTO3_PRESENT: the system interpreter can import boto3, "
            "so this test could send real mail; the no-boto3 path cannot run here"
        )

    assert result.returncode == 2, result.stderr
    assert "Traceback" not in result.stderr, result.stderr
    assert "NOT DELIVERED" in result.stderr
    assert "boto3" in result.stderr

    alerts = (home / ".assemblyzero" / "alerts.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(alerts) == 1
    assert json.loads(alerts[0])["where"] == "tools/_gate.py:require_confirmation"
