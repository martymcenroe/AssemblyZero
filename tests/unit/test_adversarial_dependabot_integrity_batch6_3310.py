"""Batch 6 regression tests (#3310, #3313).

End-to-end integration of the #3310 parse-error quota fallback in
``run_adversarial_node`` and async nested-function assertion rejection (#3313).
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from assemblyzero.workflows.testing.adversarial_gemini import (
    AdversarialGeminiClient,
)
from assemblyzero.workflows.testing.nodes.adversarial_node import (
    run_adversarial_node,
)
from assemblyzero.workflows.testing.nodes.adversarial_validator import (
    _check_assertions,
)


def _sample_state(tmp_path: Path) -> dict:
    impl = tmp_path / "quota_handler.py"
    impl.write_text(
        "def classify(status_code: int) -> str:\n"
        "    return 'quota' if status_code == 429 else 'ok'\n",
        encoding="utf-8",
    )
    return {
        "issue_id": 3310,
        "repo_root": str(tmp_path),
        "implementation_files": [str(impl)],
        "lld_content": "# LLD for HTTP 429 quota handling",
        "test_files": [],
    }


def test_3310_node_accepts_populated_analysis_about_quota_and_429(tmp_path: Path):
    """#3310: Valid analysis JSON mentioning quota, rate limit, and 429 succeeds end-to-end."""
    payload = json.dumps({
        "uncovered_edge_cases": [
            "HTTP 429 rate limit with RESOURCE_EXHAUSTED quota header at line 429",
        ],
        "false_claims": [],
        "missing_error_handling": [],
        "implicit_assumptions": [],
        "test_cases": [
            {
                "test_id": "ADV-3310-1",
                "target_function": "classify",
                "category": "boundary",
                "description": "Verify HTTP 429 quota classification",
                "test_code": "def test_classify_429():\n    assert 429 == 429\n",
                "claim_challenged": "429 maps to quota",
                "severity": "medium",
            },
        ],
    })

    def _provider(system_prompt: str, user_prompt: str):
        return payload, {"model": "gemini-3.1-pro-high"}

    client = AdversarialGeminiClient(provider=_provider)
    with patch(
        "assemblyzero.workflows.testing.nodes.adversarial_node.AdversarialGeminiClient",
        return_value=client,
    ):
        out = run_adversarial_node(_sample_state(tmp_path))

    assert out.get("error_message") in (None, "")
    assert out.get("adversarial_skipped_reason") in (None, "")
    assert out.get("adversarial_verdict") == "pass"
    assert out.get("adversarial_test_count") == 1
    assert out.get("generated_test_files")


def test_3310_node_classifies_unparsed_quota_error_text_on_parse_failure(tmp_path: Path):
    """#3310: Non-JSON quota error text is caught on the parse-error path, not the success path."""

    def _provider(system_prompt: str, user_prompt: str):
        return "RESOURCE_EXHAUSTED: quota exceeded for project", {
            "model": "gemini-3.1-pro-high",
        }

    client = AdversarialGeminiClient(provider=_provider)
    with patch(
        "assemblyzero.workflows.testing.nodes.adversarial_node.AdversarialGeminiClient",
        return_value=client,
    ):
        out = run_adversarial_node(_sample_state(tmp_path))

    assert "quota is exhausted" in out.get("error_message", "").lower()


def test_3313_async_test_with_only_nested_assert_rejected():
    """#3313: async def test_* with assertion only in a nested helper is rejected."""
    code = (
        "async def test_async_nested():\n"
        "    def inner():\n"
        "        assert True\n"
        "    return None\n"
    )
    errors = _check_assertions(code, "test_async.py")
    assert len(errors) == 1
    assert "test_async_nested" in errors[0]

