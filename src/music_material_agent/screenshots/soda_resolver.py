from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import inspect
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Awaitable, Callable

import httpx

from .soda import SODA_SHARE_TRACK_URL


_NORM_RE = re.compile(r"[\s\-_（）()【】\[\]·,，.。/\\~～!！?？'\"’‘]+")
_TRACK_ID_RE = re.compile(r"(?:track_id=|track/)(\d+)")
_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    )
}


def normalize_match_key(value: Any) -> str:
    """Normalize title/artist/album text for version-preserving exact matching."""
    return _NORM_RE.sub("", str(value or "")).casefold()


def extract_router_tracks(html: str, seed_tid: str) -> list[dict[str, Any]]:
    """Parse Soda share page SSR `_ROUTER_DATA` into main track plus `albumTracks` entries."""
    marker = "_ROUTER_DATA = "
    idx = html.find(marker)
    if idx < 0:
        raise ValueError(f"Soda share HTML missing _ROUTER_DATA for track_id={seed_tid}")
    obj, _ = json.JSONDecoder().raw_decode(html[idx + len(marker) :])
    au = obj.get("loaderData", {}).get("track_page", {}).get("audioWithLyricsOption", {})
    ti = au.get("trackInfo") or {}
    out: list[dict[str, Any]] = []

    main_id = str(au.get("track_id") or ti.get("id") or seed_tid).strip()
    main_name = str(au.get("trackName") or ti.get("name") or "").strip()
    main_artist = str(
        au.get("artistName") or " / ".join(a.get("name", "") for a in (ti.get("artists") or []) if isinstance(a, dict))
    ).strip()
    main_album = str((ti.get("album") or {}).get("name") or "").strip()
    head_lyrics = [
        str(s.get("text") or "").strip()
        for s in ((au.get("lyrics") or {}).get("sentences") or [])[:6]
        if isinstance(s, dict) and str(s.get("text") or "").strip()
    ]
    if main_id and main_name:
        out.append(
            {
                "track_id": main_id,
                "title": main_name,
                "artist": main_artist,
                "album": main_album,
                "head_lyrics": head_lyrics,
                "seed_tid": str(seed_tid),
            }
        )

    for item in au.get("albumTracks") or []:
        tr = item.get("track") or item if isinstance(item, dict) else None
        if not isinstance(tr, dict):
            continue
        cid = str(tr.get("id") or "").strip()
        cname = str(tr.get("name") or "").strip()
        cart = " / ".join(a.get("name", "") for a in (tr.get("artists") or []) if isinstance(a, dict)).strip()
        calb = str((tr.get("album") or {}).get("name") or main_album).strip()
        if cid and cname:
            out.append(
                {
                    "track_id": cid,
                    "title": cname,
                    "artist": cart,
                    "album": calb,
                    "head_lyrics": [],
                    "seed_tid": str(seed_tid),
                }
            )
    return out


def _target_fields(target: dict[str, Any]) -> tuple[str, str, str]:
    title = str(target.get("title") or target.get("song_name") or target.get("name") or "").strip()
    artist = str(target.get("artist") or target.get("artists") or target.get("singer") or "").strip()
    album = str(target.get("album") or target.get("album_name") or "").strip()
    return title, artist, album


def load_soda_seeds_from_db(db_path: str | Path, targets: list[dict[str, Any]]) -> list[str]:
    """Harvest matching Soda `track_id` seeds from read-only `jobs.sqlite` observations."""
    path = Path(db_path).resolve()
    if not path.is_file():
        return []
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        has_table = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='observations'"
        ).fetchone()
        if not has_table:
            return []
        rows = con.execute(
            "SELECT data_json FROM observations WHERE platform='soda' AND data_json IS NOT NULL"
        ).fetchall()
    finally:
        con.close()

    by_ta: dict[tuple[str, str], str] = {}
    by_album: dict[str, set[str]] = {}
    for (data_json,) in rows:
        try:
            data = json.loads(data_json)
        except Exception:
            continue
        tid = str(data.get("platform_id") or "").strip()
        if not tid.isdigit():
            continue
        t = normalize_match_key(data.get("title_raw"))
        a = normalize_match_key(data.get("artists_raw"))
        alb = normalize_match_key(data.get("album_raw"))
        if t:
            by_ta.setdefault((t, a), tid)
        if alb:
            by_album.setdefault(alb, set()).add(tid)

    seeds: set[str] = set()
    for target in targets:
        title, artist, album = _target_fields(target)
        hit = by_ta.get((normalize_match_key(title), normalize_match_key(artist)))
        if hit:
            seeds.add(hit)
        album_key = normalize_match_key(album or title)
        if album_key:
            seeds.update(by_album.get(album_key, set()))
    return sorted(seeds)


def _explicit_track_id(target: dict[str, Any]) -> str | None:
    for key in ("track_id", "platform_id"):
        val = str(target.get(key) or "").strip()
        if val.isdigit():
            return val
    for key in ("url", "song_url"):
        raw = str(target.get(key) or "").strip()
        matched = _TRACK_ID_RE.search(raw)
        if matched:
            return matched.group(1)
    return None


def _run_coro_sync(coro_fn: Callable[[], Awaitable[Any]]) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_fn())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(coro_fn())).result()


async def _fetch_tracks_async(
    seed_tids: list[str],
    *,
    concurrency: int,
    timeout_s: float,
    fetch_html: Callable[[str], str | Awaitable[str]] | None,
) -> dict[str, dict[str, Any]]:
    sem = asyncio.Semaphore(max(1, min(int(concurrency), 12)))

    async def _fetch_one(client: httpx.AsyncClient | None, tid: str) -> list[dict[str, Any]]:
        async with sem:
            attempts = 1 if fetch_html is not None else 3
            for attempt in range(attempts):
                try:
                    if fetch_html is not None:
                        maybe = fetch_html(tid)
                        html = await maybe if inspect.isawaitable(maybe) else str(maybe)
                    else:
                        assert client is not None
                        resp = await client.get(SODA_SHARE_TRACK_URL.format(track_id=tid))
                        resp.raise_for_status()
                        html = resp.text
                    return extract_router_tracks(html, tid)
                except Exception:
                    if attempt < attempts - 1:
                        await asyncio.sleep(1.0 * (attempt + 1))
            return []

    if fetch_html is not None:
        chunks = await asyncio.gather(*(_fetch_one(None, tid) for tid in seed_tids))
    else:
        async with httpx.AsyncClient(
            trust_env=False,
            follow_redirects=True,
            timeout=timeout_s,
            headers=_DEFAULT_HEADERS,
        ) as client:
            chunks = await asyncio.gather(*(_fetch_one(client, tid) for tid in seed_tids))

    pool: dict[str, dict[str, Any]] = {}
    for chunk in chunks:
        for tr in chunk:
            tid = tr["track_id"]
            if tid not in pool or (tr["head_lyrics"] and not pool[tid].get("head_lyrics")):
                pool[tid] = tr
    return pool


def _match_targets(
    pending_targets: list[dict[str, Any]],
    pool: dict[str, dict[str, Any]],
) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]]]:
    by_ta: dict[tuple[str, str], dict[str, Any]] = {}
    by_t: dict[str, list[dict[str, Any]]] = {}
    for tr in pool.values():
        nt, na = normalize_match_key(tr["title"]), normalize_match_key(tr["artist"])
        by_ta.setdefault((nt, na), tr)
        by_t.setdefault(nt, []).append(tr)

    resolved: dict[int, dict[str, Any]] = {}
    unresolved: list[dict[str, Any]] = []
    for entry in pending_targets:
        idx = int(entry["_idx"])
        raw_target = entry["raw"]
        title, artist, _ = _target_fields(raw_target)
        nt, na = normalize_match_key(title), normalize_match_key(artist)
        matched = by_ta.get((nt, na))
        match_kind = "exact_ta"
        if matched is None:
            for cand in by_t.get(nt, []):
                ca = normalize_match_key(cand["artist"])
                if ca and na and (na in ca or ca in na):
                    matched = cand
                    match_kind = "exact_t_artist_substr"
                    break
        if matched is None:
            unresolved.append(entry)
        else:
            tid = matched["track_id"]
            resolved[idx] = {
                **raw_target,
                "track_id": tid,
                "url": SODA_SHARE_TRACK_URL.format(track_id=tid),
                "platform": "soda",
                "soda_title": matched["title"],
                "soda_artist": matched["artist"],
                "soda_album": matched["album"],
                "match_kind": match_kind,
                "has_head_lyrics": bool(matched.get("head_lyrics")),
            }
    return resolved, unresolved


def resolve_soda_tracks(
    targets: list[dict[str, Any]],
    *,
    seed_track_ids: list[str] | None = None,
    jobs_db_path: str | Path | None = None,
    max_hops: int = 2,
    concurrency: int = 6,
    timeout_s: float = 15.0,
    fetch_html: Callable[[str], str | Awaitable[str]] | None = None,
) -> dict[str, Any]:
    """Resolve Soda `track_id`s with exact version matching and multi-hop album discovery."""
    resolved_by_idx: dict[int, dict[str, Any]] = {}
    pending: list[dict[str, Any]] = []
    seed_set: set[str] = {str(s).strip() for s in (seed_track_ids or []) if str(s).strip().isdigit()}

    for idx, target in enumerate(targets):
        explicit_tid = _explicit_track_id(target)
        if explicit_tid:
            title, artist, album = _target_fields(target)
            resolved_by_idx[idx] = {
                **target,
                "track_id": explicit_tid,
                "url": SODA_SHARE_TRACK_URL.format(track_id=explicit_tid),
                "platform": "soda",
                "soda_title": target.get("soda_title") or title,
                "soda_artist": target.get("soda_artist") or artist,
                "soda_album": target.get("soda_album") or album,
                "match_kind": "explicit",
                "has_head_lyrics": False,
            }
            seed_set.add(explicit_tid)
            continue

        item_seed = str(target.get("seed_track_id") or "").strip()
        if item_seed.isdigit():
            seed_set.add(item_seed)
        for extra_seed in target.get("seed_track_ids") or []:
            val = str(extra_seed).strip()
            if val.isdigit():
                seed_set.add(val)
        pending.append({"_idx": idx, "raw": target})

    if pending and jobs_db_path is not None:
        seed_set.update(load_soda_seeds_from_db(jobs_db_path, [e["raw"] for e in pending]))

    pool: dict[str, dict[str, Any]] = {}
    fetched_seeds: set[str] = set()
    hops_executed = 0

    def _merge(extra: dict[str, dict[str, Any]]) -> None:
        for tid, tr in extra.items():
            if tid not in pool or (tr["head_lyrics"] and not pool[tid].get("head_lyrics")):
                pool[tid] = tr

    initial_seeds = sorted(seed_set)
    if pending and initial_seeds:
        fetched_seeds.update(initial_seeds)
        hops_executed = 1
        _merge(
            _run_coro_sync(
                lambda: _fetch_tracks_async(
                    initial_seeds,
                    concurrency=concurrency,
                    timeout_s=timeout_s,
                    fetch_html=fetch_html,
                )
            )
        )
        matched, pending = _match_targets(pending, pool)
        resolved_by_idx.update(matched)

        for _ in range(2, max(1, int(max_hops)) + 1):
            if not pending:
                break
            unresolved_albums = {
                normalize_match_key(_target_fields(e["raw"])[2] or _target_fields(e["raw"])[0])
                for e in pending
                if normalize_match_key(_target_fields(e["raw"])[2] or _target_fields(e["raw"])[0])
            }
            hop_seeds = sorted(
                {
                    tr["track_id"]
                    for tr in pool.values()
                    if tr["track_id"] not in fetched_seeds
                    and normalize_match_key(tr["album"]) in unresolved_albums
                }
            )
            if not hop_seeds:
                break
            fetched_seeds.update(hop_seeds)
            hops_executed += 1
            _merge(
                _run_coro_sync(
                    lambda hs=hop_seeds: _fetch_tracks_async(
                        hs,
                        concurrency=concurrency,
                        timeout_s=timeout_s,
                        fetch_html=fetch_html,
                    )
                )
            )
            matched, pending = _match_targets(pending, pool)
            resolved_by_idx.update(matched)

    ordered_resolved = [resolved_by_idx[i] for i in sorted(resolved_by_idx)]
    unresolved_list = [e["raw"] for e in pending]
    return {
        "total": len(targets),
        "resolved_count": len(ordered_resolved),
        "unresolved_count": len(unresolved_list),
        "hops_executed": hops_executed,
        "pool_size": len(pool),
        "resolved": ordered_resolved,
        "unresolved": unresolved_list,
    }
