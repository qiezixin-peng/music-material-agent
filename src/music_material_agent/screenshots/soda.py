from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from .soda_dom import _STATE_INSPECT_JS, _build_frame_js
from .validator import (
    DEFAULT_SQUARE_SIZE,
    MAX_SCREENSHOT_BYTES,
    assess_screenshot_completeness,
    finalize_square_image,
)


SODA_SHARE_TRACK_URL = "https://music.douyin.com/qishui/share/track?track_id={track_id}"
SODA_VIEWPORT_WIDTH = 1280
SODA_VIEWPORT_HEIGHT = 960

_PLACEHOLDER_TITLES = {"", "-", "《-》@汽水音乐", "《-》 @汽水音乐"}


def capture_soda_screenshot(
    browser: Any,
    track_id: str,
    *,
    output_format: str = "png",
    square_size: int = DEFAULT_SQUARE_SIZE,
    max_size_bytes: int = MAX_SCREENSHOT_BYTES,
) -> dict[str, Any]:
    """Render Soda Music's official share track page and capture a square core-player PNG/JPEG."""
    identifier = str(track_id or "").strip()
    if not identifier.isdigit():
        raise ValueError(f"Soda screenshot requires a numeric track_id, got: {track_id!r}")

    source_url = SODA_SHARE_TRACK_URL.format(track_id=identifier)
    browser.set_viewport(SODA_VIEWPORT_WIDTH, SODA_VIEWPORT_HEIGHT, device_scale_factor=2.0)
    browser.navigate(source_url, timeout_s=25.0)
    try:
        browser.wait_for(
            "(() => { "
            f"if (!window.location.href.includes({json.dumps(identifier)})) return false; "
            "const t = document.querySelector('h1.title, .track-title'); "
            "const text = t ? (t.textContent || '').trim() : ''; "
            "const bodyText = document.body ? (document.body.innerText || '') : ''; "
            "if (/安全验证|验证码|滑块验证|请完成验证/.test(bodyText)) return true; "
            "return Boolean(text && text !== '-'); "
            "})()",
            timeout_s=12.0,
            poll_s=0.25,
        )
    except TimeoutError:
        pass

    state = browser.evaluate(_STATE_INSPECT_JS) or {}
    title_raw = str(state.get("title") or "").strip()
    doc_title = str(state.get("docTitle") or "").strip()
    if state.get("hasCaptcha"):
        return {
            "status": "CAPTCHA_OR_LOGIN_REQUIRED",
            "platform": "soda",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "Soda page presented a verification challenge",
        }
    if title_raw in _PLACEHOLDER_TITLES or doc_title.startswith("《-》"):
        return {
            "status": "DELISTED_OR_UNAVAILABLE",
            "platform": "soda",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "Soda track is delisted or placeholder",
        }

    hydration_timed_out = False
    # Wait briefly for album artwork and React lyrics/player hydration before framing.
    try:
        browser.wait_for(
            "(() => { const img = document.querySelector('.cover-player img, .track-cover-entry img'); "
            "const hasCover = Boolean(img && img.complete && img.naturalWidth > 0); "
            "const hasLyrics = document.querySelectorAll('.track-lyrics-content .lyric-sentence').length > 0; "
            "const hasSsrLyrics = document.querySelectorAll('.ssr-lyric').length > 0; "
            "const hasPlayIcon = Boolean(document.querySelector('.track-play-button-wrap .iconfont')); "
            "return hasCover && (hasLyrics || (!hasSsrLyrics && hasPlayIcon)); })()",
            timeout_s=12.0,
            poll_s=0.25,
        )
    except TimeoutError:
        hydration_timed_out = True
        # Proceed if cover loaded and only hydration timed out on an unusual track
        cover_ready = (browser.evaluate(_STATE_INSPECT_JS) or {}).get("coverLoaded")
        if not cover_ready:
            return {
                "status": "SCREENSHOT_FAILED",
                "platform": "soda",
                "platform_id": identifier,
                "source_url": source_url,
                "error": "Soda cover image failed to load before capture",
            }
    time.sleep(0.2)

    framed = browser.evaluate(_build_frame_js())
    if not isinstance(framed, dict) or framed.get("error"):
        err = framed.get("error") if isinstance(framed, dict) else json.dumps(framed)
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": "soda",
            "platform_id": identifier,
            "source_url": source_url,
            "error": f"Unable to locate Soda core player elements: {err}",
        }

    raw_png = browser.capture_png(clip=framed["clip"])
    image_bytes, actual_ext, width, height = finalize_square_image(
        raw_png,
        output_format=output_format,
        square_size=square_size,
        max_size_bytes=max_size_bytes,
    )
    completeness = assess_screenshot_completeness(
        title_visible=str(framed.get("titleVisible") or ""),
        artist_visible=str(framed.get("artistVisible") or ""),
        visible_lyrics=list(framed.get("visibleLyrics") or []),
    )
    digest = hashlib.sha256(image_bytes).hexdigest()
    return {
        **completeness,
        "platform": "soda",
        "platform_id": identifier,
        "source_url": source_url,
        "title_raw": str(framed.get("titleVisible") or title_raw).strip() or None,
        "artists_raw": str(framed.get("artistVisible") or "").strip() or None,
        "visible_lyrics": list(framed.get("visibleLyrics") or []),
        "hydration_timed_out": hydration_timed_out,
        "ssr_has_credits": bool(framed.get("ssrHasCredits")),
        "image_bytes": image_bytes,
        "format": actual_ext,
        "width": width,
        "height": height,
        "is_square": width == height,
        "size_bytes": len(image_bytes),
        "sha256": digest,
    }
