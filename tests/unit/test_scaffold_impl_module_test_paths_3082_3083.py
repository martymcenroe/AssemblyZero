"""The scaffolder's test-file rule reads path segments, and the dead #335 generators are gone.

#3082: `_extract_impl_module` skipped any planned path holding the letters
"test", so `latest.py`, `contest.py`, `attestation.py` or anything under
`src/fastest/` was read as a test file. The red-phase import then named the
wrong module, or none at all. The same loose rule stood a third time in
`_is_test_path`, which `resolve_red_phase_imports` reads. The rule is now the
issue's: a file named `test_*` or `*_test.py`, or one under a `tests`
directory.

#3083: four functions from #335's scaffolder (`parse_lld_test_section`,
`infer_module_path`, `generate_test_code`, `_generate_assertion_from_expected`),
the helper only the last one called (`_underived_assertion`) and the two
TypedDicts they used had no caller. They are deleted; the test below fails if
one comes back.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from assemblyzero.workflows.testing.nodes.scaffold_tests import (
    _extract_impl_module,
    _is_test_path,
    generate_test_file_content,
    resolve_red_phase_imports,
)

# The nodes package re-exports a function named `scaffold_tests`, so the
# module is fetched by its full name.
SCAFFOLD_SOURCE = Path(
    importlib.import_module("assemblyzero.workflows.testing.nodes.scaffold_tests").__file__
)


# -----------------------------------------------------------------------------
# #3082: _extract_impl_module and the shared predicate
# -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "module"),
    [
        ("src/pkg/latest.py", "pkg.latest"),
        ("src/pkg/contest.py", "pkg.contest"),
        ("src/pkg/attestation.py", "pkg.attestation"),
    ],
)
def test_a_module_whose_name_holds_test_is_not_skipped(path, module):
    """(a) The letters "test" inside a module's name do not make it a test."""
    assert _extract_impl_module([{"path": path, "change_type": "Add"}]) == module


def test_b_a_directory_whose_name_holds_test_is_not_skipped():
    """(b) `src/fastest/` is not a tests directory."""
    plan = [{"path": "src/fastest/render.py", "change_type": "Add"}]
    assert _extract_impl_module(plan) == "fastest.render"


def test_c_the_real_test_file_is_skipped_and_the_real_module_is_chosen():
    """(c) A test file first in the plan, then the implementation module."""
    plan = [
        {"path": "tests/unit/test_x.py", "change_type": "Add"},
        {"path": "src/pkg/attestation.py", "change_type": "Add"},
    ]
    assert _extract_impl_module(plan) == "pkg.attestation"


def test_d_second_pass_reads_a_modify_file_under_a_testing_package():
    """(d) A Modify-only plan: the second pass applies the same rule."""
    plan = [
        {"path": "assemblyzero/workflows/testing/nodes/foo.py", "change_type": "Modify"},
    ]
    assert _extract_impl_module(plan) == "assemblyzero.workflows.testing.nodes.foo"


@pytest.mark.parametrize(
    "test_path",
    [
        "tests/test_parser.py",
        "tests/unit/test_foo.py",
        "src/pkg/foo_test.py",
        "tests\\unit\\test_foo.py",
    ],
)
def test_e_real_test_files_are_still_skipped(test_path):
    """(e) A real test file, in either change type and either slash, is skipped."""
    for change_type in ("Add", "Modify"):
        plan = [
            {"path": test_path, "change_type": change_type},
            {"path": "src/pkg/core.py", "change_type": change_type},
        ]
        assert _extract_impl_module(plan) == "pkg.core"
    assert _extract_impl_module([{"path": test_path, "change_type": "Add"}]) is None


def test_e_init_is_still_skipped_and_add_still_wins_over_modify():
    """(e) `__init__.py` is skipped; an Add file wins over an earlier Modify file."""
    assert _extract_impl_module(
        [{"path": "src/pkg/__init__.py", "change_type": "Add"}]
    ) is None
    plan = [
        {"path": "src/pkg/existing.py", "change_type": "Modify"},
        {"path": "src/pkg/__init__.py", "change_type": "Add"},
        {"path": "src/pkg/latest.py", "change_type": "Add"},
    ]
    assert _extract_impl_module(plan) == "pkg.latest"


@pytest.mark.parametrize(
    ("path", "is_test"),
    [
        # The four names the issue lists, and the directory case.
        ("src/pkg/latest.py", False),
        ("src/pkg/contest.py", False),
        ("src/pkg/attestation.py", False),
        ("src/fastest/render.py", False),
        # Other ordinary words that hold the letters.
        ("src/pkg/protest.py", False),
        ("src/pkg/testable.py", False),
        ("assemblyzero/workflows/testing/nodes/scaffold_tests.py", False),
        # Directories named `test` or `__tests__` are not `tests` (the issue's rule).
        ("src/test/helpers.py", False),
        ("src/__tests__/helpers.py", False),
        # Real test files.
        ("tests/test_parser.py", True),
        ("tests/unit/test_foo.py", True),
        ("test_foo.py", True),
        ("src/pkg/foo_test.py", True),
        ("tests/conftest.py", True),
        ("tests\\unit\\test_foo.py", True),
        ("TESTS/Unit/Helpers.py", True),
        ("src/pkg/Test_Upper.py", True),
    ],
)
def test_f_is_test_path_reads_names_and_segments(path, is_test):
    """(f) The predicate itself, both kinds."""
    assert _is_test_path(path) is is_test


def test_g_generated_suite_carries_the_red_phase_import_for_attestation():
    """(g) The quiet failure: no red-phase import when the only module was skipped."""
    plan = [
        {"path": "tests/unit/test_attestation.py", "change_type": "Add"},
        {"path": "src/pkg/attestation.py", "change_type": "Add"},
    ]
    content = generate_test_file_content([], "attestation", 3082, plan)
    assert "from pkg.attestation import *  # noqa: F401, F403" in content.splitlines()


def test_h_resolve_red_phase_imports_imports_from_latest_not_a_copied_helper():
    """(h) A name defined in `latest.py` is imported from it, not copied as a test helper."""
    plan = [
        {"path": "src/pkg/latest.py", "change_type": "Add"},
        {"path": "tests/unit/test_latest.py", "change_type": "Add"},
    ]
    plan_code = {
        "src/pkg/latest.py": "def latest_reading(values):\n    return values[-1]\n",
        "tests/unit/test_latest.py": (
            "from pkg.latest import latest_reading\n\n"
            "def make_values():\n    return [1, 2, 3]\n"
        ),
    }
    import_lines, helper_lines = resolve_red_phase_imports(
        ["latest_reading", "make_values"], plan_code, plan
    )
    assert import_lines == ["from pkg.latest import latest_reading  # noqa: F401"]
    helper_text = "\n".join(helper_lines)
    assert "def make_values():" in helper_text
    assert "def latest_reading" not in helper_text


# -----------------------------------------------------------------------------
# #3083: the dead #335 generators are gone
# -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "definition",
    [
        "def parse_lld_test_section",
        "def infer_module_path",
        "def generate_test_code",
        "def _generate_assertion_from_expected",
        "def _underived_assertion",
        "class ParsedLLDTests",
        "class ParsedTestScenario",
    ],
)
def test_i_dead_generator_is_not_defined(definition):
    """(i) Fails fast if a dead generator, or a copy of one, is added back."""
    assert definition not in SCAFFOLD_SOURCE.read_text(encoding="utf-8")


def test_ii_the_scaffolder_holds_no_assert_true():
    """(ii) Nothing in the scaffolder emits, or names, a test that can never fail."""
    assert "assert True" not in SCAFFOLD_SOURCE.read_text(encoding="utf-8")
