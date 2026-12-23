from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from ..adapters.platform_links import identify_music_url
from ..adapters.soda_share import resolve_soda_short_link
from ..url_collection import _is_qq_short_link, resolve_qq_short_link
from ..url_safety import safe_error
from .batch import run_resilient_screenshot_batch
from .cdp import CdpBrowser
from .kugou import capture_kugou_screenshot
from .kuwo import capture_kuwo_screenshot
from .netease import capture_netease_screenshot
from .qq import capture_qq_screenshot
from .soda import capture_soda_screenshot
from .validator import (
    DEFAULT_SQUARE_SIZE,
    MAX_SCREENSHOT_BYTES,
    normalize_output_format,
    resolve_output_path,
    safe_song_stem,
    validate_existing_screenshot,
)


PLATFORM_CAPTURERS: dict[str, Callable[..., dict[str, Any]]] = {
    "soda": capture_soda_screenshot,
    "qq": capture_qq_screenshot,
    "netease": capture_netease_screenshot,
    "kuwo": capture_kuwo_screenshot,
    "kugou": capture_kugou_screenshot,
}


_SODA_SHORT_LINK_RE = re.compile(
    r"^https?://qishui\.douyin\.com/s/[A-Za-z0-9_-]+/?(?:\?.*)?$",
    re.I,
)


def _infer_url_platform(url_or_id: str) -> str | None:
    target = str(url_or_id or "").strip()
    if not target.casefold().startswith(("http://", "https://")):
        return None
    if _SODA_SHORT_LINK_RE.fullmatch(target):
        return "soda"
    if _is_qq_short_link(target):
        return "qq"
    try:
        identity = identify_music_url(target)
    except ValueError:
        return None
    return str(identity.get("platform") or "").strip().casefold() or None


def _resolve_song_target(url_or_id: str, platform: str | None = None) -> tuple[str, str]:
    target = str(url_or_id or "").strip()
    if not target:
        raise ValueError("url_or_id is required")
    lowered = target.casefold()
    if lowered.startswith(("http://", "https://")):
        resolved = target
        if _SODA_SHORT_LINK_RE.fullmatch(target):
            resolved = resolve_soda_short_link(target)
        elif _is_qq_short_link(target):
            resolved = resolve_qq_short_link(target)
        identity = identify_music_url(resolved)
        if identity.get("entity_type") != "song":
            raise ValueError(
                f"Player screenshot requires a song URL, got {identity.get('entity_type')!r}"
            )
        return str(identity["platform"]), str(identity["platform_id"])

    normalized_platform = str(platform or "").strip().casefold()
    if not normalized_platform:
        raise ValueError("platform is required when passing a raw song ID")
    return normalized_platform, target


def _write_atomic(target_path: Path, data: bytes) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f".{target_path.name}.{uuid4().hex[:8]}.tmp")
    try:
        with open(tmp_path, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _strip_bytes(payload: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if key != "image_bytes"}


def capture_player_screenshot(
    url_or_id: str,
    output_dir: str | Path,
    *,
    platform: str | None = None,
    output_format: str = "png",
    square_size: int = DEFAULT_SQUARE_SIZE,
    max_size_mb: float = 10.0,
    title_hint: str | None = None,
    artist_hint: str | None = None,
    filename_stem: str | None = None,
    skip_existing: bool = False,
    browser: Any | None = None,
    reserved_paths: set[Path] | None = None,
    reserved_lock: threading.Lock | None = None,
) -> dict[str, Any]:
    """Capture one square player screenshot named `<歌名>.<ext>` into `output_dir`."""
    try:
        resolved_platform, platform_id = _resolve_song_target(url_or_id, platform)
    except ValueError as error:
        inferred = (
            str(platform).strip().casefold()
            if platform and str(platform).strip()
            else _infer_url_platform(url_or_id)
        )
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": inferred,
            "platform_id": None,
            "error": safe_error(error),
            "retryable": False,
        }
    capturer = PLATFORM_CAPTURERS.get(resolved_platform)
    if capturer is None:
        return {
            "status": "UNSUPPORTED_PLATFORM",
            "platform": resolved_platform,
            "platform_id": platform_id,
            "error": f"Player screenshot is not implemented yet for {resolved_platform}",
        }

    try:
        fmt = normalize_output_format(output_format)
    except ValueError as error:
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": resolved_platform,
            "platform_id": platform_id,
            "error": safe_error(error),
            "retryable": False,
        }

    max_bytes = min(int(float(max_size_mb) * 1024 * 1024), MAX_SCREENSHOT_BYTES)
    max_bytes = max(64 * 1024, max_bytes)

    if skip_existing:
        stem_hint = filename_stem or title_hint
        if stem_hint is not None and str(stem_hint).strip():
            stem = safe_song_stem(str(stem_hint), platform_id)
            candidate = (Path(output_dir).resolve() / f"{stem}.{fmt}").resolve()
            existing_meta = validate_existing_screenshot(
                candidate,
                output_format=fmt,
                square_size=square_size,
                max_size_bytes=max_bytes,
            )
            if existing_meta is not None:
                if reserved_paths is not None:
                    if reserved_lock is not None:
                        with reserved_lock:
                            reserved_paths.add(candidate)
                    else:
                        reserved_paths.add(candidate)
                return {
                    "status": "SKIPPED_EXISTING",
                    "skipped": True,
                    "platform": resolved_platform,
                    "platform_id": platform_id,
                    "title_raw": title_hint,
                    "artists_raw": artist_hint,
                    **existing_meta,
                }

    def _run(active_browser: Any) -> dict[str, Any]:
        captured = capturer(
            active_browser,
            platform_id,
            output_format=output_format,
            square_size=square_size,
            max_size_bytes=max_bytes,
        )
        image_bytes = captured.get("image_bytes")
        if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
            return _strip_bytes(captured)

        stem_source = filename_stem or captured.get("title_raw") or title_hint
        artist = captured.get("artists_raw") or artist_hint
        if reserved_lock is not None:
            with reserved_lock:
                dest = resolve_output_path(
                    output_dir,
                    stem_source,
                    str(captured["format"]),
                    fallback_id=platform_id,
                    artist=artist,
                    reserved_paths=reserved_paths,
                )
        else:
            dest = resolve_output_path(
                output_dir,
                stem_source,
                str(captured["format"]),
                fallback_id=platform_id,
                artist=artist,
                reserved_paths=reserved_paths,
            )
        _write_atomic(dest, bytes(image_bytes))
        return {
            **_strip_bytes(captured),
            "path": str(dest),
            "filename": dest.name,
        }

    try:
        if browser is not None:
            return _run(browser)
        with CdpBrowser() as owned_browser:
            return _run(owned_browser)
    except ImportError as error:
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": resolved_platform,
            "platform_id": platform_id,
            "error": safe_error(error),
            "retryable": False,
        }
    except Exception as error:
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": resolved_platform,
            "platform_id": platform_id,
            "error": safe_error(error),
        }


def capture_player_screenshots_batch(
    items: list[str | dict[str, Any]],
    output_dir: str | Path,
    *,
    platform: str | None = None,
    output_format: str = "png",
    square_size: int = DEFAULT_SQUARE_SIZE,
    max_size_mb: float = 10.0,
    concurrency: int = 1,
    restart_every: int = 25,
    max_retries: int = 2,
    delay_s: float = 0.3,
    skip_existing: bool = False,
    stop_on_captcha: bool = True,
) -> dict[str, Any]:
    """Capture square core-player screenshots for a batch with rotation, retries and resume skip."""
    destination = Path(output_dir).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    tasks: list[dict[str, Any]] = []

    for entry in items:
        if isinstance(entry, dict):
            url_or_id = str(
                entry.get("url")
                or entry.get("song_url")
                or entry.get("platform_id")
                or entry.get("track_id")
                or entry.get("id")
                or ""
            )
            item_platform = (
                str(entry.get("platform") or platform or "").strip().casefold()
                or _infer_url_platform(url_or_id)
            )
            title_hint = entry.get("title") or entry.get("title_raw")
            artist_hint = entry.get("artist") or entry.get("artists_raw")
            filename_stem = entry.get("filename_stem")
            item_dir = Path(entry["output_dir"]).resolve() if entry.get("output_dir") else destination
            platform_id_hint = entry.get("platform_id") or entry.get("track_id") or entry.get("id")
        else:
            url_or_id = str(entry)
            item_platform = (
                str(platform).strip().casefold() if platform else None
            ) or _infer_url_platform(url_or_id)
            title_hint = None
            artist_hint = None
            filename_stem = None
            item_dir = destination
            platform_id_hint = None

        tasks.append(
            {
                "url_or_id": url_or_id,
                "output_dir": item_dir,
                "platform": item_platform,
                "platform_id": str(platform_id_hint) if platform_id_hint is not None else None,
                "title_hint": title_hint,
                "artist_hint": artist_hint,
                "filename_stem": filename_stem,
            }
        )

    effective_concurrency = (
        1 if os.environ.get("MUSIC_MATERIAL_BROWSER_PROFILE", "").strip() else concurrency
    )
    results, captcha_triggered = run_resilient_screenshot_batch(
        tasks,
        capture_fn=capture_player_screenshot,
        browser_factory=CdpBrowser,
        output_format=output_format,
        square_size=square_size,
        max_size_mb=max_size_mb,
        concurrency=effective_concurrency,
        restart_every=restart_every,
        max_retries=max_retries,
        delay_s=delay_s,
        skip_existing=skip_existing,
        stop_on_captcha=stop_on_captcha,
    )

    ok = sum(1 for r in results if r.get("status") == "OK")
    partial = sum(1 for r in results if r.get("status") == "SCREENSHOT_PARTIAL")
    skipped = sum(1 for r in results if r.get("status") == "SKIPPED_EXISTING")
    failed = len(results) - ok - partial - skipped
    return {
        "output_dir": str(destination),
        "total": len(results),
        "ok": ok,
        "partial": partial,
        "skipped": skipped,
        "failed": failed,
        "captcha_triggered": captcha_triggered,
        "results": results,
    }
