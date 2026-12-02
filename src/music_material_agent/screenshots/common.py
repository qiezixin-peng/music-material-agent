from __future__ import annotations

import hashlib
from typing import Any

from .validator import (
    DEFAULT_SQUARE_SIZE,
    MAX_SCREENSHOT_BYTES,
    assess_screenshot_completeness,
    finalize_square_image,
)

CAPTCHA_RE_JS = r"/(?:安全验证|验证码|滑块验证|请完成验证|人机验证|访问受限)/"
IGNORE_RE_JS = r"/(?:滚动歌词|翻译贡献者|歌词贡献者|贡献滚动歌词)/i"
CREDIT_RE_JS = (
    r"/(?:作词|作曲|编曲|制作人?|出品人?|出品方|出品|发行|监制|混音师?|混音|录音师?|录音|"
    r"母带|企划|策划|统筹|推广|和声|合声|吉他|贝斯|鼓|键盘|弦乐|唱片公司|版权|著作权|未经.*许可|"
    r"(?:^|[\s\/\\])(?:词|曲)(?=[\s:：\/\\]|Lyrics|Composed)[^:：\n]{0,20}[:：]|"
    r"(?:^|[\s\/\\])(?:OP|SP)\s*[:：]|"
    r"\b(?:Lyricist|Composer|Arranger|Producer|Publisher)\b|"
    r"\b(?:Lyrics|Composed|Produced)\s*[:：])/i"
)
COPYRIGHT_RE_JS = (
    r"/(?:©|℗|版权|著作权|未经.*许可|唱片公司|出品方|出品人|发行公司|发行方|"
    r"(?:^|[\s\/\\])(?:OP|SP)\s*[:：]|\bPublisher\b)/i"
)

COMMON_JS_HELPERS = f"""
const mmaCaptchaRe = {CAPTCHA_RE_JS};
const mmaIgnoreRe = {IGNORE_RE_JS};
const mmaCreditRe = {CREDIT_RE_JS};
const mmaCopyrightRe = {COPYRIGHT_RE_JS};

const mmaSelectLyricIndices = (lines, minVisible = 10, maxVisible = 22) => {{
  let lastHeadCreditIdx = -1;
  let nonCreditStreak = 0;
  const headLimit = Math.min(lines.length, 24);
  for (let i = 0; i < headLimit; i++) {{
    const txt = (lines[i] || '').trim();
    if (!txt) continue;
    if (mmaIgnoreRe.test(txt)) {{
      if (lastHeadCreditIdx >= 0) break;
      continue;
    }}
    if (mmaCreditRe.test(txt) || mmaCopyrightRe.test(txt)) {{
      lastHeadCreditIdx = i;
      nonCreditStreak = 0;
    }} else if (lastHeadCreditIdx >= 0) {{
      nonCreditStreak += 1;
      if (nonCreditStreak >= 3) break;
    }}
  }}

  const tailCopyright = [];
  const tailStart = Math.max(lastHeadCreditIdx + 1, lines.length - 8);
  for (let i = tailStart; i < lines.length; i++) {{
    const txt = (lines[i] || '').trim();
    if (!txt || mmaIgnoreRe.test(txt)) continue;
    if (mmaCopyrightRe.test(txt)) {{
      tailCopyright.push(i);
      if (tailCopyright.length >= 4) break;
    }}
  }}

  const keepEnd = lastHeadCreditIdx >= 0
    ? Math.min(Math.max(lastHeadCreditIdx + 4, minVisible), maxVisible, lines.length)
    : Math.min(minVisible, lines.length);
  const keepSet = new Set();
  for (let i = 0; i < keepEnd; i++) keepSet.add(i);
  for (const idx of tailCopyright) keepSet.add(idx);
  return {{
    lastHeadCreditIdx,
    tailCopyright,
    keepEnd,
    keepSet,
    hasCredits: lastHeadCreditIdx >= 0 || tailCopyright.length > 0,
  }};
}};

const mmaTightClip = (rects, vw, vh, pad = 24) => {{
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const r of rects) {{
    if (!r || r.width <= 0 || r.height <= 0) continue;
    minX = Math.min(minX, r.left);
    minY = Math.min(minY, r.top);
    maxX = Math.max(maxX, r.right);
    maxY = Math.max(maxY, r.bottom);
  }}
  if (!Number.isFinite(minX)) return null;
  const x = Math.max(0, Math.floor(minX - pad));
  const y = Math.max(0, Math.floor(minY - pad));
  const maxR = Math.min(vw, Math.ceil(maxX + pad));
  const maxB = Math.min(vh, Math.ceil(maxY + pad));
  return {{ x, y, width: Math.max(1, maxR - x), height: Math.max(1, maxB - y), scale: 1 }};
}};

const mmaSquareClip = (rects, vw, vh, pad = 36) => {{
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const r of rects) {{
    if (!r || r.width <= 0 || r.height <= 0) continue;
    minX = Math.min(minX, r.left);
    minY = Math.min(minY, r.top);
    maxX = Math.max(maxX, r.right);
    maxY = Math.max(maxY, r.bottom);
  }}
  if (!Number.isFinite(minX)) return null;
  const contentW = maxX - minX + pad * 2;
  const contentH = maxY - minY + pad * 2;
  let side = Math.ceil(Math.max(contentW, contentH));
  side = Math.min(side, vw, vh);
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;
  let x = Math.round(cx - side / 2);
  let y = Math.round(cy - side / 2);
  x = Math.max(0, Math.min(x, vw - side));
  y = Math.max(0, Math.min(y, vh - side));
  return {{ x, y, width: side, height: side, scale: 1 }};
}};
"""


def build_capture_result(
    *,
    platform: str,
    platform_id: str,
    source_url: str,
    raw_png: bytes,
    title_visible: str,
    artist_visible: str,
    visible_lyrics: list[str],
    extra_text: str = "",
    title_fallback: str = "",
    output_format: str = "png",
    square_size: int = DEFAULT_SQUARE_SIZE,
    max_size_bytes: int = MAX_SCREENSHOT_BYTES,
    hydration_timed_out: bool = False,
    ssr_has_credits: bool = False,
) -> dict[str, Any]:
    """Normalize raw screenshot PNG to square bytes and evaluate completeness metadata."""
    image_bytes, actual_ext, width, height = finalize_square_image(
        raw_png,
        output_format=output_format,
        square_size=square_size,
        max_size_bytes=max_size_bytes,
    )
    completeness = assess_screenshot_completeness(
        title_visible=title_visible,
        artist_visible=artist_visible,
        visible_lyrics=visible_lyrics,
        extra_text=extra_text,
    )
    digest = hashlib.sha256(image_bytes).hexdigest()
    return {
        **completeness,
        "platform": platform,
        "platform_id": platform_id,
        "source_url": source_url,
        "title_raw": (title_visible or title_fallback).strip() or None,
        "artists_raw": artist_visible.strip() or None,
        "visible_lyrics": list(visible_lyrics),
        "hydration_timed_out": hydration_timed_out,
        "ssr_has_credits": ssr_has_credits,
        "image_bytes": image_bytes,
        "format": actual_ext,
        "width": width,
        "height": height,
        "is_square": width == height,
        "size_bytes": len(image_bytes),
        "sha256": digest,
    }
