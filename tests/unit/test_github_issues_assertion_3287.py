"""`test_fetch_public_repo_issues` fails on an empty fetch (#3287).

The integration test used to wrap its key assertions in `if issues:`, so a
fetch that returned `[]` -- a wrong `since`, an ignored `state`, a swallowed
error -- passed. Here the test function itself is called with a stand-in
client that returns a fixed list, so no request reaches GitHub, and the empty
case must fail it.
"""

import pytest

# The module, not the class: a `Test*` name here would be collected again.
from tests.integration import test_github_metrics_integration as metrics_tests


class _FixedIssues:
    """Answers `fetch_issues` with a fixed list and records what it was asked."""

    def __init__(self, issues: list) -> None:
        self.issues = issues
        self.asked: list = []

    def fetch_issues(self, repo: str, since: str, state: str) -> list:
        self.asked.append((repo, since, state))
        return self.issues


def _run(issues: list) -> _FixedIssues:
    client = _FixedIssues(issues)
    metrics_tests.TestGitHubIntegration().test_fetch_public_repo_issues(client)
    return client


def test_an_empty_fetch_fails_the_test() -> None:
    with pytest.raises(AssertionError, match="should return issues"):
        _run([])


def test_an_issue_missing_its_number_fails_the_test() -> None:
    with pytest.raises(AssertionError):
        _run([{"title": "t", "state": "open"}])


def test_a_well_formed_fetch_passes_and_asks_for_every_state() -> None:
    client = _run([{"number": 1, "title": "t", "state": "closed"}])
    assert client.asked == [("octocat/Hello-World", "2020-01-01T00:00:00Z", "all")]
