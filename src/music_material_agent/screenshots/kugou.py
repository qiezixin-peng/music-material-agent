from __future__ import annotations

import json
import re
import time
from typing import Any

from .common import CAPTCHA_RE_JS, COMMON_JS_HELPERS, build_capture_result
from .validator import DEFAULT_SQUARE_SIZE, MAX_SCREENSHOT_BYTES


KUGOU_MIXSONG_URL = "https://www.kugou.com/mixsong/{mix_id}.html"
KUGOU_HASH_URL = "https://www.kugou.com/song/#hash={file_hash}"
KUGOU_VIEWPORT_WIDTH = 1280
KUGOU_VIEWPORT_HEIGHT = 1200

_HASH_ID = re.compile(r"^[0-9A-Fa-f]{32}$")
_MIXSONG_ID = re.compile(r"^[A-Za-z0-9_-]{4,32}$")

_KUGOU_OBSERVER_JS = """
(() => {
  if (!/(^|\\.)kugou\\.com$/i.test(window.location.hostname || '')) return;
  if (window.__mmaKgObserverReady) return;
  window.__mmaKgObserverReady = true;
  window.__mmaKgVerify = { errCode30020: false, verifyHit: false };
  const inspectResp = (url, text) => {
    const u = String(url || '');
    if (/verifyservice\\.kugou\\.com/i.test(u)) {
      window.__mmaKgVerify.verifyHit = true;
    }
    if (/play\\/songinfo/i.test(u) && /"err_code"\\s*:\\s*30020\\b/.test(String(text || ''))) {
      window.__mmaKgVerify.errCode30020 = true;
    }
  };
  const origOpen = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function(m, u) {
    this.__mmaUrl = u;
    return origOpen.apply(this, arguments);
  };
  const origSend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send = function() {
    this.addEventListener('loadend', () => inspectResp(this.__mmaUrl, this.responseText));
    return origSend.apply(this, arguments);
  };
  if (typeof window.fetch === 'function') {
    const origFetch = window.fetch;
    window.fetch = function(input) {
      const u = typeof input === 'string' ? input : (input && input.url) || '';
      return origFetch.apply(this, arguments).then(resp => {
        try { resp.clone().text().then(t => inspectResp(u, t)).catch(() => {}); } catch (e) {}
        return resp;
      });
    };
  }
})()
"""

_STATE_INSPECT_JS = f"""
(() => {{
  const bodyText = document.body ? (document.body.innerText || '') : '';
  const nameEl = document.querySelector('.songContent .songName') || document.querySelector('.songName');
  const title = nameEl ? (nameEl.textContent || '').replace(/\\s+/g, ' ').trim() : '';
  const isPlaceholder = !title || title === '酷狗音乐' || title === '酷狗音乐-就是歌多';
  const img = document.querySelector('.albumImg img');
  const coverLoaded = Boolean(img && img.complete && img.naturalWidth > 0);
  const sw = document.querySelector('.songWordContent');
  const swText = sw ? (sw.innerText || '').trim() : '';
  const hasLyrics = swText.length > 0;
  const noSong = document.querySelector('.no_song');
  const unavailable = Boolean(noSong && getComputedStyle(noSong).display !== 'none')
    || /暂无播放歌曲/.test(swText);
  const verifyEl = document.querySelector('#verify, .verify-wrap, [class*="verifyCode"], iframe[src*="verifyservice"]');
  const explicitVerify = {CAPTCHA_RE_JS}.test(bodyText)
    || Boolean(verifyEl && getComputedStyle(verifyEl).display !== 'none');
  const verifyObs = Boolean(window.__mmaKgVerify && (window.__mmaKgVerify.errCode30020 || window.__mmaKgVerify.verifyHit));
  return {{
    title,
    docTitle: document.title || '',
    isPlaceholder,
    coverLoaded,
    hasLyrics,
    unavailable,
    explicitVerify,
    verifyObs,
  }};
}})()
"""


def _build_kugou_url(song_id: str) -> tuple[str, str]:
    identifier = str(song_id or "").strip()
    if _HASH_ID.fullmatch(identifier):
        upper = identifier.upper()
        return upper, KUGOU_HASH_URL.format(file_hash=upper)
    if _MIXSONG_ID.fullmatch(identifier):
        return identifier, KUGOU_MIXSONG_URL.format(mix_id=identifier)
    raise ValueError(
        f"Kugou screenshot requires a 32-char hex hash or mixsong ID, got: {song_id!r}"
    )


def _build_kugou_frame_js() -> str:
    return (
        "(() => {\n"
        + COMMON_JS_HELPERS
        + r"""
  const prevStyle = document.getElementById('mma-kg-frame-style');
  if (prevStyle) prevStyle.remove();

  const styleEl = document.createElement('style');
  styleEl.id = 'mma-kg-frame-style';
  styleEl.textContent =
    '.header, .navWrap, .iconCoinsFloat-player-popup, .btnArea2,' +
    '.fangxinAd, .song-box, .audio_module, .kugou_player,' +
    'body > div[class*="popup"], body > div[class*="ad_"] { display: none !important; }' +
    '.mainPage, .content { padding-top: 24px !important; margin: 0 auto !important; min-height: 0 !important; }' +
    '.singerContent { margin: 24px auto !important; float: none !important; }' +
    '.songWordContent, #songWordContent {' +
    '  height: auto !important;' +
    '  max-height: none !important;' +
    '  overflow: visible !important;' +
    '}';
  document.head.appendChild(styleEl);

  const sw = document.querySelector('.songWordContent, #songWordContent');
  const lineNodes = sw ? Array.from(sw.querySelectorAll('p, div, span')).filter(el => el.children.length === 0) : [];
  let visibleLyrics = [];
  let ssrHasCredits = false;

  if (lineNodes.length > 0) {
    const rawLines = lineNodes.map(el => (el.textContent || '').trim());
    const sel = mmaSelectLyricIndices(rawLines, 10, 20);
    ssrHasCredits = sel.hasCredits;
    lineNodes.forEach((node, idx) => {
      const txt = rawLines[idx];
      if (!sel.keepSet.has(idx) || !txt) {
        node.style.display = 'none';
        return;
      }
      visibleLyrics.push(txt);
    });
  } else if (sw) {
    const rawLines = (sw.innerText || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    const sel = mmaSelectLyricIndices(rawLines, 10, 20);
    ssrHasCredits = sel.hasCredits;
    visibleLyrics = rawLines.filter((_, idx) => sel.keepSet.has(idx));
  }

  const nameEl = document.querySelector('.songContent .songName, .songName');
  let titleVisible = nameEl ? (nameEl.textContent || '').replace(/\s+/g, ' ').trim() : '';
  const singerEl = document.querySelector('.songDetail .singerName a, .songDetail .singerName');
  let artistVisible = singerEl ? (singerEl.textContent || '').replace(/^歌手\s*[：:]\s*/, '').trim() : '';
  if (!artistVisible && titleVisible.includes(' - ')) {
    const parts = titleVisible.split(' - ');
    artistVisible = parts[0].trim();
    titleVisible = parts.slice(1).join(' - ').trim();
  } else if (artistVisible && titleVisible.startsWith(artistVisible + ' - ')) {
    titleVisible = titleVisible.slice(artistVisible.length + 3).trim();
  }
  const albumEl = document.querySelector('.songDetail .albumName');
  const extraInfo = albumEl && (albumEl.textContent || '').trim() ? [(albumEl.textContent || '').trim()] : [];

  const rects = [];
  for (const sel of ['.singerContent', '.albumImg', '.songContent']) {
    const el = document.querySelector(sel);
    if (!el) continue;
    rects.push(el.getBoundingClientRect());
  }
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const vh = document.documentElement.clientHeight || window.innerHeight;
  const clip = mmaTightClip(rects, vw, vh, 24);
  if (!clip) return { error: 'no_kugou_player_elements' };

  return {
    titleVisible,
    artistVisible,
    visibleLyrics,
    extraInfo,
    ssrHasCredits,
    clip,
  };
})()
"""
    )


def capture_kugou_screenshot(
    browser: Any,
    song_id: str,
    *,
    output_format: str = "png",
    square_size: int = DEFAULT_SQUARE_SIZE,
    max_size_bytes: int = MAX_SCREENSHOT_BYTES,
) -> dict[str, Any]:
    """Render Kugou Music's official song page and honestly report verification gates if present."""
    identifier, source_url = _build_kugou_url(song_id)
    if hasattr(browser, "send") and not getattr(browser, "_mma_kg_observer_installed", False):
        browser.send("Page.addScriptToEvaluateOnNewDocument", {"source": _KUGOU_OBSERVER_JS})
        setattr(browser, "_mma_kg_observer_installed", True)

    browser.set_viewport(KUGOU_VIEWPORT_WIDTH, KUGOU_VIEWPORT_HEIGHT, device_scale_factor=2.0)
    browser.navigate(source_url, timeout_s=25.0)
    hydration_timed_out = False
    try:
        browser.wait_for(
            "(() => { "
            "const bt = document.body ? (document.body.innerText || '') : ''; "
            f"if ({CAPTCHA_RE_JS}.test(bt)) return true; "
            "if (window.__mmaKgVerify && (window.__mmaKgVerify.errCode30020 || window.__mmaKgVerify.verifyHit)) return true; "
            "const noSong = document.querySelector('.no_song'); "
            "if (noSong && getComputedStyle(noSong).display !== 'none') return true; "
            "const nameEl = document.querySelector('.songContent .songName, .songName'); "
            "const title = nameEl ? (nameEl.textContent || '').replace(/\\s+/g, ' ').trim() : ''; "
            "if (!title || title === '酷狗音乐' || title === '酷狗音乐-就是歌多') return false; "
            "const img = document.querySelector('.albumImg img'); "
            "const coverOk = Boolean(img && img.complete && img.naturalWidth > 0); "
            "const sw = document.querySelector('.songWordContent'); "
            "return coverOk && Boolean(sw && (sw.innerText || '').trim()); "
            "})()",
            timeout_s=12.0,
            poll_s=0.25,
        )
    except TimeoutError:
        hydration_timed_out = True

    state = browser.evaluate(_STATE_INSPECT_JS) or {}
    if state.get("hasCaptcha") or state.get("explicitVerify") or (
        state.get("verifyObs") and not (state.get("coverLoaded") and state.get("hasLyrics"))
    ):
        return {
            "status": "CAPTCHA_OR_LOGIN_REQUIRED",
            "platform": "kugou",
            "platform_id": identifier,
            "source_url": source_url,
            "error": (
                "Kugou verification gate triggered (err_code 30020 / verifyservice); "
                "configure a verified profile via MUSIC_MATERIAL_BROWSER_PROFILE or user_data_dir"
            ),
        }
    title_raw = str(state.get("title") or "").strip()
    if state.get("unavailable") or state.get("isPlaceholder"):
        return {
            "status": "DELISTED_OR_UNAVAILABLE",
            "platform": "kugou",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "Kugou track is unavailable or did not load",
        }
    if not state.get("coverLoaded"):
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": "kugou",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "Kugou cover image failed to load before capture",
        }
    time.sleep(0.2)

    framed = browser.evaluate(_build_kugou_frame_js())
    if not isinstance(framed, dict) or framed.get("error"):
        err = framed.get("error") if isinstance(framed, dict) else json.dumps(framed)
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": "kugou",
            "platform_id": identifier,
            "source_url": source_url,
            "error": f"Unable to locate Kugou core elements: {err}",
        }

    raw_png = browser.capture_png(clip=framed["clip"])
    return build_capture_result(
        platform="kugou",
        platform_id=identifier,
        source_url=source_url,
        raw_png=raw_png,
        title_visible=str(framed.get("titleVisible") or ""),
        artist_visible=str(framed.get("artistVisible") or ""),
        visible_lyrics=list(framed.get("visibleLyrics") or []),
        extra_text="\n".join(str(x) for x in (framed.get("extraInfo") or [])),
        title_fallback=title_raw,
        output_format=output_format,
        square_size=square_size,
        max_size_bytes=max_size_bytes,
        hydration_timed_out=hydration_timed_out,
        ssr_has_credits=bool(framed.get("ssrHasCredits")),
    )
