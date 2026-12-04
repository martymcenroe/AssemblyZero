"""align_spec_twins decides an import is present from what it binds (#3043).

It used to ask whether the import's text equalled any line of the plan file:
a docstring or string line `import os` suppressed a needed import, and a
multi-line import could never equal one line, so it was added again on every
iteration that aligned a twin. It now compares the names each import binds,
read from the parsed plan file's module-level imports (guarded ones too):

- `import a.b` binds `a`; `import a as b` binds `b`;
- `from x import a` binds `a`; `from x import a as b` binds `b`; a relative
  `from . import m` binds `m`;
- `from x import *` binds nothing nameable: it is added unless the plan file
  has a star import from the same module at the same level;
- `from __future__` is never copied: it binds nothing a copied body resolves,
  and after the plan file's imports it does not compile.

Every case aligns a drifted twin (`test_req_1`) so the import step runs.
"""

from __future__ import annotations

import ast

from assemblyzero.workflows.testing.nodes.implementation.keep_passing_tests import (
    align_spec_twins,
)

TWIN_SPEC = "\n\ndef test_req_1():\n    assert 1\n"
TWIN_PLAN = "\n\ndef test_req_1():\n    assert 0\n"


def _align(plan_head: str, spec_head: str):
    aligned = align_spec_twins(plan_head + TWIN_PLAN, spec_head + TWIN_SPEC)
    assert aligned.aligned == ["test_req_1"]
    compile(aligned.source, "plan.py", "exec")
    return aligned


def _bound_imports(source: str) -> list[str]:
    return [
        ast.unparse(node) for node in ast.parse(source).body
        if isinstance(node, (ast.Import, ast.ImportFrom))
    ]


class TestAStringLineDoesNotSuppressAnImport:
    def test_a_docstring_line_import_os_does_not_count(self):
        plan = '"""Plan file.\n\nimport os\n"""\nimport pytest\n'

        aligned = _align(plan, "import os\n")

        assert aligned.imports_added == ["import os"]
        assert "import os" in _bound_imports(aligned.source)

    def test_a_string_constant_line_does_not_count(self):
        plan = 'import pytest\n\nUSAGE = """\nimport os\n"""\n'

        aligned = _align(plan, "import os\n")

        assert aligned.imports_added == ["import os"]

    def test_a_comment_does_not_count(self):
        aligned = _align("import pytest\n# import os\n", "import os\n")

        assert aligned.imports_added == ["import os"]


MULTI = "from collector import (\n    a,\n    b,\n)\n"


class TestAMultiLineImportIsAddedOnce:
    def test_one_already_in_the_plan_is_not_added(self):
        aligned = _align(MULTI, MULTI)

        assert aligned.imports_added == []
        assert aligned.source.count("from collector import (") == 1

    def test_a_second_drift_and_alignment_adds_nothing_more(self):
        once = _align("import pytest\n", MULTI)
        assert once.imports_added == [MULTI.rstrip("\n")]

        again = align_spec_twins(once.source.replace("assert 1", "assert 0"), MULTI + TWIN_SPEC)

        assert again.aligned == ["test_req_1"]
        assert again.imports_added == []
        assert again.source.count("from collector import (") == 1


class TestTheBoundNameDecides:
    def test_import_a_dotted_module_binds_its_first_part(self):
        aligned = _align("import os\n", "import os.path\n")

        assert aligned.imports_added == []

    def test_the_same_alias_is_present(self):
        assert _align("import numpy as np\n", "import numpy as np\n").imports_added == []

    def test_another_alias_is_not(self):
        aligned = _align("import numpy as xp\n", "import numpy as np\n")

        assert aligned.imports_added == ["import numpy as np"]

    def test_from_import_binds_the_name_not_the_module(self):
        assert _align("from gauge import Thresholds\n", "from collector import Thresholds\n") \
            .imports_added == []
        assert _align("import collector\n", "from collector import Thresholds\n") \
            .imports_added == ["from collector import Thresholds"]

    def test_from_import_as_binds_the_alias(self):
        aligned = _align("from collector import Thresholds\n", "from collector import Thresholds as T\n")

        assert aligned.imports_added == ["from collector import Thresholds as T"]

    def test_an_import_under_a_guard_in_the_plan_counts(self):
        plan = "import sys\n\nif sys.platform == 'win32':\n    import ctypes\n"

        assert _align(plan, "import ctypes\n").imports_added == []

    def test_one_missing_name_of_several_adds_the_import(self):
        aligned = _align("from collector import a\n", "from collector import a, b\n")

        assert aligned.imports_added == ["from collector import a, b"]


class TestRelativeFutureAndStarImports:
    def test_a_relative_import_binds_its_name(self):
        assert _align("from . import m\n", "from . import m\n").imports_added == []
        assert _align("import pytest\n", "from .m import f\n").imports_added == ["from .m import f"]

    def test_a_future_import_is_never_copied(self):
        both = "from __future__ import annotations\n"

        assert _align(both + "import pytest\n", both).imports_added == []
        assert _align("import pytest\n", both).imports_added == []

    def test_a_star_import_from_the_same_module_is_present(self):
        assert _align("from collector import *\n", "from collector import *\n").imports_added == []

    def test_a_star_import_from_another_module_or_level_is_not(self):
        assert _align("from gauge import *\n", "from collector import *\n").imports_added == [
            "from collector import *",
        ]
        assert _align("from .collector import *\n", "from collector import *\n").imports_added == [
            "from collector import *",
        ]
