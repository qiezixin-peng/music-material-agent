from __future__ import annotations

from contextlib import nullcontext
import hashlib
import ipaddress
import json
import os
import re
import random
import socket
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

import httpx

from ..metadata_quality import song_maker_fields
from ..url_safety import sanitize_returned_urls, sanitize_url
from .pinned_http import DEFAULT_MAX_RESPONSE_BYTES, ResponseTooLargeError, pinned_get


_SODA_LIMIT = threading.BoundedSemaphore(2)
_TUN_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
ALLOW_FAKE_IP_ENV = "MUSIC_MATERIAL_ALLOW_FAKE_IP"
_SELECTOR_LOCKS_GUARD = threading.Lock()
_SELECTOR_LOCKS: dict[str, threading.Lock] = {}


class TransientPageEvidenceError(RuntimeError):
    """A retryable page response that contained no usable platform evidence."""


class UnsafePageURL(ValueError):
    """A URL whose destination is not safe for server-side fetching."""


def _safe_url(value: str) -> str:
    return sanitize_url(value)


def _system_resolver(hostname: str, port: int) -> list[str]:
    return list({item[4][0] for item in socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)})


def _selector_lock(hostname: str) -> threading.Lock:
    with _SELECTOR_LOCKS_GUARD:
        lock = _SELECTOR_LOCKS.get(hostname)
        if lock is None:
            lock = threading.Lock()
            _SELECTOR_LOCKS[hostname] = lock
        return lock


def _env_allow_fake_ip() -> bool:
    return os.environ.get(ALLOW_FAKE_IP_ENV, "").strip().casefold() in {"1", "true", "yes", "on"}


def _is_safe_address(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    is_ip_literal: bool,
    allow_fake_ip: bool = False,
) -> bool:
    if address.is_global:
        return True
    # Only allow RFC 2544 TUN Fake-IP resolution for domain names when explicitly enabled.
    return (
        allow_fake_ip
        and not is_ip_literal
        and address.version == 4
        and address in _TUN_FAKE_IP_NETWORK
    )


def _validated_public_addresses(
    url: str,
    resolver: Callable[[str, int], list[str]],
    pinned: dict[str, tuple[str, ...]] | None = None,
    *,
    allow_fake_ip: bool | None = None,
) -> tuple[str, ...]:
    del pinned  # Kept for signature compatibility; each hop validates resolved destinations directly.
    parts = urlsplit(url)
    if parts.scheme.casefold() not in {"http", "https"} or not parts.hostname:
        raise UnsafePageURL("Only absolute HTTP(S) URLs are supported")
    if parts.username or parts.password:
        raise UnsafePageURL("Credentials must not be embedded in URLs")
    host = parts.hostname.rstrip(".").casefold()
    if host in {"localhost"} or host.endswith((".localhost", ".local", ".internal")):
        raise UnsafePageURL("Local or internal hostnames are not allowed")
    is_ip_literal = False
    try:
        addresses = (str(ipaddress.ip_address(host)),)
        is_ip_literal = True
    except ValueError:
        try:
            addresses = tuple(sorted(set(resolver(host, parts.port or (443 if parts.scheme == "https" else 80)))))
        except OSError as error:
            raise UnsafePageURL("URL host could not be resolved safely") from error
    if not addresses:
        raise UnsafePageURL("URL host resolved to no addresses")
    fake_ip_allowed = _env_allow_fake_ip() if allow_fake_ip is None else bool(allow_fake_ip)
    for value in addresses:
        try:
            address = ipaddress.ip_address(value)
        except ValueError as error:
            raise UnsafePageURL("URL host returned an invalid address") from error
        if not _is_safe_address(address, is_ip_literal=is_ip_literal, allow_fake_ip=fake_ip_allowed):
            if not is_ip_literal and address.version == 4 and address in _TUN_FAKE_IP_NETWORK:
                raise UnsafePageURL(
                    f"URL host resolved to Fake-IP (198.18.0.0/15); set {ALLOW_FAKE_IP_ENV}=1 to allow TUN proxy resolution"
                )
            raise UnsafePageURL("URL destination is not globally routable")
    return addresses


def safe_url_for_trace(value: str) -> str:
    """Return a persistable URL with credential-like query values redacted."""
    return _safe_url(value)


def _is_soda_host(hostname: str | None) -> bool:
    host = str(hostname or "").rstrip(".").casefold()
    return host in {"qishui.com", "douyin.com"} or host.endswith((".qishui.com", ".douyin.com"))


def _first(values: list[str]) -> str | None:
    return next((value.strip() for value in values if value and value.strip()), None)


def _artist_images(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, list):
        for item in value:
            found.extend(_artist_images(item))
    elif isinstance(value, dict):
        entity_type = value.get("@type")
        types = entity_type if isinstance(entity_type, list) else [entity_type]
        if any(item in {"Person", "MusicGroup"} for item in types):
            image = value.get("image")
            if isinstance(image, str):
                found.append(image)
            elif isinstance(image, dict) and isinstance(image.get("url"), str):
                found.append(image["url"])
        for key in ("byArtist", "artist", "author", "creator", "@graph"):
            if key in value:
                found.extend(_artist_images(value[key]))
    return list(dict.fromkeys(found))


def _embedded_json(text: str, marker: str) -> Any | None:
    start = text.find(marker)
    if start < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(text[start + len(marker) :].lstrip())
    except (json.JSONDecodeError, TypeError):
        return None
    return value


def _soda_router_context(body: bytes) -> dict[str, Any]:
    text = body.decode("utf-8", errors="replace")
    router = _embedded_json(text, "_ROUTER_DATA = ")
    if not isinstance(router, dict):
        router = _embedded_json(text, "_ROUTER_DATA=")
    has_router = isinstance(router, dict)
    loader_data: dict[str, Any] = {}
    track_page: dict[str, Any] = {}
    awo: dict[str, Any] = {}
    track_info: dict[str, Any] | None = None
    if has_router:
        loader = router.get("loaderData")
        if isinstance(loader, dict):
            loader_data = loader
            if isinstance(loader.get("track_page"), dict):
                track_page = loader["track_page"]
            else:
                for value in loader.values():
                    if isinstance(value, dict) and (
                        "audioWithLyricsOption" in value or "trackInfo" in value
                    ):
                        track_page = value
                        break
        raw_awo = track_page.get("audioWithLyricsOption")
        if isinstance(raw_awo, dict):
            awo = raw_awo
        candidate_track = awo.get("trackInfo") or track_page.get("trackInfo")
        if isinstance(candidate_track, dict):
            track_info = candidate_track
    return {
        "text": text,
        "has_router": has_router,
        "loader_data": loader_data,
        "track_page": track_page,
        "awo": awo,
        "track_info": track_info,
    }


def _soda_song_maker_team(
    body: bytes, *, context: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Extract official Soda lyricist/composer credits scoped to the target track."""
    ctx = context if context is not None else _soda_router_context(body)
    if ctx["has_router"]:
        track_info = ctx["track_info"]
        value = track_info.get("song_maker_team") if isinstance(track_info, dict) else None
    else:
        value = _embedded_json(ctx["text"], '"song_maker_team":')
    if not isinstance(value, dict):
        return {}
    fields = song_maker_fields(value)
    return {
        key: fields[key]
        for key in (
            "composers_raw",
            "composer_raw",
            "composer_display",
            "lyricists_raw",
            "lyricist_raw",
            "lyricist_display",
        )
        if key in fields
    }


def _soda_lyric_language(
    body: bytes, *, context: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Detect language from official Soda page lyrics, excluding credit/meta lines."""
    ctx = context if context is not None else _soda_router_context(body)
    text = ctx["text"]
    if ctx["has_router"]:
        track_info = ctx["track_info"]
        awo = ctx["awo"]
        if track_info is None and not awo.get("lyrics") and not awo.get("trackName"):
            return {}
        lyrics = awo.get("lyrics")
        maker_lines = awo.get("songMakerTeamSentences")
        vocal = track_info.get("vocal") if isinstance(track_info, dict) else None
        version_title = str(
            (track_info or {}).get("name")
            or (track_info or {}).get("title")
            or awo.get("trackName")
            or ""
        )
        codes = track_info.get("lang_codes") if isinstance(track_info, dict) else None
    else:
        lyrics = _embedded_json(text, '"lyrics":')
        maker_lines = _embedded_json(text, '"songMakerTeamSentences":')
        vocal = _embedded_json(text, '"vocal":')
        title_match = re.search(r'"(?:title|name)"\s*:\s*"([^"]*)"', text)
        version_title = title_match.group(1) if title_match else ""
        codes = _embedded_json(text, '"lang_codes":')

    sentences = lyrics.get("sentences") if isinstance(lyrics, dict) else []
    excluded = {
        str(value).strip()
        for value in (maker_lines if isinstance(maker_lines, list) else [])
        if str(value).strip()
    }
    from ..lyrics import (
        detect_lyric_language,
        is_instrumental_track,
        is_lyric_metadata_line,
        language_from_platform_codes,
        refine_language_with_platform_codes,
    )

    if is_instrumental_track(title=version_title, vocal=vocal):
        return {
            "is_instrumental": True,
            "lyric_language": "zxx",
            "lyric_languages": [],
            "lyric_language_confidence": 1.0,
            "lyric_language_method": "platform_vocal_or_version",
            "lyric_source": "soda.track_info.vocal_or_title",
        }

    lyric_text = "\n".join(
        str(item.get("text") or "").strip()
        for item in sentences
        if isinstance(item, dict)
        and str(item.get("text") or "").strip()
        and str(item.get("text") or "").strip() not in excluded
        and not is_lyric_metadata_line(str(item.get("text") or "").strip())
    ).strip()
    if lyric_text:
        detected = detect_lyric_language(lyric_text)
        if detected.get("lyric_language") not in (None, "", "und"):
            refined = refine_language_with_platform_codes(detected, codes)
            source = (
                "soda.song_page.lyrics_and_lang_codes"
                if refined.get("lyric_language_method") == "unicode_script_plus_platform_code"
                else "soda.song_page.lyrics.sentences"
            )
            return {**refined, "lyric_source": source}
    fallback = language_from_platform_codes(codes)
    return {**fallback, "lyric_source": "soda.track_info.lang_codes"} if fallback else {}


def _soda_page_valid(body: bytes) -> bool:
    text = body.decode("utf-8", errors="replace")
    if "_ROUTER_DATA" in text:
        ctx = _soda_router_context(body)
        loader = ctx.get("loader_data")
        if not ctx["has_router"] or not isinstance(loader, dict) or not loader:
            return False
        track_info = ctx.get("track_info")
        if isinstance(track_info, dict) and any(
            str(track_info.get(field) or "").strip() for field in ("id", "name", "title")
        ):
            return True
        awo = ctx.get("awo")
        if isinstance(awo, dict) and (
            awo.get("status_code") not in (None, 0)
            or str(awo.get("trackName") or "").strip() == "-"
            or awo.get("hasCopyright") is False
        ):
            return True
        album_page = loader.get("album_page")
        if isinstance(album_page, dict):
            album_info = album_page.get("albumInfo")
            if isinstance(album_info, dict) and any(
                str(album_info.get(field) or "").strip() for field in ("id", "name")
            ):
                return True
            track_list = album_page.get("trackList")
            if isinstance(track_list, list) and len(track_list) > 0:
                return True
        for value in loader.values():
            if not isinstance(value, dict):
                continue
            for key in ("artistInfo", "artist_info"):
                info = value.get(key)
                if isinstance(info, dict) and any(
                    str(info.get(field) or "").strip() for field in ("id", "name")
                ):
                    return True
        return False

    for marker in ('"trackInfo":', '"track_info":', '"albumInfo":', '"artist_info":', '"artistInfo":'):
        parsed = _embedded_json(text, marker)
        if isinstance(parsed, dict) and parsed:
            return True
    return bool(re.search(r'"media_type"\s*:\s*"(?:track|album|artist)"', text))


def _soda_track_state(
    body: bytes, *, context: dict[str, Any] | None = None
) -> dict[str, Any]:
    ctx = context if context is not None else _soda_router_context(body)
    text = ctx["text"]
    matched = re.search(r'<title[^>]*>\s*(.*?)\s*</title>', text, re.I | re.S)
    html_title = re.sub(r"\s+", " ", matched.group(1)).strip() if matched else ""
    if ctx["has_router"]:
        track = ctx["track_info"]
        awo = ctx["awo"]
        track_page = ctx["track_page"]
        status_code = awo.get("status_code")
        track_id = str((track or {}).get("id") or "").strip() if isinstance(track, dict) else ""
        title = ""
        if isinstance(track, dict):
            title = str(track.get("name") or track.get("title") or "").strip()
        if not title:
            title = str(awo.get("trackName") or "").strip() or html_title
        placeholder = track is None and (
            title in {"-", "《-》@汽水音乐", "《-》 @汽水音乐"}
            or html_title in {"-", "《-》@汽水音乐", "《-》 @汽水音乐"}
            or (status_code not in (None, 0) and bool(track_page or awo))
        )
        return {
            "soda_track_id": track_id or None,
            "soda_track_info_present": isinstance(track, dict),
            "soda_placeholder_title": placeholder,
            "soda_status_code": status_code,
        }
    track: Any = None
    for marker in ('"trackInfo":', '"track_info":'):
        track = _embedded_json(text, marker)
        if isinstance(track, dict):
            break
    track_id = str((track or {}).get("id") or "").strip() if isinstance(track, dict) else ""
    title = ""
    if isinstance(track, dict):
        title = str(track.get("name") or track.get("title") or "").strip()
    if not title:
        title = html_title
    placeholder = title in {"-", "《-》@汽水音乐", "《-》 @汽水音乐"}
    return {
        "soda_track_id": track_id or None,
        "soda_track_info_present": isinstance(track, dict),
        "soda_placeholder_title": placeholder,
        "soda_status_code": None,
    }


def _soda_counts(
    body: bytes, *, context: dict[str, Any] | None = None
) -> dict[str, int | None]:
    ctx = context if context is not None else _soda_router_context(body)
    state = _soda_track_state(body, context=ctx)
    if state.get("soda_placeholder_title") and not state.get("soda_track_id"):
        return {}
    if ctx["has_router"]:
        if not isinstance(ctx["track_info"], dict):
            return {}
        raw_stats = ctx["track_info"].get("stats")
        stats_obj = raw_stats if isinstance(raw_stats, dict) else {}
    else:
        raw_stats = _embedded_json(ctx["text"], '"stats":')
        stats_obj = raw_stats if isinstance(raw_stats, dict) else {}

    result: dict[str, int | None] = {}
    aliases = {
        "collect_count": ("count_collected", "collect_count"),
        "comment_count": ("count_comments", "count_comment", "comment_count"),
        "share_count": ("count_shared", "count_share", "share_count"),
    }
    for output, names in aliases.items():
        for name in names:
            if name in stats_obj:
                value = stats_obj[name]
                if value is None:
                    result[output] = None
                else:
                    try:
                        result[output] = int(value)
                    except (TypeError, ValueError):
                        pass
                break
    if state.get("soda_track_info_present") or not ctx["has_router"]:
        dom_labels = {"collect_count": "收藏", "comment_count": "评论", "share_count": "分享"}
        for output, label in dom_labels.items():
            if output in result:
                continue
            match = re.search(
                rf'alt=["\']{label}["\'][^>]*>.*?<span[^>]*class=["\'][^"\']*number[^"\']*["\'][^>]*>\s*([\d,.万亿]+)\s*</span>',
                ctx["text"],
                re.IGNORECASE | re.DOTALL,
            )
            if match and match.group(1).strip() == "0":
                result[output] = 0
    return result


class ScraplingEvidenceCollector:
    """Fetch a known platform page and retain raw, adaptive extraction evidence.

    This is an enrichment/fallback component, not proof that a catalog search was exhaustive.
    """

    def __init__(
        self,
        evidence_dir: str | Path,
        *,
        client_factory: Callable[..., httpx.Client] | None = None,
        max_attempts: int = 3,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
        resolver: Callable[[str, int], list[str]] = _system_resolver,
        allow_fake_ip: bool | None = None,
        max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    ) -> None:
        self.evidence_dir = Path(evidence_dir).resolve()
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.client_factory = client_factory
        self.max_attempts = max(1, max_attempts)
        self.sleep = sleep
        self.jitter = jitter
        self.resolver = resolver
        self.allow_fake_ip = allow_fake_ip
        self.max_bytes = max(1, int(max_bytes))

    def inspect(self, url: str, *, timeout_s: float = 20.0) -> dict[str, Any]:
        safe_requested_url = _safe_url(url)
        soda = _is_soda_host(urlsplit(url).hostname)
        response: httpx.Response | None = None
        pinned: dict[str, tuple[str, ...]] = {}
        for attempt in range(self.max_attempts):
            try:
                limiter = _SODA_LIMIT if soda else threading.BoundedSemaphore(1)
                with limiter:
                    if soda:
                        self.sleep(0.08 + (0.12 * self.jitter()))
                    current_url = url
                    for _ in range(11):
                        addresses = _validated_public_addresses(
                            current_url,
                            self.resolver,
                            pinned,
                            allow_fake_ip=self.allow_fake_ip,
                        )
                        headers = {"User-Agent": "MusicMaterialAgent/0.1 (+local auditable collector)"}
                        if self.client_factory is None:
                            response = pinned_get(
                                current_url,
                                addresses,
                                timeout=max(1.0, min(timeout_s, 60.0)),
                                headers=headers,
                                max_bytes=self.max_bytes,
                            )
                        else:  # Explicit test transport; production always uses the pinned socket path.
                            with self.client_factory(
                                follow_redirects=False,
                                timeout=max(1.0, min(timeout_s, 60.0)),
                                headers=headers,
                            ) as client:
                                if hasattr(client, "stream"):
                                    with client.stream("GET", current_url) as streamed:
                                        content_length = streamed.headers.get("content-length")
                                        if content_length is not None:
                                            try:
                                                declared = int(str(content_length).strip())
                                            except ValueError:
                                                declared = -1
                                            if declared > self.max_bytes:
                                                raise ResponseTooLargeError(
                                                    f"HTTP response Content-Length ({declared} bytes) exceeds limit ({self.max_bytes} bytes)"
                                                )
                                        chunks = bytearray()
                                        for chunk in streamed.iter_bytes():
                                            chunks.extend(chunk)
                                            if len(chunks) > self.max_bytes:
                                                raise ResponseTooLargeError(
                                                    f"HTTP response body exceeds limit ({self.max_bytes} bytes)"
                                                )
                                        response = httpx.Response(
                                            streamed.status_code,
                                            headers=streamed.headers,
                                            content=bytes(chunks),
                                            request=streamed.request,
                                        )
                                else:
                                    response = client.get(current_url)
                                    if len(response.content) > self.max_bytes:
                                        raise ResponseTooLargeError(
                                            f"HTTP response body exceeds limit ({self.max_bytes} bytes)"
                                        )
                        if not response.is_redirect:
                            break
                        location = response.headers.get("location")
                        if not location:
                            raise UnsafePageURL("Redirect response omitted Location")
                        current_url = urljoin(str(response.url), location)
                    else:
                        raise UnsafePageURL("Too many redirects")
                    response.raise_for_status()
                if not response.content.strip():
                    raise TransientPageEvidenceError("empty response body")
                if soda and not _soda_page_valid(response.content):
                    raise TransientPageEvidenceError("Soda response missing usable page structure")
                break
            except (httpx.TransportError, TransientPageEvidenceError, httpx.HTTPStatusError) as error:
                if isinstance(error, httpx.HTTPStatusError) and error.response.status_code not in {
                    408, 425, 429, 500, 502, 503, 504
                }:
                    raise
                if attempt + 1 >= self.max_attempts:
                    raise
                self.sleep((0.25 * (2 ** attempt)) + (0.1 * self.jitter()))
        assert response is not None
        soda = soda or _is_soda_host(urlsplit(str(response.url)).hostname)
        body = response.content
        digest = hashlib.sha256(body).hexdigest()
        snapshot = self.evidence_dir / f"page-{digest[:16]}.html"
        if not snapshot.exists():
            snapshot.write_bytes(body)

        try:
            from scrapling import Selector
        except ImportError as error:  # pragma: no cover - doctor reports this first
            raise RuntimeError("Scrapling is not installed") from error

        selector_options: dict[str, Any] = {
            "url": str(response.url),
            "adaptive": not soda,
        }
        selector_guard = nullcontext()
        if not soda:
            from ..paths import ProjectPaths

            selector_root = ProjectPaths.defaults().data_root / "scrapling-selectors"
            selector_root.mkdir(parents=True, exist_ok=True)
            hostname = re.sub(r"[^a-z0-9.-]+", "_", (urlsplit(str(response.url)).hostname or "unknown").casefold())
            selector_options["storage_args"] = {
                "storage_file": str(selector_root / f"{hostname}.sqlite"),
                "url": str(response.url),
            }
            selector_guard = _selector_lock(hostname)
        with selector_guard:
            selector = Selector(body, **selector_options)

            def meta(css: str, identifier: str) -> str | None:
                nodes = selector.css(css, adaptive=not soda, auto_save=not soda, identifier=identifier)
                return _first([str(node.attrib.get("content", "")) for node in nodes])

            title = meta('meta[property="og:title"]', "music-og-title")
            if not title:
                title = _first(selector.css("title::text").getall())
            description = meta('meta[property="og:description"]', "music-og-description") or meta(
                'meta[name="description"]', "music-description"
            )
            images = list(
                dict.fromkeys(
                    value
                    for value in (
                        meta('meta[property="og:image"]', "music-og-image"),
                        meta('meta[name="twitter:image"]', "music-twitter-image"),
                    )
                    if value
                )
            )
            canonical_nodes = selector.css('link[rel="canonical"]')
            canonical = _first([str(node.attrib.get("href", "")) for node in canonical_nodes])
            json_ld: list[Any] = []
            for raw in selector.css('script[type="application/ld+json"]::text').getall():
                try:
                    json_ld.append(json.loads(raw))
                except (json.JSONDecodeError, TypeError):
                    continue
        if soda:
            soda_ctx = _soda_router_context(body)
            soda_credits = _soda_song_maker_team(body, context=soda_ctx)
            soda_lyric_language = _soda_lyric_language(body, context=soda_ctx)
            soda_counts = _soda_counts(body, context=soda_ctx)
            soda_track_state = _soda_track_state(body, context=soda_ctx)
            for key in ("collect_count", "comment_count", "share_count"):
                soda_counts.setdefault(key, None)
        else:
            soda_credits = {}
            soda_lyric_language = {}
            soda_counts = {}
            soda_track_state = {}

        result = {
            "backend": "scrapling",
            "role": "page_evidence_fallback",
            "exhaustive": False,
            "requested_url": safe_requested_url,
            "final_url": _safe_url(str(response.url)),
            "http_status": response.status_code,
            "content_type": response.headers.get("content-type"),
            "sha256": digest,
            "snapshot_path": str(snapshot),
            "fetched_at": datetime.now().astimezone().isoformat(),
            "metadata": {
                "title_raw": title,
                "description_raw": description,
                "image_urls": sanitize_returned_urls(images),
                "canonical_url": sanitize_url(canonical) if canonical else None,
                "json_ld": sanitize_returned_urls(json_ld),
                "artist_avatar_urls": sanitize_returned_urls(list(dict.fromkeys(url for item in json_ld for url in _artist_images(item)))),
                **soda_credits,
                **soda_lyric_language,
                **soda_counts,
                **soda_track_state,
            },
        }
        return sanitize_returned_urls(result)
