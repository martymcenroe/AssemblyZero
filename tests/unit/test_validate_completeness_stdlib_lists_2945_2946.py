"""The spec completeness check derives its stdlib lists (#2945, #2946).

#2946: ``check_import_targets_exist`` skipped a stdlib import only when its top
level sat in a hand-typed 66-name list, ``_KNOWN_STDLIB_TOPS``, while the same
file already held the interpreter's full list as ``_STDLIB_MODULE_NAMES``. A
stdlib module the hand list missed (``ctypes``, ``tkinter``) went to the
subprocess probe of the target environment. The verdict did not change -- the
probe finds a stdlib module -- only the probe ran for nothing. The one list now
skips a module only when the target repo does not own a package of that name.

#2945: ``_API_SYMBOL_ALLOWLIST`` was a hand-typed literal of stdlib method names,
and a name it missed (``Thread.is_alive``, #2876) was reported as a hallucinated
API on correct code. It is now derived with ``dir()`` over the stdlib classes
and modules its old headings named.
"""

from __future__ import annotations

import ast
import importlib
import sys
from pathlib import Path

# The package re-exports a node FUNCTION named `validate_completeness`, which
# shadows the submodule on `from ... nodes import validate_completeness`.
vc = importlib.import_module(
    "assemblyzero.workflows.implementation_spec.nodes.validate_completeness"
)

# The 66 names of the hand-typed `_KNOWN_STDLIB_TOPS` at origin/main 4f8ca334
# (validate_completeness.py 5410-5421), copied whole.
OLD_KNOWN_STDLIB_TOPS = frozenset({
    "abc", "argparse", "ast", "asyncio", "base64", "builtins", "collections",
    "contextlib", "copy", "csv", "dataclasses", "datetime", "decimal",
    "difflib", "email", "enum", "functools", "glob", "gzip", "hashlib",
    "hmac", "html", "http", "importlib", "inspect", "io", "itertools",
    "json", "logging", "math", "mimetypes", "multiprocessing", "operator",
    "os", "pathlib", "pickle", "platform", "pprint", "queue", "random",
    "re", "secrets", "shlex", "shutil", "signal", "socket", "sqlite3",
    "string", "struct", "subprocess", "sys", "tempfile", "textwrap",
    "threading", "time", "timeit", "tomllib", "traceback", "types",
    "typing", "unittest", "urllib", "uuid", "warnings", "xml", "zipfile",
})

# Every name of the hand-typed `_API_SYMBOL_ALLOWLIST` literal at origin/main
# 4f8ca334 (validate_completeness.py 4971-5041), copied whole: the proof that
# the derivation lost nothing.
OLD_API_SYMBOL_ALLOWLIST = frozenset({
    "__init__", "__repr__", "__str__", "__eq__", "__lt__", "__le__",
    "__gt__", "__ge__", "__ne__", "__hash__", "__bool__", "__len__",
    "__iter__", "__next__", "__contains__", "__getitem__", "__setitem__",
    "__delitem__", "__enter__", "__exit__", "__call__", "__class__",
    "__dict__", "__doc__", "__module__", "__slots__", "__annotations__",
    "__new__",
    "get", "items", "keys", "values", "update", "pop", "setdefault",
    "copy", "clear", "fromkeys",
    "append", "extend", "insert", "remove", "reverse", "sort", "count",
    "is_alive",
    "strip", "lstrip", "rstrip", "split", "rsplit", "splitlines",
    "join", "replace", "startswith", "endswith", "upper", "lower",
    "title", "capitalize", "format", "encode", "decode", "find",
    "rfind", "rindex", "partition", "rpartition", "zfill",
    "center", "ljust", "rjust",
    "add", "discard", "difference", "intersection", "union",
    "issubset", "issuperset",
    "hex", "fromhex",
    "read_text", "write_text", "read_bytes", "write_bytes", "mkdir",
    "exists", "is_file", "is_dir", "glob", "rglob", "unlink", "rename",
    "stat", "open", "parent", "name", "stem", "suffix", "relative_to",
    "resolve",
    "loads", "dumps", "load", "dump",
    "info", "debug", "warning", "error", "exception", "critical",
    "getLogger",
    "close", "flush", "read", "write", "seek", "tell", "readline",
    "readlines", "writelines",
    "run", "check_output", "check_call", "Popen", "communicate",
    "getenv",
    "field", "fields", "asdict", "astuple",
    "deque", "OrderedDict", "defaultdict", "Counter",
    "chain", "product", "combinations", "permutations", "partial",
    "reduce", "wraps",
    "now", "utcnow", "strftime", "strptime", "isoformat",
    "match", "search", "findall", "finditer", "sub", "subn", "compile",
    "fullmatch", "group", "groups", "groupdict", "start", "end", "span",
    "value",
    "contextmanager",
    "uuid4", "UUID",
    "sha256", "md5", "hexdigest", "digest",
    "gather", "sleep", "create_task", "ensure_future", "get_event_loop",
    "run_until_complete",
    "Thread", "Lock", "Event", "set", "wait",
    "assert_called", "assert_called_once", "assert_called_with",
    "assert_any_call", "call_count", "called",
})

TARGET_SYMBOLS = ["Worker", "start_worker"]


def _fence(*lines: str) -> str:
    body = "\n".join(lines)
    return f"# Spec\n\n```python\n{body}\n```\n"


def _repo_with_package(root: Path, package: str) -> Path:
    pkg = root / package
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    return root


def _allowed(method: str) -> bool:
    """What the two callers in `_flag_calls` test, word for word."""
    return method in vc._API_SYMBOL_ALLOWLIST or method in vc._BUILTIN_TYPE_METHODS


class TestOneStdlibModuleList2946:
    def test_the_hand_typed_list_is_gone(self):
        assert not hasattr(vc, "_KNOWN_STDLIB_TOPS")

    def test_every_old_hand_typed_name_is_in_the_interpreters_list(self):
        """The derived set is a superset of the old one: nothing the old list
        skipped stops being recognised as stdlib."""
        missing = sorted(OLD_KNOWN_STDLIB_TOPS - frozenset(sys.stdlib_module_names))
        assert len(OLD_KNOWN_STDLIB_TOPS) == 66
        assert missing == []

    def _run_recording_probe(self, monkeypatch, tmp_path, spec):
        """Run the check with `_probe_target_env` wrapped in a spy that
        records each call and then calls the real probe through."""
        calls: list[list[str]] = []
        real_probe = vc._probe_target_env

        def recording_probe(repo_root, tops):
            calls.append(list(tops))
            return real_probe(repo_root, tops)

        monkeypatch.setattr(vc, "_probe_target_env", recording_probe)
        repo = _repo_with_package(tmp_path, "myproj")
        result = vc.check_import_targets_exist(spec, [], str(repo))
        return result, calls

    def test_ctypes_skips_the_target_env_probe(self, monkeypatch, tmp_path):
        """`ctypes` was not in the hand list, so `ctypes.wintypes` went to the
        third-party probe of the target environment. The check's verdict does
        not change (the probe finds a stdlib module); only the probe does."""
        result, calls = self._run_recording_probe(
            monkeypatch, tmp_path, _fence("from ctypes.wintypes import DWORD")
        )
        assert calls == []
        assert result["passed"] is True

    def test_tkinter_skips_the_target_env_probe(self, monkeypatch, tmp_path):
        """Same as `ctypes`: the verdict does not change, only the probe."""
        result, calls = self._run_recording_probe(
            monkeypatch, tmp_path, _fence("from tkinter.ttk import Frame")
        )
        assert calls == []
        assert result["passed"] is True

    def test_a_repo_package_named_like_a_stdlib_module_is_judged(self, tmp_path):
        """The repo owns `queue/`: its import is judged against the checkout
        and a missing module is reported, not skipped as stdlib."""
        repo = _repo_with_package(tmp_path, "queue")
        spec = _fence("from queue.missing_module import X")

        result = vc.check_import_targets_exist(spec, [], str(repo))

        assert result["passed"] is False
        assert "queue.missing_module" in result["details"]


class TestTheApiAllowlistIsDerived2945:
    def test_is_alive_is_allowed_with_no_hand_typed_entry(self):
        source = Path(vc.__file__).read_text(encoding="utf-8")
        typed = [
            node.lineno
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and node.value == "is_alive"
        ]
        assert typed == [], f"`is_alive` is typed at line(s) {typed}"
        assert "is_alive" in vc._API_SYMBOL_ALLOWLIST

    def test_every_name_of_the_old_literal_is_still_allowed(self):
        assert len(OLD_API_SYMBOL_ALLOWLIST) == 186
        lost = sorted(n for n in OLD_API_SYMBOL_ALLOWLIST if not _allowed(n))
        assert lost == []

    def test_stdlib_methods_the_old_literal_missed_are_allowed(self):
        for method in ("is_symlink", "setLevel", "timestamp"):
            assert method not in OLD_API_SYMBOL_ALLOWLIST
            assert method not in vc._BUILTIN_TYPE_METHODS
            assert method in vc._API_SYMBOL_ALLOWLIST, method

    def test_a_missed_stdlib_method_on_a_parameter_passes_the_check(self):
        spec = _fence(
            "def report(path, log, stamp):",
            "    if path.is_symlink():",
            "        log.setLevel(10)",
            "    return stamp.timestamp()",
        )
        result = vc.check_api_symbols_exist(spec, TARGET_SYMBOLS)
        assert result["passed"] is True, result["details"]

    def test_is_alive_passes_the_check_end_to_end(self):
        """The #2876 shapes: a local Thread and a bare parameter, which the
        checker cannot resolve to a class and judges by the allowlist."""
        spec = _fence(
            "def test_thread_stops():",
            "    t = threading.Thread(target=lambda: None)",
            "    t.start()",
            "    t.join()",
            "    assert not t.is_alive()",
            "",
            "def stop(worker):",
            "    return worker.is_alive()",
        )
        result = vc.check_api_symbols_exist(spec, TARGET_SYMBOLS)
        assert result["passed"] is True, result["details"]

    def test_a_hallucinated_method_is_still_flagged(self):
        """#1527's founding true positive survives the wider allowlist."""
        spec = _fence("def f(win):", "    win.model_dump()")
        result = vc.check_api_symbols_exist(spec, TARGET_SYMBOLS)
        assert result["passed"] is False
        assert "model_dump" in result["details"]
