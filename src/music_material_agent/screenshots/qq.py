from __future__ import annotations

import json
import re
import time
from typing import Any

from .common import CAPTCHA_RE_JS, COMMON_JS_HELPERS, build_capture_result
from .validator import DEFAULT_SQUARE_SIZE, MAX_SCREENSHOT_BYTES


QQ_SONG_DETAIL_URL = "https://y.qq.com/n/ryqq_v2/songDetail/{song_id}"
QQ_VIEWPORT_WIDTH = 1280
QQ_VIEWPORT_HEIGHT = 1400

_VALID_QQ_ID = re.compile(r"^[A-Za-z0-9_-]+$")

_STATE_INSPECT_JS = f"""
(() => {{
  const bodyText = document.body ? (document.body.innerText || '') : '';
  const h1 = document.querySelector('h1.data__name_txt');
  const title = h1 ? (h1.textContent || '').trim() : '';
  const img = document.querySelector('.data__photo');
  const coverLoaded = Boolean(img && img.complete && img.naturalWidth > 0);
  const hasCaptcha = {CAPTCHA_RE_JS}.test(bodyText);
  const unavailable = window.location.href.includes('/notfound')
    || /没有找到相关内容/.test(bodyText)
    || !title;
  return {{
    title,
    docTitle: document.title || '',
    coverLoaded,
    hasCaptcha,
    unavailable,
  }};
}})()
"""


def _build_qq_frame_js() -> str:
    return (
        "(() => {\n"
        + COMMON_JS_HELPERS
        + r"""
  const prevStyle = document.getElementById('mma-qq-frame-style');
  if (prevStyle) prevStyle.remove();

  const styleEl = document.createElement('style');
  styleEl.id = 'mma-qq-frame-style';
  styleEl.textContent =
    'html, body, #app, .main { background: #ffffff !important; }' +
    '.mod_header, .detail_layout__other, .mod_comment, .footer,' +
    '.popup_guide, .mod_fixed_bar, .btn_bottom_top, .btn_bottom_report, .btn_bottom_feedback, .btn_bottom_player, .btn_copy,' +
    '.lyric__cont .c_tx_highlight, body > div[class*="popup"], body > div[class*="dialog"] {' +
    '  display: none !important;' +
    '}' +
    '.main { padding: 24px 0 !important; margin: 0 auto !important; width: 740px !important; max-width: 740px !important; }' +
    '.mod_data {' +
    '  width: 740px !important;' +
    '  max-width: 740px !important;' +
    '  padding-left: 254px !important;' +
    '  height: auto !important;' +
    '  min-height: 224px !important;' +
    '  box-sizing: border-box !important;' +
    '  margin: 0 0 20px !important;' +
    '  float: none !important;' +
    '}' +
    '.data__cover, .data__photo { width: 224px !important; height: 224px !important; left: 0 !important; top: 0 !important; }' +
    '.data__cont { width: 486px !important; max-width: 486px !important; height: auto !important; }' +
    '.data__info { width: 486px !important; max-width: 486px !important; height: auto !important; overflow: hidden !important; }' +
    '.data_info__item_song { width: 235px !important; }' +
    '.data__actions {' +
    '  position: static !important;' +
    '  top: auto !important;' +
    '  right: auto !important;' +
    '  left: auto !important;' +
    '  bottom: auto !important;' +
    '  clear: both !important;' +
    '  margin-top: 12px !important;' +
    '  width: 486px !important;' +
    '  max-width: 486px !important;' +
    '  display: flex !important;' +
    '  flex-wrap: nowrap !important;' +
    '  align-items: center !important;' +
    '  gap: 6px !important;' +
    '  white-space: nowrap !important;' +
    '}' +
    '.data__actions a, .data__actions button {' +
    '  min-width: 0 !important;' +
    '  width: auto !important;' +
    '  height: 34px !important;' +
    '  line-height: 34px !important;' +
    '  padding: 0 10px !important;' +
    '  margin: 0 !important;' +
    '  font-size: 13px !important;' +
    '  float: none !important;' +
    '  flex: 0 0 auto !important;' +
    '}' +
    '.detail_layout, .detail_layout__main, .mod_lyric {' +
    '  width: 740px !important;' +
    '  max-width: 740px !important;' +
    '  margin: 0 !important;' +
    '  float: none !important;' +
    '}' +
    '.lyric__cont_box {' +
    '  max-height: none !important;' +
    '  height: auto !important;' +
    '  overflow: visible !important;' +
    '}';
  document.head.appendChild(styleEl);

  const lrcBox = document.querySelector('.lyric__cont_box');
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
    const topEl = document.querySelector('.mod_data');
    const botEl = document.querySelector('.mod_lyric');
    const vhLimit = (document.documentElement.clientHeight || window.innerHeight) - 48;
    const targetH = Math.min(720, vhLimit);
    for (let idx = sel.keepEnd; idx < pNodes.length; idx++) {
      if (topEl && botEl) {
        const curH = botEl.getBoundingClientRect().bottom - topEl.getBoundingClientRect().top;
        if (curH >= targetH) break;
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

  const titleEl = document.querySelector('h1.data__name_txt');
  const singerEls = Array.from(document.querySelectorAll('.data__singer_txt'));
  const titleVisible = titleEl ? (titleEl.textContent || '').trim() : '';
  const artistVisible = singerEls
    .map(el => (el.textContent || '').trim())
    .filter(Boolean)
    .join(' / ');
  const extraInfo = Array.from(document.querySelectorAll('.data_info__item_song'))
    .map(el => (el.textContent || '').trim())
    .filter(Boolean);

  const rects = [];
  for (const sel of ['.mod_data', '.data__cover', '.data__cont', '.data__actions', '.mod_lyric']) {
    const el = document.querySelector(sel);
    if (!el) continue;
    rects.push(el.getBoundingClientRect());
  }
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const vh = document.documentElement.clientHeight || window.innerHeight;
  const clip = mmaTightClip(rects, vw, vh, 24);
  if (!clip) return { error: 'no_qq_player_elements' };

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


def capture_qq_screenshot(
    browser: Any,
    song_id: str,
    *,
    output_format: str = "png",
    square_size: int = DEFAULT_SQUARE_SIZE,
    max_size_bytes: int = MAX_SCREENSHOT_BYTES,
) -> dict[str, Any]:
    """Render QQ Music's official songDetail page and capture a square core-player screenshot."""
    identifier = str(song_id or "").strip()
    if not identifier or not _VALID_QQ_ID.fullmatch(identifier):
        raise ValueError(f"QQ screenshot requires a valid songmid or numeric songid, got: {song_id!r}")

    source_url = QQ_SONG_DETAIL_URL.format(song_id=identifier)
    browser.set_viewport(QQ_VIEWPORT_WIDTH, QQ_VIEWPORT_HEIGHT, device_scale_factor=2.0)
    browser.navigate(source_url, timeout_s=25.0)
    hydration_timed_out = False
    try:
        browser.wait_for(
            "(() => { "
            "const bt = document.body ? (document.body.innerText || '') : ''; "
            f"if ({CAPTCHA_RE_JS}.test(bt)) return true; "
            "if (window.location.href.includes('/notfound') || /没有找到相关内容/.test(bt)) return true; "
            "const h1 = document.querySelector('h1.data__name_txt'); "
            "const title = h1 ? (h1.textContent || '').trim() : ''; "
            "const img = document.querySelector('.data__photo'); "
            "const coverOk = Boolean(img && img.complete && img.naturalWidth > 0); "
            "return Boolean(title) && coverOk; "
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
            "platform": "qq",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "QQ Music page presented a verification challenge",
        }
    if state.get("unavailable") or not title_raw:
        return {
            "status": "DELISTED_OR_UNAVAILABLE",
            "platform": "qq",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "QQ Music track is unavailable or not found",
        }
    if not state.get("coverLoaded"):
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": "qq",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "QQ Music cover image failed to load before capture",
        }
    try:
        browser.wait_for(
            "(() => { "
            "const lrc = document.querySelector('.lyric__cont_box'); "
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

    framed = browser.evaluate(_build_qq_frame_js())
    if not isinstance(framed, dict) or framed.get("error"):
        err = framed.get("error") if isinstance(framed, dict) else json.dumps(framed)
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": "qq",
            "platform_id": identifier,
            "source_url": source_url,
            "error": f"Unable to locate QQ Music core elements: {err}",
        }

    raw_png = browser.capture_png(clip=framed["clip"])
    return build_capture_result(
        platform="qq",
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
