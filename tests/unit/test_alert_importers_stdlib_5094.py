"""Every tool that imports the alert module is checked under the stdlib python (#5094).

#5022 made ``tools/_gate.py`` load under the system ``/usr/bin/python3`` and
tested that file and the four tools that call its gate. The other files under
``tools/`` that import ``assemblyzero.core.alert`` were not checked, so one
that the system interpreter runs could break the way ``_gate.py`` did with no
test seeing it.

This test covers the class, not a list:

* R1: the set of files is built at run time from the search the issue names,
  every file under ``tools/`` (recursively) that holds
  ``assemblyzero.core.alert`` or ``from assemblyzero.core import alert``. The
  test cross-checks its count against ``grep -rlF`` where grep exists. A new
  file that imports the alert module joins the set with no edit here.
* R2: each file is imported by a child of the real ``/usr/bin/python3 -I -B``
  (own HOME, PATH ``/usr/bin:/bin``, the repository and ``tools/`` first on
  ``sys.path``, no project virtual environment) without running it as
  ``__main__``. The child reports every module the import loaded; a loaded
  top-level module that is neither stdlib nor a file of this repository, or an
  import that stops on a missing module, makes that file non-clean. Where
  ``/usr/bin/python3`` is missing the test skips with a named reason.
* R3: ``POETRY_ONLY`` declares the tools that run only under the poetry
  environment, each with its reason. The test fails naming each non-clean file
  not on the list and each listed file that no longer exists.
* R4: every child has its own HOME and no SES client (``boto3`` is made
  unimportable in the child), and the real ``~/.assemblyzero/alerts.jsonl``
  is hashed before and after: line count, byte count and SHA-256 must match.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
SYSTEM_PYTHON = Path("/usr/bin/python3")

needs_system_python = pytest.mark.skipif(
    not SYSTEM_PYTHON.is_file(),
    reason=(
        "SKIPPED_NO_SYSTEM_PYTHON: /usr/bin/python3 does not exist on this host, "
        "so the stdlib-interpreter check of the alert importers (#5094) cannot run here"
    ),
)

NEEDLES = ("assemblyzero.core.alert", "from assemblyzero.core import alert")

# Tools that run only under the poetry environment: path relative to the
# repository, with the reason. Filled from this test's own first run.
_LANGGRAPH = "imports langgraph (a workflow graph), which only the poetry environment has"
_ORJSON = "imports orjson through the telemetry package, which only the poetry environment has"
_REQUESTS = "imports requests (urllib3), a third-party HTTP client the system interpreter lacks"
_CRYPTO = "imports cryptography, a third-party package the system interpreter lacks"

POETRY_ONLY: dict[str, str] = {
    **{f"tools/{name}": _LANGGRAPH for name in (
        "check_requirements.py", "check_requirements_form.py", "orchestrate.py",
        "prove_idle_timeout.py", "run_implementation_spec_workflow.py",
        "run_janitor_workflow.py", "speedrun_roll.py",
    )},
    **{f"tools/{name}": _ORJSON for name in (
        "backfill_telemetry.py", "collect-cross-project-metrics.py",
        "collect_cross_project_metrics.py", "github_protection_audit.py",
        "mine_quality_patterns.py", "run_audit.py", "run_implement_from_lld.py",
        "run_requirements_workflow.py", "run_scout_workflow.py",
    )},
    **{f"tools/{name}": _REQUESTS for name in (
        "_gh_retry.py", "audit_fleet_auto_merge_readiness.py",
        "audit_fleet_branch_protection.py", "audit_gitignore_drift.py",
        "backfill_canonical_labels.py", "enable_dependabot.py", "enable_wikis.py",
        "fix_branch_protections.py", "fix_gemini_ack.py",
        "fleet_delete_pr_sentinel.py", "fleet_set_delete_branch_on_merge.py",
        "fleet_set_permission_mode.py", "generate_dependabot_yml.py",
        "land_staged_workflow.py", "merge_sentinel_permissions_prs.py",
        "new_repo.py", "pat_smoke_test.py", "remediate_fleet_branch_protection.py",
        "require_status_check.py", "sentinel_migrate.py", "test_governance_system.py",
    )},
    "tools/cerberus_worker_key.py": _CRYPTO,
}

# Argv: tools dir, repo root, report path, module name.
CHILD = '''
import json
import sys

tools_dir, repo_root, report_path, module_name = sys.argv[1:5]
sys.path.insert(0, tools_dir)
sys.path.insert(0, repo_root)
sys.modules["boto3"] = None  # no SES client can be built (#5094 R4)
baseline = set(sys.modules)
__import__(module_name)
loaded = [name for name in sys.modules if name not in baseline]  # in load order
prefix = repo_root.rstrip("/") + "/"


def is_ours(module):
    where = [str(getattr(module, "__file__", None) or "")]
    where += [str(p) for p in getattr(module, "__path__", [])]
    return any(entry.startswith(prefix) for entry in where)


foreign = []
for name in loaded:
    top = name.split(".")[0]
    if top in sys.stdlib_module_names or top.startswith("_sysconfigdata"):
        continue  # _sysconfigdata_* is written by the interpreter's own sysconfig
    if is_ours(sys.modules[top]) or top in foreign:
        continue
    foreign.append(top)
with open(report_path, "w", encoding="utf-8") as handle:
    json.dump(
        {"foreign": foreign, "loaded": loaded, "sys_path": list(sys.path),
         "executable": sys.executable},
        handle,
    )
'''


def alert_importers() -> list[Path]:
    """The files the issue's search finds, built now from the tree."""
    found = []
    for path in sorted(TOOLS_DIR.rglob("*")):
        if "__pycache__" in path.parts or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # a binary file holds neither phrase as text
        if any(needle in text for needle in NEEDLES):
            found.append(path)
    return found


def module_name_of(path: Path) -> str:
    return ".".join(path.relative_to(TOOLS_DIR).with_suffix("").parts)


def _alert_log_fingerprint() -> tuple:
    log = Path.home() / ".assemblyzero" / "alerts.jsonl"
    if not log.is_file():
        return (None, None, None)
    data = log.read_bytes()
    return (data.count(b"\n"), len(data), hashlib.sha256(data).hexdigest())


def _check_one(work: Path, program: Path, path: Path) -> dict:
    """Import one file in a stdlib child; return its verdict."""
    rel = path.relative_to(REPO_ROOT).as_posix()
    if path.suffix != ".py":
        return {"file": rel, "clean": False, "why": "the file is not a python module"}
    name = module_name_of(path)
    home = work / "home" / name
    home.mkdir(parents=True)
    report_path = work / f"{name}.json"
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    result = subprocess.run(
        [str(SYSTEM_PYTHON), "-I", "-B", str(program), str(TOOLS_DIR),
         str(REPO_ROOT), str(report_path), name],
        cwd=work, env=env, input="", capture_output=True, text=True,
        timeout=120, check=False,
    )
    if result.returncode != 0 or not report_path.is_file():
        last = result.stderr.strip().splitlines()[-1:] or ["(no stderr)"]
        return {"file": rel, "clean": False, "why": f"import stopped: {last[0]}"}
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["executable"] == str(SYSTEM_PYTHON)
    assert [p for p in report["sys_path"] if ".venv" in p or "virtualenvs" in p] == []
    if report["foreign"]:
        return {"file": rel, "clean": False,
                "why": f"loads non-stdlib module {report['foreign'][0]}"}
    return {"file": rel, "clean": True, "why": "stdlib and repository files only"}


def test_the_set_is_built_from_the_search_not_a_list():
    """R1: the count equals the issue's search, and is not empty."""
    files = alert_importers()
    assert len(files) >= 109, "the search found fewer files than #5094 counted"
    assert TOOLS_DIR / "_gate.py" in files
    assert TOOLS_DIR / "verdict_analyzer" / "scanner.py" in files
    grep = shutil.which("grep")
    if grep is None:
        pytest.skip("SKIPPED_NO_GREP: grep is not on this host; the count cross-check needs it")
    out = subprocess.run(
        [grep, "-rlF", "-e", NEEDLES[0], "-e", NEEDLES[1], "tools"],
        cwd=REPO_ROOT, capture_output=True, text=True, check=False,
    )
    listed = [line for line in out.stdout.splitlines() if "__pycache__" not in line]
    assert len(files) == len(listed), (len(files), len(listed))


@needs_system_python
def test_every_alert_importer_loads_under_the_stdlib_interpreter(tmp_path):
    """R2, R3, R4."""
    before = _alert_log_fingerprint()
    program = tmp_path / "child_5094.py"
    program.write_text(CHILD, encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    files = alert_importers()

    with ThreadPoolExecutor(max_workers=8) as pool:
        verdicts = list(pool.map(lambda p: _check_one(work, program, p), files))

    assert _alert_log_fingerprint() == before, "the real alert log changed during the test"
    assert len(verdicts) == len(files)

    missing_declared = sorted(rel for rel in POETRY_ONLY if not (REPO_ROOT / rel).is_file())
    undeclared = [v for v in verdicts if not v["clean"] and v["file"] not in POETRY_ONLY]
    problems = [f"{v['file']}: {v['why']}" for v in undeclared]
    problems += [f"{rel}: declared poetry-only but the file no longer exists"
                 for rel in missing_declared]
    assert problems == [], "\n" + "\n".join(problems)
    for rel, reason in POETRY_ONLY.items():
        assert reason.strip(), f"{rel} is declared with no reason"
