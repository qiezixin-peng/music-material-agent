from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from typing import Any
from uuid import uuid4

from .adapters.platform_links import identify_music_url
from .adapters.scrapling_evidence import safe_url_for_trace
from .url_collection import collect_music_url
from .util import canonical_json
from .url_safety import safe_error, sanitize_returned_urls


_CACHE_SCHEMA = 2
_BATCH_FINGERPRINT_VERSION = 1
_SUCCESSFUL_STATUSES = frozenset({"OK", "DELISTED_OR_UNAVAILABLE"})
_FAILURE_STATUSES = frozenset({"SEARCH_UNAVAILABLE", "AUTH_REQUIRED", "RATE_LIMITED"})


class MusicUrlCache:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS url_cache (
                    cache_key TEXT PRIMARY KEY,
                    schema_version INTEGER NOT NULL,
                    stored_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    payload_json TEXT NOT NULL
                )"""
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=30)

    def get(self, key: str, *, now: float | None = None) -> dict[str, Any] | None:
        timestamp = time.time() if now is None else now
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload_json FROM url_cache WHERE cache_key=? AND schema_version=? AND expires_at>?",
                (key, _CACHE_SCHEMA, timestamp),
            ).fetchone()
        if not row:
            return None
        try:
            value = json.loads(row[0])
        except (json.JSONDecodeError, TypeError):
            return None
        return value if isinstance(value, dict) else None

    def put(self, key: str, value: dict[str, Any], *, ttl_s: int) -> None:
        value = sanitize_returned_urls(value)
        now = time.time()
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO url_cache(cache_key,schema_version,stored_at,expires_at,payload_json)
                   VALUES(?,?,?,?,?)
                   ON CONFLICT(cache_key) DO UPDATE SET
                     schema_version=excluded.schema_version,
                     stored_at=excluded.stored_at,
                     expires_at=excluded.expires_at,
                     payload_json=excluded.payload_json""",
                (key, _CACHE_SCHEMA, now, now + max(1, ttl_s), canonical_json(value)),
            )


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(canonical_json(value), encoding="utf-8")
    temporary.replace(path)


def _cache_key(url: str, *, include_share_links: bool, include_artist_detail: bool) -> str:
    try:
        identity = identify_music_url(url)
    except ValueError:
        safe = safe_url_for_trace(url)
        return ":".join(
            (
                "url",
                hashlib.sha256(safe.encode("utf-8")).hexdigest(),
                f"share={int(include_share_links)}",
                f"artist={int(include_artist_detail)}",
            )
        )
    return ":".join(
        (
            str(identity["platform"]),
            str(identity["entity_type"]),
            str(identity["platform_id"]),
            f"share={int(include_share_links)}",
            f"artist={int(include_artist_detail)}",
        )
    )


def _batch_fingerprint(
    urls: list[str], *, include_share_links: bool, include_artist_detail: bool
) -> str:
    """Return an order-sensitive, credential-safe digest of every effective input."""
    cache_key_digests = [
        hashlib.sha256(
            _cache_key(
                str(url),
                include_share_links=include_share_links,
                include_artist_detail=include_artist_detail,
            ).encode("utf-8")
        ).hexdigest()
        for url in urls
    ]
    payload = {
        "version": _BATCH_FINGERPRINT_VERSION,
        "cache_key_digests": cache_key_digests,
        "include_share_links": bool(include_share_links),
        "include_artist_detail": bool(include_artist_detail),
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _batch_status(results: list[dict[str, Any] | None], expected_count: int) -> str:
    if len(results) != expected_count or any(not isinstance(item, dict) for item in results):
        return "SEARCH_PARTIAL"
    statuses = [str(item.get("status") or "") for item in results if isinstance(item, dict)]
    if all(status in _SUCCESSFUL_STATUSES for status in statuses):
        return "OK"
    if any(status in _SUCCESSFUL_STATUSES for status in statuses):
        return "SEARCH_PARTIAL"
    distinct = set(statuses)
    if len(distinct) == 1:
        only_status = next(iter(distinct), "")
        if only_status in _FAILURE_STATUSES or only_status == "SEARCH_PARTIAL":
            return only_status
    return "SEARCH_PARTIAL"


def collect_music_urls_batch(
    urls: list[str],
    *,
    trace_root: str | Path,
    cache_path: str | Path,
    batch_id: str | None = None,
    ttl_s: int = 86400,
    force_refresh: bool = False,
    retry_failed: bool = True,
    max_workers: int = 4,
    include_share_links: bool = False,
    include_artist_detail: bool = False,
) -> dict[str, Any]:
    """Collect URL metadata with persistent cache and item-level resumability."""
    batch = str(batch_id or f"urlbatch-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:8]}")
    root = Path(trace_root).resolve() / batch
    items_dir = root / "items"
    items_dir.mkdir(parents=True, exist_ok=True)
    cache = MusicUrlCache(cache_path)
    results: list[dict[str, Any] | None] = [None] * len(urls)
    try:
        batch_fingerprint = _batch_fingerprint(
            urls,
            include_share_links=include_share_links,
            include_artist_detail=include_artist_detail,
        )
    except Exception:
        # Invalid inputs still need a stable, non-reversible identity for fail-closed resume.
        batch_fingerprint = hashlib.sha256(
            canonical_json(
                {
                    "version": _BATCH_FINGERPRINT_VERSION,
                    "input_digests": [hashlib.sha256(str(url).encode("utf-8")).hexdigest() for url in urls],
                    "include_share_links": bool(include_share_links),
                    "include_artist_detail": bool(include_artist_detail),
                }
            ).encode("utf-8")
        ).hexdigest()

    def run(index: int, raw_url: str) -> tuple[int, dict[str, Any]]:
        item_path = items_dir / f"{index:08d}.json"
        try:
            request_key = _cache_key(
                raw_url,
                include_share_links=include_share_links,
                include_artist_detail=include_artist_detail,
            )
        except Exception:
            request_key = hashlib.sha256(str(raw_url).encode("utf-8")).hexdigest()
        if item_path.is_file() and not force_refresh:
            try:
                resumed = json.loads(item_path.read_text(encoding="utf-8"))
                resumed_status = str(resumed.get("status") or "") if isinstance(resumed, dict) else ""
                if (
                    isinstance(resumed, dict)
                    and resumed.get("input_index") == index
                    and resumed.get("request_key") == request_key
                    and resumed.get("batch_fingerprint") == batch_fingerprint
                    and resumed.get("fingerprint_version") == _BATCH_FINGERPRINT_VERSION
                    and (resumed_status in _SUCCESSFUL_STATUSES or not retry_failed)
                ):
                    resumed["resume_hit"] = True
                    return index, resumed
            except (OSError, json.JSONDecodeError):
                pass
        try:
            cached = None if force_refresh else cache.get(request_key)
            if (
                cached is not None
                and retry_failed
                and str(cached.get("status") or "") not in _SUCCESSFUL_STATUSES
            ):
                cached = None
            if cached is not None:
                result = {**cached, "input_index": index, "request_key": request_key, "cache_hit": True}
            else:
                collected = collect_music_url(
                    raw_url,
                    root / "traces" / f"{index:08d}",
                    include_share_links=include_share_links,
                    include_artist_detail=include_artist_detail,
                )
                result = {**collected, "input_index": index, "request_key": request_key, "cache_hit": False}
                status = str(collected.get("status") or "")
                if status in _SUCCESSFUL_STATUSES:
                    effective_ttl = (
                        min(ttl_s, 3600) if status == "DELISTED_OR_UNAVAILABLE" else ttl_s
                    )
                    cache.put(request_key, collected, ttl_s=effective_ttl)
        except Exception as error:
            try:
                trace_url = safe_url_for_trace(str(raw_url))
            except ValueError:
                trace_url = "[INVALID_URL]"
            result = {
                "input_index": index,
                "request_key": request_key,
                "input_url": trace_url,
                "status": "SEARCH_PARTIAL",
                "error": safe_error(error),
                "cache_hit": False,
            }
        result["batch_fingerprint"] = batch_fingerprint
        result["fingerprint_version"] = _BATCH_FINGERPRINT_VERSION
        result = sanitize_returned_urls(result)
        _atomic_json(item_path, result)
        return index, result

    with ThreadPoolExecutor(max_workers=max(1, min(int(max_workers), 12))) as pool:
        futures = [pool.submit(run, index, str(url)) for index, url in enumerate(urls)]
        for future in as_completed(futures):
            index, value = future.result()
            results[index] = value

    completed = [value for value in results if isinstance(value, dict)]
    failed = [item for item in completed if str(item.get("status") or "") not in _SUCCESSFUL_STATUSES]
    summary = {
        "batch_id": batch,
        "status": _batch_status(results, len(urls)),
        "count": len(urls),
        "completed": len(completed),
        "failed": len(failed),
        "cache_hits": sum(bool(item.get("cache_hit")) for item in completed),
        "resume_hits": sum(bool(item.get("resume_hit")) for item in completed),
        "input_fingerprint": batch_fingerprint,
        "fingerprint_version": _BATCH_FINGERPRINT_VERSION,
        "trace_dir": str(root),
        "results": completed,
        "finished_at": datetime.now(timezone.utc).isoformat(),
    }
    _atomic_json(root / "manifest.json", {key: value for key, value in summary.items() if key != "results"})
    return summary
