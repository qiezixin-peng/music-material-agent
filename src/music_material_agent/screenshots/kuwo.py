from __future__ import annotations

import json
import time
from typing import Any

from .common import CAPTCHA_RE_JS, COMMON_JS_HELPERS, build_capture_result
from .validator import DEFAULT_SQUARE_SIZE, MAX_SCREENSHOT_BYTES


KUWO_SONG_URL = "https://www.kuwo.cn/play_detail/{song_id}"
KUWO_VIEWPORT_WIDTH = 1280
KUWO_VIEWPORT_HEIGHT = 1400

_STATE_INSPECT_JS = f"""
(() => {{
  const bodyText = document.body ? (document.body.innerText || '') : '';
  const songEl = document.querySelector('.info_r .song_name, .song_name');
  const title = songEl ? (songEl.textContent || '').trim() : '';
  const img = document.querySelector('.info_l img.cover, img.cover');
  const coverLoaded = Boolean(img && img.complete && img.naturalWidth > 0);
  const hasCaptcha = {CAPTCHA_RE_JS}.test(bodyText);
  const unavailable = /抱歉，暂无相关数据/.test(bodyText) || !title;
  return {{
    title,
    docTitle: document.title || '',
    coverLoaded,
    hasCaptcha,
    unavailable,
  }};
}})()
"""


def _build_kuwo_frame_js() -> str:
    return (
        "(() => {\n"
        + COMMON_JS_HELPERS
        + r"""
  const prevStyle = document.getElementById('mma-kuwo-frame-style');
  if (prevStyle) prevStyle.remove();

  const styleEl = document.createElement('style');
  styleEl.id = 'mma-kuwo-frame-style';
  styleEl.textContent =
    'html, body { background: #ffffff !important; }' +
    '.header, .footer, .copy, .comment_con, .model, .info_r .down, .info_r .lyric_btn,' +
    '[class*="playControl"], [class*="player_bar"], [class*="ad_"], .qrcode-container {' +
    '  display: none !important;' +
    '}' +
    '.content {' +
    '  width: 740px !important;' +
    '  max-width: 740px !important;' +
    '  min-width: 0 !important;' +
    '  display: flex !important;' +
    '  gap: 28px !important;' +
    '  justify-content: flex-start !important;' +
    '  margin: 24px auto !important;' +
    '  padding: 0 !important;' +
    '  float: none !important;' +
    '}' +
    '.info_l { width: 224px !important; flex: 0 0 224px !important; margin: 0 !important; }' +
    '.cover_out, .info_l img.cover { width: 224px !important; height: 224px !important; }' +
    '.info_r { width: 488px !important; flex: 1 1 auto !important; margin: 0 !important; }' +
    '.info_r .btns { display: flex !important; flex-wrap: nowrap !important; gap: 8px !important; }' +
    '.info_r .btns > * { margin-right: 0 !important; padding: 0 16px !important; min-width: 0 !important; width: auto !important; white-space: nowrap !important; }' +
    '#lyric, .lyric {' +
    '  max-height: none !important;' +
    '  height: auto !important;' +
    '  overflow: visible !important;' +
    '}';
  document.head.appendChild(styleEl);

  for (const el of Array.from(document.body ? document.body.children : [])) {
    if (getComputedStyle(el).position === 'fixed') {
      el.style.display = 'none';
    }
  }

  const infoL = document.querySelector('.info_l');
  if (infoL) {
    const intrTxtEl = infoL.querySelector('.intr_txt');
    const emptyIntro = !intrTxtEl || /^暂无简介$/.test((intrTxtEl.textContent || '').trim()) || !(intrTxtEl.textContent || '').trim();
    for (const child of Array.from(infoL.children)) {
      const cls = typeof child.className === 'string' ? child.className : '';
      const txt = (child.textContent || '').trim();
      if (child.classList.contains('cover_out') || child.querySelector('img.cover')) continue;
      if (child.classList.contains('qrcode-container') || /下载/.test(txt)) {
        child.style.display = 'none';
        continue;
      }
      if (emptyIntro && (/\bintr\b|\bintr_txt\b/.test(cls) || txt === '专辑简介' || txt === '暂无简介')) {
        child.style.display = 'none';
      }
    }
  }

  const lrcBox = document.querySelector('#lyric') || document.querySelector('.lyric');
  const pNodes = lrcBox ? Array.from(lrcBox.querySelectorAll('p')) : [];
  let visibleLyrics = [];
  let ssrHasCredits = false;

  if (pNodes.length > 0) {
    const rawLines = pNodes.map(n => (n.textContent || '').trim());
    const sel = mmaSelectLyricIndices(rawLines, 10, 20);
    ssrHasCredits = sel.hasCredits;
    const activeSet = new Set(sel.keepSet);
    pNodes.forEach((node, idx) => {
      node.style.display = (activeSet.has(idx) && rawLines[idx]) ? 'block' : 'none';
    });
    const covEl = document.querySelector('.info_l img.cover');
    const nameEl = document.querySelector('.info_r .song_name, .song_name');
    const topY = Math.min(
      covEl ? covEl.getBoundingClientRect().top : Infinity,
      nameEl ? nameEl.getBoundingClientRect().top : Infinity
    );
    const vhLimit = (document.documentElement.clientHeight || window.innerHeight) - 48;
    const targetH = Math.min(720, vhLimit);
    for (let idx = sel.keepEnd; idx < pNodes.length; idx++) {
      if (Number.isFinite(topY) && lrcBox) {
        if (lrcBox.getBoundingClientRect().bottom - topY >= targetH) break;
      }
      const txt = rawLines[idx];
      if (activeSet.has(idx) || !txt || mmaIgnoreRe.test(txt)) continue;
      activeSet.add(idx);
      pNodes[idx].style.display = 'block';
    }
    visibleLyrics = rawLines.filter((txt, idx) => activeSet.has(idx) && Boolean(txt));
  } else if (lrcBox) {
    visibleLyrics = (lrcBox.innerText || '')
      .split(/\r?\n/)
      .map(s => s.trim())
      .filter(Boolean);
  }

  const titleEl = document.querySelector('.info_r .song_name, .song_name');
  const artistEl = document.querySelector('.info_r .artist_name, .artist_name');
  const infoEl = document.querySelector('.info_r .song_info, .song_info');
  const titleVisible = titleEl ? (titleEl.textContent || '').trim() : '';
  const artistVisible = artistEl ? (artistEl.textContent || '').trim() : '';
  const extraInfo = infoEl && (infoEl.textContent || '').trim() ? [(infoEl.textContent || '').trim()] : [];

  const rects = [];
  for (const sel of ['.info_l img.cover', '.info_r .song_name', '.info_r .artist_name', '.info_r .song_info', '.info_r .btns', '#lyric']) {
    const el = document.querySelector(sel);
    if (!el) continue;
    rects.push(el.getBoundingClientRect());
  }
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const vh = document.documentElement.clientHeight || window.innerHeight;
  const clip = mmaTightClip(rects, vw, vh, 24);
  if (!clip) return { error: 'no_kuwo_player_elements' };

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


def capture_kuwo_screenshot(
    browser: Any,
    song_id: str,
    *,
    output_format: str = "png",
    square_size: int = DEFAULT_SQUARE_SIZE,
    max_size_bytes: int = MAX_SCREENSHOT_BYTES,
) -> dict[str, Any]:
    """Render Kuwo Music's official play_detail page and capture a square core-player screenshot."""
    identifier = str(song_id or "").strip()
    if not identifier.isdigit():
        raise ValueError(f"Kuwo screenshot requires a numeric song_id, got: {song_id!r}")

    source_url = KUWO_SONG_URL.format(song_id=identifier)
    browser.set_viewport(KUWO_VIEWPORT_WIDTH, KUWO_VIEWPORT_HEIGHT, device_scale_factor=2.0)
    browser.navigate(source_url, timeout_s=25.0)
    hydration_timed_out = False
    try:
        browser.wait_for(
            "(() => { "
            "const bt = document.body ? (document.body.innerText || '') : ''; "
            f"if ({CAPTCHA_RE_JS}.test(bt)) return true; "
            "if (/抱歉，暂无相关数据/.test(bt)) return true; "
            "const song = document.querySelector('.info_r .song_name, .song_name'); "
            "const title = song ? (song.textContent || '').trim() : ''; "
            "const img = document.querySelector('.info_l img.cover, img.cover'); "
            "return Boolean(title) && Boolean(img && img.complete && img.naturalWidth > 0); "
            "})()",
            timeout_s=12.0,
            poll_s=0.25,
        )
    except TimeoutError:
        hydration_timed_out = True

    state = browser.evaluate(_STATE_INSPECT_JS) or {}
    title_raw = str(state.get("title") or "").strip()
    if state.get("hasCaptcha"):
        return {
            "status": "CAPTCHA_OR_LOGIN_REQUIRED",
            "platform": "kuwo",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "Kuwo page presented a verification challenge",
        }
    if state.get("unavailable") or not title_raw:
        return {
            "status": "DELISTED_OR_UNAVAILABLE",
            "platform": "kuwo",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "Kuwo track is unavailable or not found",
        }
    if not state.get("coverLoaded"):
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": "kuwo",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "Kuwo cover image failed to load before capture",
        }
    try:
        browser.wait_for(
            "(() => { "
            "const lrc = document.querySelector('#lyric') || document.querySelector('.lyric'); "
            "if (!lrc) return false; "
            "if (lrc.querySelectorAll('p').length > 0) return true; "
            "const txt = (lrc.innerText || '').trim(); "
            "return Boolean(txt) && !/^暂无歌词$/.test(txt); "
            "})()",
            timeout_s=4.0,
            poll_s=0.15,
        )
    except TimeoutError:
        hydration_timed_out = True
    time.sleep(0.2)

    framed = browser.evaluate(_build_kuwo_frame_js())
    if not isinstance(framed, dict) or framed.get("error"):
        err = framed.get("error") if isinstance(framed, dict) else json.dumps(framed)
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": "kuwo",
            "platform_id": identifier,
            "source_url": source_url,
            "error": f"Unable to locate Kuwo core elements: {err}",
        }

    raw_png = browser.capture_png(clip=framed["clip"])
    return build_capture_result(
        platform="kuwo",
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
