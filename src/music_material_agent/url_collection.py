from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

from .adapters.go_music_dl_adapter import GoMusicDlAdapter
from .adapters.base import SearchRequest
from .adapters.musicdl_adapter import MusicDlAdapter
from .adapters.platform_links import identify_music_url
from .adapters.platform_links import add_platform_links
from .adapters.scrapling_evidence import ScraplingEvidenceCollector, safe_url_for_trace
from .adapters.soda_share import get_soda_share_links, resolve_soda_short_link
from .adapters.entity_metadata import (
    collect_artist_metadata,
    enrich_album_artist_ids,
    normalize_album_metadata,
)
from .album_collection import collect_album_tracks, song_maker_fields
from .lyrics import (
    is_instrumental_track,
    language_from_platform_codes,
    refine_language_with_platform_codes,
)
from .url_safety import safe_error, sanitize_returned_urls, sanitize_url
from .metadata_quality import annotate_release_company

def _is_official_qq_host(hostname: str) -> bool:
    host = hostname.strip().rstrip(".").casefold()
    if host == "y.qq.com":
        return True
    if host.endswith(".y.qq.com"):
        label = host[: -len(".y.qq.com")]
        return bool(re.fullmatch(r"[a-z0-9-]+", label))
    return False


def _is_qq_short_link(url: str) -> bool:
    parsed = urlsplit(url.strip())
    if parsed.scheme.casefold() not in {"http", "https"}:
        return False
    if (parsed.hostname or "").casefold() != "c6.y.qq.com":
        return False
    if parsed.path.rstrip("/") != "/base/fcgi-bin/u":
        return False
    token = str((parse_qs(parsed.query).get("__") or [""])[0]).strip()
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{4,64}", token))


def resolve_qq_short_link(url: str) -> str:
    """Resolve an official c6.y.qq.com share short link along allowlisted QQ hosts only."""
    if not _is_qq_short_link(url):
        raise ValueError("Unsupported QQ short link")
    current = url.strip()
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    for _ in range(6):
        response = httpx.get(current, headers=headers, follow_redirects=False, timeout=25)
        if response.status_code in {301, 302, 303, 307, 308}:
            location = str(response.headers.get("location") or "").strip()
            if not location:
                raise RuntimeError("QQ short link redirect missing Location header")
            next_url = urljoin(current, location)
            parsed = urlsplit(next_url)
            if (
                parsed.scheme.casefold() not in {"http", "https"}
                or not _is_official_qq_host(parsed.hostname or "")
            ):
                raise ValueError("QQ short link redirected outside official QQ hosts")
            current = next_url
            continue
        response.raise_for_status()
        return sanitize_url(current)
    raise RuntimeError("QQ short link exceeded maximum redirects")


def collect_music_url(
    url: str,
    trace_dir: str | Path,
    *,
    include_share_links: bool = True,
    include_artist_detail: bool = True,
) -> dict[str, Any]:
    """Collect one supported song, album or artist URL with an auditable trace."""
    trace = Path(trace_dir).resolve()
    trace.mkdir(parents=True, exist_ok=True)
    requested_url = str(url).strip()
    resolved_input_url = requested_url
    if re.fullmatch(r"https?://qishui\.douyin\.com/s/[A-Za-z0-9_-]+/?", requested_url):
        resolved_input_url = resolve_soda_short_link(requested_url)
    elif _is_qq_short_link(requested_url):
        resolved_input_url = resolve_qq_short_link(requested_url)
    identity = identify_music_url(resolved_input_url)
    platform = str(identity["platform"])
    entity_type = str(identity["entity_type"])
    identifier = str(identity["platform_id"])
    result: dict[str, Any] = {
        **identity,
        "input_url": safe_url_for_trace(requested_url),
        "status": "IDENTIFIED",
        "authoritative_identity": True,
        "evidence": [],
    }
    if resolved_input_url != requested_url:
        result["resolved_input_url"] = safe_url_for_trace(resolved_input_url)
        result["evidence"].append(
            {"kind": "official_short_link_redirect", "url": safe_url_for_trace(requested_url), "resolved_url": safe_url_for_trace(resolved_input_url)}
        )

    # Song identifiers supported by the native adapters are resolved first.
    # The original URL is still fetched below, so encoded share routes (notably
    # Kugou EMixSongID) remain collectable even when they are not API IDs.
    if entity_type == "song":
        adapter: Any
        if platform == "soda":
            adapter = GoMusicDlAdapter(trace / "native")
        else:
            adapter = MusicDlAdapter(platform, work_dir=trace / "native")
        try:
            native = adapter.resolve_platform_id(identifier)
            result["native_resolution"] = asdict(native)
            if native.candidates:
                candidate = native.candidates[0]
                if platform != "soda" and (
                    not candidate.get("album_id") or not candidate.get("artist_ids")
                ):
                    title = str(candidate.get("title_raw") or "").strip()
                    artists = str(candidate.get("artists_raw") or "").strip()
                    if title:
                        searched = adapter.search(
                            SearchRequest(
                                platform=platform,
                                query=" ".join(value for value in (title, artists) if value),
                            )
                        )
                        exact = next(
                            (
                                value
                                for value in searched.candidates
                                if str(value.get("platform_id") or "").casefold()
                                == identifier.casefold()
                            ),
                            None,
                        )
                        if exact:
                            candidate = {**candidate, **exact}
                enrich = getattr(adapter, "enrich_candidate", None)
                if callable(enrich):
                    if platform == "soda":
                        candidate = enrich(
                            candidate,
                            include_share_links=include_share_links,
                            include_artist_detail=include_artist_detail,
                        )
                    else:
                        candidate = enrich(candidate)
                result["data"] = candidate
                result["status"] = "OK"
                if candidate.get("album_id") and any(
                    not candidate.get(key)
                    for key in ("release_date", "release_company_raw", "composer_raw", "lyricist_raw")
                ):
                    album_result = collect_album_tracks(platform, str(candidate["album_id"]), trace / "album-tracks")
                    match = next((item for item in album_result.get("tracks", []) if str(item.get("id")) == identifier), None)
                    result["album_track_lookup"] = {key: album_result.get(key) for key in ("status", "track_count", "count_valid")}
                    display = album_result.get("display_metadata") if isinstance(album_result.get("display_metadata"), dict) else {}
                    for key in ("release_date", "release_company_raw", "release_company_kind"):
                        if not candidate.get(key) and display.get(key) not in (None, ""):
                            candidate[key] = display[key]
                    if not candidate.get("album_description_raw") and display.get("description_raw") not in (None, ""):
                        candidate["album_description_raw"] = display["description_raw"]
                    if isinstance(match, dict):
                        extra = match.get("extra") if isinstance(match.get("extra"), dict) else {}
                        for key in ("collect_count", "comment_count", "share_count", "vocal", "lang_codes"):
                            if candidate.get(key) in (None, "", []) and match.get(key) not in (None, "", []):
                                candidate[key] = match[key]
                        maker = match.get("song_maker_team") or extra.get("song_maker_team")
                        for key, value in song_maker_fields(maker).items():
                            if candidate.get(key) in (None, "", []):
                                candidate[key] = value
                        if is_instrumental_track(
                            title=str(candidate.get("title_raw") or ""),
                            vocal=candidate.get("vocal"),
                        ):
                            if candidate.get("lyric") or candidate.get("lyric_plain"):
                                candidate["instrumental_has_attached_lyric"] = True
                            candidate.update(
                                {
                                    "is_instrumental": True,
                                    "lyric_language": "zxx",
                                    "lyric_languages": [],
                                    "lyric_language_confidence": 1.0,
                                    "lyric_language_method": "platform_vocal_or_version",
                                    "lyric_language_source": "soda.track_info.vocal_or_title",
                                }
                            )
                        elif candidate.get("lyric_language") in (None, "", "und"):
                            fallback = language_from_platform_codes(candidate.get("lang_codes"))
                            candidate.update(fallback)
                            if fallback.get("lyric_language"):
                                candidate["lyric_language_source"] = "soda.track_info.lang_codes"
                        elif candidate.get("lyric_language") == "zh-Hans" and candidate.get("lang_codes"):
                            refined = refine_language_with_platform_codes(
                                {
                                    "lyric_language": candidate.get("lyric_language"),
                                    "lyric_languages": candidate.get("lyric_languages") or [],
                                    "lyric_language_confidence": candidate.get("lyric_language_confidence"),
                                    "lyric_language_method": candidate.get("lyric_language_method"),
                                },
                                candidate.get("lang_codes"),
                            )
                            if refined.get("lyric_language") != candidate.get("lyric_language"):
                                candidate.update(refined)
                                candidate["lyric_language_source"] = "soda.seo_track.lyric_and_lang_codes"
        except Exception as error:
            result["native_error"] = safe_error(error)
    elif entity_type == "album":
        try:
            helper = GoMusicDlAdapter(trace / "native")
            native_album = helper._run_soda_helper(
                {
                    "operation": "album_metadata",
                    "platform": platform,
                    "album_id": identifier,
                },
                timeout=60,
            )
            result["native_resolution"] = native_album
            metadata = native_album.get("album_metadata")
            if native_album.get("status") == "OK" and isinstance(metadata, dict):
                result["data"] = normalize_album_metadata(platform, identifier, metadata)
                result["status"] = "OK"
        except Exception as error:
            result["native_error"] = safe_error(error)

    if str(resolved_input_url).casefold().startswith(("http://", "https://")):
        try:
            page_fetch_url = resolved_input_url
            if platform == "soda" and identifier.isdigit():
                if entity_type == "song":
                    page_fetch_url = f"https://music.douyin.com/qishui/share/track?track_id={identifier}"
                elif entity_type == "album":
                    page_fetch_url = f"https://music.douyin.com/qishui/share/album?album_id={identifier}"
            page = None
            last_error: Exception | None = None
            for attempt in range(2):
                try:
                    page = ScraplingEvidenceCollector(trace / "page").inspect(page_fetch_url)
                    break
                except Exception as error:
                    last_error = error
                    if attempt == 0:
                        time.sleep(0.6)
            if page is None:
                raise last_error or RuntimeError("page fetch returned no evidence")
            result["page_evidence"] = page
            page_metadata = page.get("metadata") if isinstance(page.get("metadata"), dict) else {}
            soda_placeholder = (
                platform == "soda"
                and entity_type == "song"
                and "data" not in result
                and not page_metadata.get("soda_track_id")
                and (
                    bool(page_metadata.get("soda_placeholder_title"))
                    or page_metadata.get("soda_status_code") not in (None, 0)
                    or str(page_metadata.get("title_raw") or "").strip()
                    in {"《-》@汽水音乐", "《-》 @汽水音乐", "-"}
                )
            )
            result["evidence"].append(
                {
                    "kind": "official_page_snapshot",
                    "url": page["final_url"],
                    "sha256": page["sha256"],
                    "snapshot_path": page["snapshot_path"],
                }
            )
            if soda_placeholder:
                result["status"] = "DELISTED_OR_UNAVAILABLE"
                result["data"] = {
                    "platform": platform,
                    "entity_type": entity_type,
                    "platform_id": identifier,
                    "title_raw": None,
                    "canonical_url": page_metadata.get("canonical_url") or page.get("final_url"),
                }
            if entity_type == "artist" and not soda_placeholder:
                try:
                    if not include_artist_detail:
                        raise RuntimeError("artist detail disabled by caller")
                    artist_data, artist_evidence = collect_artist_metadata(
                        platform,
                        identifier,
                        trace / "entity",
                        page_snapshot=page.get("snapshot_path"),
                    )
                    result["data"] = artist_data
                    result["evidence"].extend(artist_evidence)
                    result["status"] = "OK"
                except Exception as error:
                    if include_artist_detail:
                        result["native_error"] = safe_error(error)
            elif entity_type == "album" and isinstance(result.get("data"), dict):
                try:
                    album_data, album_evidence = enrich_album_artist_ids(
                        platform,
                        identifier,
                        result["data"],
                        trace / "entity",
                        page_snapshot=page.get("snapshot_path"),
                    )
                    result["data"] = album_data
                    result["evidence"].extend(album_evidence)
                except Exception as error:
                    result["album_artist_error"] = safe_error(error)
            if platform == "soda" and entity_type in {"song", "album", "artist"} and not soda_placeholder:
                if entity_type == "song":
                    metadata = page.get("metadata") if isinstance(page.get("metadata"), dict) else {}
                    credit_fields = {
                        key: metadata[key]
                        for key in (
                            "lyricist_raw",
                            "lyricists_raw",
                            "lyricist_display",
                            "composer_raw",
                            "composers_raw",
                            "composer_display",
                            "is_instrumental",
                            "lyric_language",
                            "lyric_languages",
                            "lyric_language_confidence",
                            "lyric_language_method",
                            "lyric_language_source",
                            "lyric_source",
                            "collect_count",
                            "comment_count",
                            "share_count",
                        )
                        if key in metadata and metadata.get(key) not in (None, "", [])
                    }
                    if credit_fields:
                        data = result.get("data") if isinstance(result.get("data"), dict) else {}
                        instrumental_override = (
                            metadata.get("is_instrumental") is True
                            and data.get("lyric_language") != "zxx"
                        )
                        for key, value in credit_fields.items():
                            if (
                                instrumental_override
                                and key
                                in {
                                    "is_instrumental",
                                    "lyric_language",
                                    "lyric_languages",
                                    "lyric_language_confidence",
                                    "lyric_language_method",
                                    "lyric_language_source",
                                }
                            ) or data.get(key) in (None, "", []):
                                data[key] = value
                        result["data"] = data
                        result["evidence"].append(
                            {
                                "kind": "official_song_credit_snapshot",
                                "source": "soda.song_page.song_maker_team",
                                "snapshot_path": page["snapshot_path"],
                                "sha256": page["sha256"],
                            }
                        )
                try:
                    if not include_share_links:
                        raise RuntimeError("share links disabled by caller")
                    share_type = "track" if entity_type == "song" else entity_type
                    share = get_soda_share_links(share_type, identifier, trace / "share")
                    data = result.get("data") if isinstance(result.get("data"), dict) else {}
                    field = {"song": "song_url", "album": "album_url", "artist": "artist_homepage_url"}[entity_type]
                    data[field] = share["system_share_url"]
                    data[f"{entity_type}_short_share_url"] = share["short_share_url"]
                    data[f"{entity_type}_copied_share_text"] = share["copied_share_text"]
                    if entity_type == "artist":
                        data["artist_homepage_urls"] = [share["system_share_url"]]
                    result["data"] = data
                    if share.get("evidence"):
                        result["evidence"].append(share["evidence"])
                except Exception as error:
                    if include_share_links:
                        result["share_link_error"] = safe_error(error)
            if result.get("status") == "IDENTIFIED" and entity_type != "song" and not soda_placeholder:
                result["status"] = "OK"
            if platform == "kugou" and entity_type == "song":
                html_text = Path(page["snapshot_path"]).read_text(
                    encoding="utf-8", errors="replace"
                )
                matched = re.search(
                    r"var\s+dataFromSmarty\s*=\s*(\[.*?\])\s*,\s*//",
                    html_text,
                    re.DOTALL,
                )
                if matched:
                    items = json.loads(matched.group(1))
                    item = items[0] if isinstance(items, list) and items else {}
                    file_hash = str(item.get("hash") or "").upper()
                    if re.fullmatch(r"[0-9A-F]{32}", file_hash):
                        adapter = MusicDlAdapter("kugou", work_dir=trace / "native")
                        native = adapter.resolve_platform_id(file_hash)
                        if native.candidates:
                            candidate = native.candidates[0]
                            query = str(item.get("audio_name") or item.get("song_name") or "").strip()
                            if query:
                                searched = adapter.search(
                                    SearchRequest(platform="kugou", query=query)
                                )
                                exact = next(
                                    (
                                        value
                                        for value in searched.candidates
                                        if str(value.get("platform_id") or "").upper()
                                        == file_hash
                                    ),
                                    None,
                                )
                                if exact:
                                    candidate = exact
                            if not candidate.get("album_id") and item.get("album_id"):
                                candidate["album_id"] = str(item["album_id"])
                            candidate = add_platform_links(candidate, "kugou", raw_item=item)
                            result["data"] = adapter.enrich_candidate(candidate)
                            result["native_resolution"] = asdict(native)
                            result["evidence"].append(
                                {
                                    "kind": "kugou_page_embedded_identity",
                                    "source": "dataFromSmarty.hash",
                                }
                            )
            elif entity_type == "song" and platform != "soda":
                current = result.get("data") if isinstance(result.get("data"), dict) else {}
                if not current.get("title_raw") or not current.get("album_id"):
                    page_title = str((page.get("metadata") or {}).get("title_raw") or "")
                    query = page_title.split("_", 1)[0].strip()
                    if query:
                        adapter = MusicDlAdapter(platform, work_dir=trace / "native")
                        searched = adapter.search(SearchRequest(platform=platform, query=query))
                        exact = next(
                            (
                                value
                                for value in searched.candidates
                                if str(value.get("platform_id") or "").casefold()
                                == identifier.casefold()
                            ),
                            None,
                        )
                        if exact:
                            result["data"] = adapter.enrich_candidate(
                                {**current, **exact}
                            )
            if "data" not in result:
                metadata = page.get("metadata") or {}
                result["data"] = {
                    "platform": platform,
                    "entity_type": entity_type,
                    "platform_id": identifier,
                    "title_raw": metadata.get("title_raw"),
                    "description_raw": metadata.get("description_raw"),
                    "image_urls": metadata.get("image_urls") or [],
                    "canonical_url": metadata.get("canonical_url") or page.get("final_url"),
                }
        except Exception as error:
            result["page_error"] = safe_error(error)
    else:
        # Soda's artist homepage is a native-client route. Its identity comes
        # from the installed client's router, not from an invented public URL.
        if entity_type == "artist" and include_artist_detail:
            try:
                artist_data, artist_evidence = collect_artist_metadata(
                    platform, identifier, trace / "entity"
                )
                result["data"] = artist_data
                result["evidence"].extend(artist_evidence)
                if include_share_links:
                    share = get_soda_share_links("artist", identifier, trace / "share")
                    result["data"]["artist_homepage_url"] = share["system_share_url"]
                    result["data"]["artist_homepage_urls"] = [share["system_share_url"]]
                    result["data"]["artist_short_share_url"] = share["short_share_url"]
                    result["data"]["artist_copied_share_text"] = share["copied_share_text"]
                    if share.get("evidence"):
                        result["evidence"].append(share["evidence"])
            except Exception as error:
                result["native_error"] = safe_error(error)
        if "data" not in result:
            result["data"] = {
                "platform": platform,
                "entity_type": entity_type,
                "platform_id": identifier,
                "native_url": safe_url_for_trace(str(url)),
            }
        result["evidence"].append(
            {"kind": "installed_client_route", "route": "/artist/:id"}
        )
        result["status"] = "OK"
    if (
        include_share_links
        and platform == "soda"
        and result.get("status") != "DELISTED_OR_UNAVAILABLE"
        and isinstance(result.get("data"), dict)
    ):
        data = result["data"]
        short_field = f"{entity_type}_short_share_url"
        if not data.get(short_field):
            try:
                share_type = "track" if entity_type == "song" else entity_type
                share = get_soda_share_links(share_type, identifier, trace / "share")
                field = {"song": "song_url", "album": "album_url", "artist": "artist_homepage_url"}[entity_type]
                data[field] = share["system_share_url"]
                data[short_field] = share["short_share_url"]
                data[f"{entity_type}_copied_share_text"] = share["copied_share_text"]
                if entity_type == "artist":
                    data["artist_homepage_urls"] = [share["system_share_url"]]
                if share.get("evidence"):
                    result["evidence"].append(share["evidence"])
            except Exception as error:
                result["share_link_error"] = safe_error(error)
    if result.get("status") == "IDENTIFIED":
        result["status"] = "SEARCH_PARTIAL"
    if isinstance(result.get("data"), dict):
        annotate_release_company(result["data"])
    return sanitize_returned_urls(result)
