"""Disk-based cache layer for cross-project metrics.

Issue #333: Cache API responses to minimize GitHub API calls.
"""

from __future__ import annotations

import logging
import os
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import orjson

from assemblyzero.core import alert as _alert
from assemblyzero.metrics.models import CacheEntry, RepoMetrics

logger = logging.getLogger(__name__)


def alert_operator(*args, **kwargs):
    return _alert.alert_operator(*args, **kwargs)


def _emit_error(message: str) -> None:
    logger.error("%s", message)
    print(f"ERROR: {message}", file=sys.stderr, flush=True)


def get_cache_path() -> Path:
    """Return ~/.assemblyzero/metrics_cache.json."""
    return Path.home() / ".assemblyzero" / "metrics_cache.json"


def _load_cache_file(cache_path: Path) -> dict[str, Any]:
    """Load and parse the cache file. Raises loudly if present but unreadable or corrupt."""
    if not cache_path.exists():
        return {}
    try:
        raw = cache_path.read_bytes()
        data = orjson.loads(raw)
    except orjson.JSONDecodeError as exc:
        msg = f"Failed to parse metrics cache file {cache_path}: {exc}"
        _emit_error(msg)
        raise ValueError(msg) from exc
    except OSError as exc:
        msg = f"Failed to read metrics cache file {cache_path}: {exc}"
        _emit_error(msg)
        raise
    if not isinstance(data, dict):
        msg = f"Metrics cache file {cache_path} is not a JSON object (got {type(data).__name__})"
        _emit_error(msg)
        raise TypeError(msg)
    return data


def _write_cache_file(cache_path: Path, data: dict[str, Any]) -> None:
    """Write cache data to disk with owner-only permissions."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    raw = orjson.dumps(data, option=orjson.OPT_INDENT_2)
    cache_path.write_bytes(raw)
    try:
        os.chmod(cache_path, stat.S_IRUSR | stat.S_IWUSR)  # 0o600
    except OSError as exc:
        msg = f"Could not restrict permissions (0o600) on metrics cache file {cache_path}: {exc}"
        _emit_error(msg)
        alert_operator(
            what="metrics cache permission hardening failed",
            where="assemblyzero.metrics.cache:_write_cache_file",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="raising OSError rather than leaving cache file with looser permissions",
        )
        raise


def load_cached_metrics(
    repo: str,
    cache_path: Path | None = None,
) -> RepoMetrics | None:
    """Load cached metrics for a repo if cache entry exists and is not expired.

    Returns None on cache miss or expiry; raises loudly on corrupt cache state.
    """
    path = cache_path or get_cache_path()
    cache_data = _load_cache_file(path)

    entry = cache_data.get(repo)
    if entry is None:
        logger.debug("Cache miss for %s: no entry", repo)
        return None

    expires_at_str = entry.get("expires_at", "")
    try:
        expires_at = datetime.fromisoformat(expires_at_str)
    except (ValueError, TypeError) as exc:
        msg = (
            f"Corrupt expires_at {expires_at_str!r} for repo '{repo}' "
            f"in metrics cache {path}: {exc}"
        )
        _emit_error(msg)
        raise ValueError(msg) from exc

    now = datetime.now(tz=UTC)
    if now >= expires_at:
        logger.debug("Cache miss for %s: expired at %s", repo, expires_at_str)
        return None

    logger.debug("Cache hit for %s", repo)
    return entry.get("metrics")


def save_cached_metrics(
    repo: str,
    metrics: RepoMetrics,
    ttl_minutes: int,
    cache_path: Path | None = None,
) -> None:
    """Save metrics to disk cache with TTL."""
    path = cache_path or get_cache_path()
    cache_data = _load_cache_file(path)

    now = datetime.now(tz=UTC)
    expires_at = now + timedelta(minutes=ttl_minutes)

    entry: CacheEntry = {
        "repo": repo,
        "metrics": metrics,
        "cached_at": now.isoformat(),
        "expires_at": expires_at.isoformat(),
    }
    cache_data[repo] = entry
    _write_cache_file(path, cache_data)
    logger.debug("Cached metrics for %s (expires %s)", repo, expires_at.isoformat())


def invalidate_cache(
    repo: str | None = None,
    cache_path: Path | None = None,
) -> None:
    """Invalidate cache for a specific repo, or all repos if repo is None."""
    path = cache_path or get_cache_path()

    if repo is None:
        # Invalidate all
        if path.exists():
            _write_cache_file(path, {})
            logger.debug("Invalidated all cache entries")
        return

    cache_data = _load_cache_file(path)
    if repo in cache_data:
        del cache_data[repo]
        _write_cache_file(path, cache_data)
        logger.debug("Invalidated cache for %s", repo)