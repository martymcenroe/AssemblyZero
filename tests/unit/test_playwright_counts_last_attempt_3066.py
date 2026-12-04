"""A Playwright test is counted once, by its last attempt (#3066).

Playwright writes one `results` entry per attempt, so with `retries` set a
test that fails twice and passes on the third attempt carries three entries.
`_count_suite` counted every entry: one test became three, the suite read
failures it did not have, and `total` inflated with them. A test's outcome is
its final attempt, which is what `retries` means.

An empty `results` array (the test was recorded and never attempted) is one
error, surfaced through the `errors` count, never silently nothing.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.workflows.testing.framework_detector import TestFramework
from assemblyzero.workflows.testing.runner_registry import get_framework_config
from assemblyzero.workflows.testing.runners.playwright_runner import PlaywrightRunner


@pytest.fixture
def runner(tmp_path):
    """The construction `test_playwright_runner.py` uses, under tmp_path."""
    with patch("shutil.which", return_value="/usr/bin/npx"):
        config = get_framework_config(TestFramework.PLAYWRIGHT)
        return PlaywrightRunner(config, project_root=str(tmp_path))


def _test(*statuses: str) -> dict:
    """One Playwright test whose attempts ended with these statuses, in order."""
    return {"results": [{"status": s} for s in statuses]}


def _report(*tests: dict, nested: list | None = None) -> str:
    suite = {
        "title": "Suite",
        "specs": [{"title": f"t{i}", "tests": [t]} for i, t in enumerate(tests)],
        "suites": nested or [],
    }
    return json.dumps({"config": {}, "suites": [suite]})


class TestTheLastAttemptIsTheOutcome:
    def test_failed_failed_passed_is_one_pass(self, runner):
        result = runner.parse_results(_report(_test("failed", "failed", "passed")), exit_code=1)
        assert (result["passed"], result["failed"], result["total"]) == (1, 0, 1)

    def test_a_repeat_pass_is_one_pass(self, runner):
        result = runner.parse_results(_report(_test("passed", "passed")), exit_code=1)
        assert (result["passed"], result["total"]) == (1, 1)

    def test_a_pass_then_a_failure_is_a_failure(self, runner):
        result = runner.parse_results(_report(_test("passed", "passed", "failed")), exit_code=1)
        assert (result["passed"], result["failed"], result["total"]) == (0, 1, 1)

    def test_a_ten_test_suite_with_three_retried_tests_is_ten(self, runner):
        tests = [_test("passed") for _ in range(7)] + [
            _test("failed", "failed", "passed") for _ in range(3)
        ]
        result = runner.parse_results(_report(*tests), exit_code=1)
        assert result["total"] == 10
        assert (result["passed"], result["failed"]) == (10, 0)

    def test_nested_suites_count_a_retried_test_once(self, runner):
        inner = {
            "title": "Inner",
            "specs": [{"title": "deep", "tests": [_test("failed", "passed")]}],
            "suites": [],
        }
        middle = {"title": "Middle", "specs": [], "suites": [inner]}
        result = runner.parse_results(_report(_test("passed"), nested=[middle]), exit_code=1)
        assert (result["passed"], result["failed"], result["total"]) == (2, 0, 2)


class TestTheOddCases:
    def test_an_empty_results_array_is_one_error(self, runner):
        result = runner.parse_results(_report({"results": []}), exit_code=1)
        assert (result["errors"], result["total"]) == (1, 1)

    def test_a_final_timeout_is_an_error(self, runner):
        result = runner.parse_results(_report(_test("passed", "timedOut")), exit_code=1)
        assert (result["errors"], result["passed"], result["total"]) == (1, 0, 1)

    def test_an_unknown_final_status_is_an_error(self, runner):
        result = runner.parse_results(_report(_test("interrupted")), exit_code=1)
        assert (result["errors"], result["total"]) == (1, 1)


def test_the_fixture_report_still_reads_as_before(runner):
    """The fixture has one attempt per test: 2 passed, 1 failed, 1 skipped."""
    fixture = Path(__file__).parent.parent / "fixtures" / "playwright_json_report.json"
    result = runner.parse_results(fixture.read_text(encoding="utf-8"), exit_code=1)
    assert (result["passed"], result["failed"], result["skipped"], result["total"]) == (2, 1, 1, 4)
