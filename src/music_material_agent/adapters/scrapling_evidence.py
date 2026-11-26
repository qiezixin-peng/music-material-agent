from __future__ import annotations

import hashlib
import ipaddress
import json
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

from ..url_safety import sanitize_returned_urls, sanitize_url


_SODA_LIMIT = threading.BoundedSemaphore(2)


class TransientPageEvidenceError(RuntimeError):
    """A retryable page response that contained no usable platform evidence."""


class UnsafePageURL(ValueError):
    """A URL whose destination is not safe for server-side fetching."""


def _safe_url(value: str) -> str:
    return sanitize_url(value)


def _system_resolver(hostname: str, port: int) -> list[str]:
    return list({item[4][0] for item in socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)})


def _validated_public_addresses(url: str, resolver: Callable[[str, int], list[str]], pinned: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    parts = urlsplit(url)
    if parts.scheme.casefold() not in {"http", "https"} or not parts.hostname:
        raise UnsafePageURL("Only absolute HTTP(S) URLs are supported")
    if parts.username or parts.password:
        raise UnsafePageURL("Credentials must not be embedded in URLs")
    host = parts.hostname.rstrip(".").casefold()
    try:
        addresses = (str(ipaddress.ip_address(host)),)
    except ValueError:
        try:
            addresses = tuple(sorted(set(resolver(host, parts.port or (443 if parts.scheme == "https" else 80)))))
        except OSError as error:
            raise UnsafePageURL("URL host could not be resolved safely") from error
    if not addresses:
        raise UnsafePageURL("URL host resolved to no addresses")
    for value in addresses:
        try:
            address = ipaddress.ip_address(value)
        except ValueError as error:
            raise UnsafePageURL("URL host returned an invalid address") from error
        if not address.is_global:
            raise UnsafePageURL("URL destination is not globally routable")
    previous = pinned.setdefault(host, addresses)
    if previous != addresses:
        raise UnsafePageURL("URL host resolution changed during the request")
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


def _soda_song_maker_team(body: bytes) -> dict[str, Any]:
    """Extract official Soda lyricist/composer credits embedded in the song page."""
    text = body.decode("utf-8", errors="replace")
    marker = '"song_maker_team":'
    start = text.find(marker)
    if start < 0:
        return {}
    payload = text[start + len(marker) :].lstrip()
    try:
        value, _ = json.JSONDecoder().raw_decode(payload)
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(value, dict):
        return {}

    def names(key: str) -> list[str]:
        items = value.get(key)
        if not isinstance(items, list):
            return []
        result: list[str] = []
        for item in items:
            name = item.get("name") if isinstance(item, dict) else item
            name = str(name or "").strip()
            if name and name not in result:
                result.append(name)
        return result

    composers = names("composers")
    lyricists = names("lyricists")
    result: dict[str, Any] = {}
    if composers:
        result["composers_raw"] = composers
        result["composer_raw"] = " / ".join(composers)
    if lyricists:
        result["lyricists_raw"] = lyricists
        result["lyricist_raw"] = " / ".join(lyricists)
    return result


def _embedded_json(text: str, marker: str) -> Any | None:
    start = text.find(marker)
    if start < 0:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(text[start + len(marker) :].lstrip())
    except (json.JSONDecodeError, TypeError):
        return None
    return value


def _soda_lyric_language(body: bytes) -> dict[str, Any]:
    """Detect language from official Soda page lyrics, excluding credit lines."""
    text = body.decode("utf-8", errors="replace")
    lyrics = _embedded_json(text, '"lyrics":')
    sentences = lyrics.get("sentences") if isinstance(lyrics, dict) else []
    maker_lines = _embedded_json(text, '"songMakerTeamSentences":')
    excluded = {
        str(value).strip()
        for value in (maker_lines if isinstance(maker_lines, list) else [])
        if str(value).strip()
    }
    from ..lyrics import (
        detect_lyric_language,
        is_instrumental_track,
        is_no_lyric_prompt,
        language_from_platform_codes,
    )

    lyric_text = "\n".join(
        str(item.get("text") or "").strip()
        for item in sentences
        if isinstance(item, dict)
        and str(item.get("text") or "").strip()
        and str(item.get("text") or "").strip() not in excluded
        and not is_no_lyric_prompt(str(item.get("text") or "").strip())
    ).strip()
    vocal = _embedded_json(text, '"vocal":')
    title_match = re.search(r'"(?:title|name)"\s*:\s*"([^"]*)"', text)
    version_title = title_match.group(1) if title_match else ""
    if is_instrumental_track(title=version_title, vocal=vocal):
        return {
            "is_instrumental": True,
            "lyric_language": "zxx",
            "lyric_languages": [],
            "lyric_language_confidence": 1.0,
            "lyric_language_method": "platform_vocal_or_version",
            "lyric_source": "soda.track_info.vocal_or_title",
        }
    if lyric_text:
        return {**detect_lyric_language(lyric_text), "lyric_source": "soda.song_page.lyrics.sentences"}
    codes = _embedded_json(text, '"lang_codes":')
    fallback = language_from_platform_codes(codes)
    return {**fallback, "lyric_source": "soda.track_info.lang_codes"} if fallback else {}


def _soda_page_valid(body: bytes) -> bool:
    text = body.decode("utf-8", errors="replace")
    if "_ROUTER_DATA" in text:
        return True
    return bool(
        re.search(r'"(?:trackInfo|track_info)"\s*:\s*\{', text)
        or re.search(r'"media_type"\s*:\s*"(?:track|album|artist)"', text)
    )


def _soda_counts(body: bytes) -> dict[str, int | None]:
    text = body.decode("utf-8", errors="replace")
    result: dict[str, int | None] = {}
    aliases = {
        "collect_count": ("count_collected", "collect_count"),
        "comment_count": ("count_comments", "count_comment", "comment_count"),
        "share_count": ("count_shared", "count_share", "share_count"),
    }
    for output, names in aliases.items():
        for name in names:
            match = re.search(rf'"{name}"\s*:\s*(null|-?\d+)', text)
            if match:
                result[output] = None if match.group(1) == "null" else int(match.group(1))
                break
    dom_labels = {"collect_count": "收藏", "comment_count": "评论", "share_count": "分享"}
    for output, label in dom_labels.items():
        if output in result:
            continue
        match = re.search(
            rf'alt=["\']{label}["\'][^>]*>.*?<span[^>]*class=["\'][^"\']*number[^"\']*["\'][^>]*>\s*([\d,.万亿]+)\s*</span>',
            text,
            re.IGNORECASE | re.DOTALL,
        )
        if match and match.group(1).strip() == "0":
            result[output] = 0
    return result


def _soda_track_state(body: bytes) -> dict[str, Any]:
    text = body.decode("utf-8", errors="replace")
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
        matched = re.search(r'<title[^>]*>\s*(.*?)\s*</title>', text, re.I | re.S)
        title = re.sub(r"\s+", " ", matched.group(1)).strip() if matched else ""
    placeholder = title in {"-", "《-》@汽水音乐", "《-》 @汽水音乐"}
    return {
        "soda_track_id": track_id or None,
        "soda_track_info_present": isinstance(track, dict),
        "soda_placeholder_title": placeholder,
    }


class ScraplingEvidenceCollector:
    """Fetch a known platform page and retain raw, adaptive extraction evidence.

    This is an enrichment/fallback component, not proof that a catalog search was exhaustive.
    """

    def __init__(
        self,
        evidence_dir: str | Path,
        *,
        client_factory: Callable[..., httpx.Client] = httpx.Client,
        max_attempts: int = 3,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
        resolver: Callable[[str, int], list[str]] = _system_resolver,
    ) -> None:
        self.evidence_dir = Path(evidence_dir).resolve()
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.client_factory = client_factory
        self.max_attempts = max(1, max_attempts)
        self.sleep = sleep
        self.jitter = jitter
        self.resolver = resolver

    def inspect(self, url: str, *, timeout_s: float = 20.0) -> dict[str, Any]:
        safe_requested_url = _safe_url(url)
        soda = _is_soda_host(urlsplit(url).hostname)
        response: httpx.Response | None = None
        pinned: dict[str, tuple[str, ...]] = {}
        for attempt in range(self.max_attempts):
            try:
                limiter = _SODA_LIMIT if soda else threading.BoundedSemaphore(1)
                with limiter, self.client_factory(follow_redirects=False, timeout=max(1.0, min(timeout_s, 60.0)),
                    headers={"User-Agent": "MusicMaterialAgent/0.1 (+local auditable collector)"}) as client:
                    if soda:
                        self.sleep(0.08 + (0.12 * self.jitter()))
                    current_url = url
                    for _ in range(11):
                        _validated_public_addresses(current_url, self.resolver, pinned)
                        response = client.get(current_url)
                        # Resolve again after I/O. A changed answer is treated as
                        # DNS rebinding and the response is discarded.
                        _validated_public_addresses(current_url, self.resolver, pinned)
                        if not response.is_redirect:
                            break
                        location = response.headers.get("location")
                        if not location:
                            raise UnsafePageURL("Redirect response omitted Location")
                        current_url = urljoin(str(response.url), location)
                        _validated_public_addresses(current_url, self.resolver, pinned)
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
        if not soda:
            from ..paths import ProjectPaths

            selector_root = ProjectPaths.defaults().data_root / "scrapling-selectors"
            selector_root.mkdir(parents=True, exist_ok=True)
            hostname = re.sub(r"[^a-z0-9.-]+", "_", (urlsplit(str(response.url)).hostname or "unknown").casefold())
            selector_options["storage_args"] = {
                "storage_file": str(selector_root / f"{hostname}.sqlite"),
                "url": str(response.url),
            }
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
        soda_credits = _soda_song_maker_team(body)
        soda_lyric_language = _soda_lyric_language(body)
        soda_counts = _soda_counts(body)
        soda_track_state = _soda_track_state(body) if soda else {}
        if soda:
            for key in ("collect_count", "comment_count", "share_count"):
                soda_counts.setdefault(key, None)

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
