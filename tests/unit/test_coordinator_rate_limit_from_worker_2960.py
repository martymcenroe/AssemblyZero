"""Issue #2960: the worker's outcome decides whether a credential cools down.

``ParallelCoordinator._execute_item`` read ``ASSEMBLYZERO_SIMULATE_429`` from
the environment to decide rate-limiting and never looked at what the worker
raised: a real 429 returned the key straight to the pool, and the variable
left set cooled every key after every task.

These tests use a real ``CredentialCoordinator`` with made-up keys and real
worker functions; ``alert_operator`` is replaced with a recorder so the failure
path sends nothing.
"""

from __future__ import annotations

import time

import pytest

from assemblyzero.core.errors import APIError, RateLimitError
from assemblyzero.workflows.parallel import coordinator as parallel_coord
from assemblyzero.workflows.parallel.coordinator import ParallelCoordinator
from assemblyzero.workflows.parallel.credential_coordinator import CredentialCoordinator

FAKE_KEY = "fakekey-2960-made-up"


@pytest.fixture
def alerts(monkeypatch):
    calls: list[dict] = []

    def record(**kwargs):
        calls.append(kwargs)
        return kwargs

    monkeypatch.setattr(parallel_coord, "alert_operator", record)
    return calls


def _run_one(worker) -> tuple[CredentialCoordinator, object, list]:
    pool = CredentialCoordinator([FAKE_KEY])
    coordinator = ParallelCoordinator(max_workers=1, credential_coordinator=pool)
    stats, results = coordinator.execute_parallel(["item-1"], worker, lambda item: item)
    return pool, stats, results


def test_worker_rate_limit_error_cools_the_credential(alerts):
    """R1: a RateLimitError from the worker puts the key into cooldown."""

    def worker(item, credential):
        raise RateLimitError("429 Too Many Requests", provider="gemini")

    before = time.time()
    pool, stats, _results = _run_one(worker)

    assert stats.failed == 1
    assert FAKE_KEY in pool._cooldowns
    assert FAKE_KEY not in pool._available
    expected = parallel_coord.DEFAULT_RATE_LIMIT_BACKOFF_SECONDS
    assert pool._cooldowns[FAKE_KEY] >= before + expected
    assert pool.acquire(timeout=0.2) is None
    assert len(alerts) == 1


def test_retry_after_from_the_worker_sets_the_backoff(alerts):
    """R1: the error's own retry_after is the cooldown length."""

    def worker(item, credential):
        raise RateLimitError("slow down", provider="gemini", retry_after=7.0)

    before = time.time()
    pool, _stats, _results = _run_one(worker)
    after = time.time()

    expiry = pool._cooldowns[FAKE_KEY]
    assert before + 7.0 <= expiry <= after + 7.0


def test_untyped_worker_error_carrying_a_429_is_classified(alerts):
    """R1: an untyped error whose text reports a 429 is read like agy's failure text."""

    def worker(item, credential):
        raise RuntimeError("agy exited 1: 429 RESOURCE_EXHAUSTED")

    pool, _stats, _results = _run_one(worker)

    assert FAKE_KEY in pool._cooldowns


def test_api_error_with_status_429_is_a_rate_limit(alerts):
    """R1: an APIError carrying status 429 counts, whatever its subclass."""

    def worker(item, credential):
        raise APIError("too many", status_code=429, retryable=True)

    pool, _stats, _results = _run_one(worker)

    assert FAKE_KEY in pool._cooldowns


def test_other_worker_failure_returns_the_credential(alerts):
    """R1: a failure that is not a rate limit returns the key to the pool."""

    def worker(item, credential):
        raise ValueError("bad input in item")

    pool, stats, _results = _run_one(worker)

    assert stats.failed == 1
    assert FAKE_KEY not in pool._cooldowns
    assert FAKE_KEY in pool._available


def test_simulation_variable_no_longer_cools_a_successful_task(monkeypatch, alerts):
    """R2: ASSEMBLYZERO_SIMULATE_429 in the environment changes nothing."""
    monkeypatch.setenv("ASSEMBLYZERO_SIMULATE_429", "true")

    def worker(item, credential):
        return None

    pool, stats, _results = _run_one(worker)

    assert stats.success_count == 1
    assert FAKE_KEY not in pool._cooldowns
    assert FAKE_KEY in pool._available
    assert pool.acquire(timeout=0.2) == FAKE_KEY
    assert alerts == []
