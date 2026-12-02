from __future__ import annotations

import json
import time
from typing import Any

from .common import CAPTCHA_RE_JS, COMMON_JS_HELPERS, build_capture_result
from .validator import DEFAULT_SQUARE_SIZE, MAX_SCREENSHOT_BYTES


NETEASE_SONG_URL = "https://music.163.com/#/song?id={song_id}"
NETEASE_VIEWPORT_WIDTH = 1280
NETEASE_VIEWPORT_HEIGHT = 1400

_STATE_INSPECT_JS = f"""
(() => {{
  const topText = document.body ? (document.body.innerText || '') : '';
  const f = document.querySelector('#g_iframe');
  let d = document;
  if (f) {{
    try {{ d = f.contentDocument || document; }} catch (e) {{ d = document; }}
  }}
  const bodyText = d.body ? (d.body.innerText || '') : topText;
  const em = d.querySelector('.m-lycifo .tit em, .m-lycifo .tit');
  const title = em ? (em.textContent || '').trim() : '';
  const img = d.querySelector('.m-lycifo .u-cover img, .m-lycifo .j-img');
  const coverLoaded = Boolean(img && img.complete && img.naturalWidth > 0);
  const hasCaptcha = {CAPTCHA_RE_JS}.test(bodyText) || {CAPTCHA_RE_JS}.test(topText);
  const unavailable = /很抱歉，你要查找的网页找不到|暂无此歌曲/.test(bodyText) || !title;
  return {{
    title,
    docTitle: d.title || document.title || '',
    coverLoaded,
    hasCaptcha,
    unavailable,
  }};
}})()
"""


def _build_netease_frame_js() -> str:
    return (
        "(() => {\n"
        + COMMON_JS_HELPERS
        + r"""
  const prevTop = document.getElementById('mma-ne-top-style');
  if (prevTop) prevTop.remove();
  const topStyle = document.createElement('style');
  topStyle.id = 'mma-ne-top-style';
  topStyle.textContent =
    'html, body { background: #ffffff !important; overflow: hidden !important; }' +
    '#g-topbar, .g-topbar, .m-top, .m-subnav, .g-btmbar, .m-btmbar, .m-layer, body > div[class*="layer"] { display: none !important; }' +
    '#g_iframe {' +
    '  position: fixed !important;' +
    '  top: 0 !important;' +
    '  left: 0 !important;' +
    '  width: 1280px !important;' +
    '  height: 1400px !important;' +
    '  border: 0 !important;' +
    '  margin: 0 !important;' +
    '  z-index: 9999 !important;' +
    '}';
  document.head.appendChild(topStyle);

  const f = document.querySelector('#g_iframe');
  const d = (f && f.contentDocument) ? f.contentDocument : document;
  const prevFrame = d.getElementById('mma-ne-frame-style');
  if (prevFrame) prevFrame.remove();

  const frameStyle = d.createElement('style');
  frameStyle.id = 'mma-ne-frame-style';
  frameStyle.textContent =
    'html, body, .g-bd4, .g-mn4, .g-mn4c, .g-wrap6 {' +
    '  background: #ffffff !important;' +
    '  border: none !important;' +
    '  margin: 0 auto !important;' +
    '  float: none !important;' +
    '}' +
    '.g-mn4 { width: 660px !important; padding: 24px 0 !important; }' +
    '.m-lycifo { width: 640px !important; margin: 0 auto !important; padding: 0 !important; }' +
    '.cvrwrap { width: 206px !important; height: auto !important; min-height: 0 !important; }' +
    '.cnt { width: 414px !important; }' +
    '#g_top, #g_nav, #g-topbar, .g-topbar, .m-top, .m-subnav,' +
    '.g-sd4, .n-cmt, .g-ft, .lrc-user, .cvrwrap .out, .cvrwrap .des,' +
    '#flag_ctrl, .crl, .m-back, .u-hd4, #user-operation { display: none !important; }' +
    '#flag_more { display: block !important; }' +
    '.mma-ne-line { font-size: 13px; line-height: 24px; color: #333333; word-break: break-word; }';
  d.head.appendChild(frameStyle);

  const lrc = d.querySelector('#lyric-content');
  const coverBoxEl = d.querySelector('.m-lycifo .u-cover-6') || d.querySelector('.m-lycifo .cvrwrap');
  const cntEl = d.querySelector('.m-lycifo .cnt');
  let visibleLyrics = [];
  let ssrHasCredits = false;
  if (lrc) {
    const flagMore = d.querySelector('#flag_more');
    if (flagMore) {
      flagMore.classList.remove('f-hide');
      flagMore.style.display = 'block';
    }
    const clone = lrc.cloneNode(true);
    for (const sel of ['#flag_ctrl', '.crl']) {
      for (const el of clone.querySelectorAll(sel)) el.remove();
    }
    clone.querySelectorAll('br').forEach(br => br.replaceWith('\n'));
    clone.querySelectorAll('div, p').forEach(el => {
      el.prepend('\n');
      el.append('\n');
    });
    const rawLines = (clone.textContent || '')
      .split(/\r?\n/)
      .map(s => s.trim())
      .filter(Boolean);
    const sel = mmaSelectLyricIndices(rawLines, 12, 22);
    ssrHasCredits = sel.hasCredits;
    const activeSet = new Set(sel.keepSet);
    const tailSet = new Set(sel.tailCopyright || []);
    if (rawLines.length > 0) {
      const lrcCss = getComputedStyle(lrc);
      lrc.textContent = '';
      let tailAnchor = null;
      const makeLineEl = (text) => {
        const row = d.createElement('div');
        row.className = 'mma-ne-line';
        row.style.fontFamily = lrcCss.fontFamily;
        row.textContent = text;
        return row;
      };
      for (let i = 0; i < rawLines.length; i++) {
        if (!activeSet.has(i) || !rawLines[i]) continue;
        const row = makeLineEl(rawLines[i]);
        if (tailSet.has(i) && !tailAnchor) tailAnchor = row;
        lrc.appendChild(row);
      }
      const vhLimit = (document.documentElement.clientHeight || window.innerHeight) - 48;
      const targetH = Math.min(610, vhLimit);
      const measureH = () => {
        const rs = [coverBoxEl, cntEl, lrc].filter(Boolean).map(el => el.getBoundingClientRect());
        return rs.length ? Math.max(...rs.map(r => r.bottom)) - Math.min(...rs.map(r => r.top)) : 0;
      };
      for (let idx = sel.keepEnd; idx < rawLines.length; idx++) {
        if (measureH() >= targetH) break;
        const txt = rawLines[idx];
        if (activeSet.has(idx) || !txt || mmaIgnoreRe.test(txt)) continue;
        activeSet.add(idx);
        const row = makeLineEl(txt);
        lrc.insertBefore(row, tailAnchor);
      }
    }
    visibleLyrics = rawLines.filter((txt, idx) => activeSet.has(idx) && Boolean(txt));
  } else {
    const noLrc = d.querySelector('.n-nolyric');
    if (noLrc && (noLrc.innerText || '').trim()) {
      visibleLyrics = [(noLrc.innerText || '').trim()];
    }
  }

  const em = d.querySelector('.m-lycifo .tit em');
  const tit = d.querySelector('.m-lycifo .tit');
  const titleVisible = em ? (em.textContent || '').trim() : (tit ? (tit.textContent || '').trim() : '');
  const desEls = Array.from(d.querySelectorAll('.m-lycifo .cnt .des'));
  const extraInfo = desEls.map(el => (el.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
  let artistVisible = '';
  for (const desc of extraInfo) {
    if (/^歌手\s*[：:]/.test(desc)) {
      artistVisible = desc.replace(/^歌手\s*[：:]\s*/, '').trim();
      break;
    }
  }

  const frameRect = f ? f.getBoundingClientRect() : { left: 0, top: 0 };
  const rects = [];
  for (const el of [coverBoxEl, cntEl, lrc]) {
    if (!el) continue;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) continue;
    rects.push({
      left: r.left + frameRect.left,
      top: r.top + frameRect.top,
      right: r.right + frameRect.left,
      bottom: r.bottom + frameRect.top,
      width: r.width,
      height: r.height,
    });
  }
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const vh = document.documentElement.clientHeight || window.innerHeight;
  const clip = mmaTightClip(rects, vw, vh, 24);
  if (!clip) return { error: 'no_netease_player_elements' };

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


def capture_netease_screenshot(
    browser: Any,
    song_id: str,
    *,
    output_format: str = "png",
    square_size: int = DEFAULT_SQUARE_SIZE,
    max_size_bytes: int = MAX_SCREENSHOT_BYTES,
) -> dict[str, Any]:
    """Render NetEase Cloud Music's official song page and capture a square core-player screenshot."""
    identifier = str(song_id or "").strip()
    if not identifier.isdigit():
        raise ValueError(f"NetEase screenshot requires a numeric song_id, got: {song_id!r}")

    source_url = NETEASE_SONG_URL.format(song_id=identifier)
    browser.set_viewport(NETEASE_VIEWPORT_WIDTH, NETEASE_VIEWPORT_HEIGHT, device_scale_factor=2.0)
    browser.navigate(source_url, timeout_s=25.0)
    hydration_timed_out = False
    try:
        browser.wait_for(
            "(() => { "
            f"const targetId = {json.dumps(identifier)}; "
            "const f = document.querySelector('#g_iframe'); "
            "let d = null; "
            "try { d = f && f.contentDocument ? f.contentDocument : null; } catch (e) { return false; } "
            "if (!d || !d.body) return false; "
            "const bt = (d.body.innerText || ''); "
            f"if ({CAPTCHA_RE_JS}.test(bt)) return true; "
            "const ifHref = (d.location && d.location.href) || ''; "
            "if (!ifHref.includes('id=' + targetId) && !/很抱歉，你要查找的网页找不到|暂无此歌曲/.test(bt)) return false; "
            "if (/很抱歉，你要查找的网页找不到|暂无此歌曲/.test(bt)) return true; "
            "const tit = d.querySelector('.m-lycifo .tit'); "
            "const title = tit ? (tit.textContent || '').trim() : ''; "
            "const img = d.querySelector('.m-lycifo .u-cover img, .m-lycifo .j-img'); "
            "const coverOk = Boolean(img && img.complete && img.naturalWidth > 0); "
            "const lrc = d.querySelector('#lyric-content'); "
            "const lrcSid = lrc ? (lrc.getAttribute('data-song-id') || '') : ''; "
            "if (lrc && lrcSid && lrcSid !== targetId) return false; "
            "const noLrc = d.querySelector('.n-nolyric'); "
            "return Boolean(title) && coverOk && (Boolean(lrc && (lrc.innerText || '').trim()) || Boolean(noLrc)); "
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
            "platform": "netease",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "NetEase Cloud Music presented a verification challenge",
        }
    if state.get("unavailable") or not title_raw:
        return {
            "status": "DELISTED_OR_UNAVAILABLE",
            "platform": "netease",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "NetEase track is unavailable or not found",
        }
    if not state.get("coverLoaded"):
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": "netease",
            "platform_id": identifier,
            "source_url": source_url,
            "error": "NetEase cover image failed to load before capture",
        }
    time.sleep(0.2)

    framed = browser.evaluate(_build_netease_frame_js())
    if not isinstance(framed, dict) or framed.get("error"):
        err = framed.get("error") if isinstance(framed, dict) else json.dumps(framed)
        return {
            "status": "SCREENSHOT_FAILED",
            "platform": "netease",
            "platform_id": identifier,
            "source_url": source_url,
            "error": f"Unable to locate NetEase core elements: {err}",
        }

    raw_png = browser.capture_png(clip=framed["clip"])
    return build_capture_result(
        platform="netease",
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
