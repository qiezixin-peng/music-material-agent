from __future__ import annotations

import hashlib
import io
import re
import statistics
from pathlib import Path
from typing import Any

from PIL import Image, ImageStat


MAX_SCREENSHOT_BYTES = 10 * 1024 * 1024
DEFAULT_SQUARE_SIZE = 1000

IGNORED_CREDIT_LINE_PATTERN = re.compile(r"(?:滚动歌词|翻译贡献者|歌词贡献者)", re.I)
CREDIT_PATTERNS = re.compile(
    r"(?:作词|作曲|编曲|制作人?|出品人?|出品方|出品|发行|监制|混音师?|混音|录音师?|录音|母带|企划|策划|统筹|推广|和声|"
    r"唱片公司|版权|著作权|未经.*许可|"
    r"(?:^|[\s/\\])(?:词|曲)(?=[\s:：/\\]|Lyrics|Composed)[^:：\n]{0,20}[:：]|"
    r"(?:^|[\s/\\])(?:OP|SP)\s*[:：]|"
    r"\b(?:Lyricist|Composer|Arranger|Producer|Publisher)\b|"
    r"\b(?:Lyrics|Composed|Produced)\s*[:：])",
    re.I,
)
COPYRIGHT_PATTERNS = re.compile(
    r"(?:©|℗|版权|著作权|未经.*许可|唱片公司|出品方|出品人|发行公司|发行方|"
    r"(?:^|[\s/\\])(?:OP|SP)\s*[:：]|\bPublisher\b)",
    re.I,
)


def safe_song_stem(title: str | None, fallback: str) -> str:
    """Normalize a song title into a safe Windows/POSIX filename stem."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(title or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if len(cleaned) > 120:
        cleaned = cleaned[:120].rstrip(" .")
    return cleaned or re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(fallback or "track")).strip(" .") or "track"


def normalize_output_format(output_format: str) -> str:
    fmt = str(output_format or "png").strip().lstrip(".").casefold()
    if fmt == "jpg":
        return "jpg"
    if fmt == "jpeg":
        return "jpeg"
    if fmt == "png":
        return "png"
    raise ValueError("output_format must be one of: png, jpg, jpeg")


def resolve_output_path(
    output_dir: str | Path,
    title: str | None,
    ext: str,
    *,
    fallback_id: str,
    artist: str | None = None,
    reserved_paths: set[Path] | None = None,
) -> Path:
    """Resolve `<歌名>.<ext>` while avoiding silent overwrites inside a batch."""
    directory = Path(output_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    stem = safe_song_stem(title, fallback_id)
    candidates = [directory / f"{stem}.{ext}"]
    artist_stem = safe_song_stem(artist, "") if str(artist or "").strip() else ""
    if artist_stem and artist_stem != stem:
        candidates.append(directory / f"{stem}-{artist_stem}.{ext}")
    id_stem = safe_song_stem(fallback_id, "track")
    candidates.append(directory / f"{stem}-{id_stem}.{ext}")

    if reserved_paths is None:
        chosen = candidates[0]
    else:
        chosen = next((cand for cand in candidates if cand not in reserved_paths), candidates[-1])
        reserved_paths.add(chosen)
    return chosen


def _median_corner_color(img: Image.Image) -> tuple[int, int, int]:
    rgb = img.convert("RGB")
    w, h = rgb.size
    points = [(0, 0), (max(0, w - 1), 0), (0, max(0, h - 1)), (max(0, w - 1), max(0, h - 1))]
    samples = [rgb.getpixel(pt) for pt in points]
    return (
        int(statistics.median(c[0] for c in samples)),
        int(statistics.median(c[1] for c in samples)),
        int(statistics.median(c[2] for c in samples)),
    )


def _encode_jpeg(img: Image.Image, bg_color: tuple[int, int, int], quality: int) -> bytes:
    if img.mode in {"RGBA", "LA"} or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, bg_color)
        canvas.paste(rgba, mask=rgba.split()[-1])
        rgb = canvas
    else:
        rgb = img.convert("RGB")
    buf = io.BytesIO()
    rgb.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def finalize_square_image(
    raw_png: bytes,
    *,
    output_format: str = "png",
    square_size: int = DEFAULT_SQUARE_SIZE,
    max_size_bytes: int = MAX_SCREENSHOT_BYTES,
) -> tuple[bytes, str, int, int]:
    """Validate non-blank image, normalize to exact square without distortion, and enforce size limit."""
    fmt = normalize_output_format(output_format)
    size = max(200, min(int(square_size), 4096))
    with Image.open(io.BytesIO(raw_png)) as opened:
        opened.load()
        rgb_check = opened.convert("RGB")
        stddev = ImageStat.Stat(rgb_check).stddev
        if max(stddev) < 2.0:
            raise ValueError("Captured screenshot appears blank or solid color")

        bg_color = _median_corner_color(opened)
        w, h = opened.size
        if w != h:
            side = max(w, h)
            pad_mode = "RGBA" if opened.mode == "RGBA" else "RGB"
            fill = (*bg_color, 255) if pad_mode == "RGBA" else bg_color
            square = Image.new(pad_mode, (side, side), fill)
            base = opened if opened.mode == pad_mode else opened.convert(pad_mode)
            square.paste(base, ((side - w) // 2, (side - h) // 2))
        else:
            square = opened.copy()

        if square.size != (size, size):
            square = square.resize((size, size), Image.Resampling.LANCZOS)

        if fmt in {"jpg", "jpeg"}:
            for quality in (92, 86, 80, 72):
                encoded = _encode_jpeg(square, bg_color, quality)
                if len(encoded) <= max_size_bytes:
                    return encoded, fmt, size, size
            raise ValueError(f"JPEG screenshot exceeds {max_size_bytes} bytes")

        png_buf = io.BytesIO()
        square.save(png_buf, format="PNG", optimize=True)
        png_bytes = png_buf.getvalue()
        if len(png_bytes) <= max_size_bytes:
            return png_bytes, "png", size, size

        for quality in (92, 86, 80, 72):
            jpeg_bytes = _encode_jpeg(square, bg_color, quality)
            if len(jpeg_bytes) <= max_size_bytes:
                return jpeg_bytes, "jpg", size, size
        raise ValueError(f"Screenshot exceeds {max_size_bytes} bytes even after JPEG compression")


def validate_existing_screenshot(
    path: str | Path,
    *,
    output_format: str = "png",
    square_size: int = DEFAULT_SQUARE_SIZE,
    max_size_bytes: int = MAX_SCREENSHOT_BYTES,
) -> dict[str, Any] | None:
    """Validate an existing on-disk square screenshot for safe batch resume."""
    fmt = normalize_output_format(output_format)
    size = max(200, min(int(square_size), 4096))
    resolved = Path(path).resolve()
    if not resolved.is_file():
        return None
    try:
        file_size = resolved.stat().st_size
        if file_size <= 0 or file_size > max_size_bytes:
            return None
        raw = resolved.read_bytes()
        expected_pil = "PNG" if fmt == "png" else "JPEG"
        with Image.open(io.BytesIO(raw)) as opened:
            opened.load()
            actual_pil = str(opened.format or "").upper()
            width, height = opened.size
            if actual_pil != expected_pil or (width, height) != (size, size):
                return None
            stddev = ImageStat.Stat(opened.convert("RGB")).stddev
        if max(stddev) < 2.0:
            return None
        return {
            "path": str(resolved),
            "filename": resolved.name,
            "format": fmt,
            "width": width,
            "height": height,
            "is_square": True,
            "size_bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
    except Exception:
        return None


def assess_screenshot_completeness(
    *,
    title_visible: str,
    artist_visible: str,
    visible_lyrics: list[str],
    extra_text: str = "",
) -> dict[str, Any]:
    """Verify whether core audit elements (title, artist, songwriting credits) are visible."""
    has_title = bool(str(title_visible or "").strip())
    has_artist = bool(str(artist_visible or "").strip())
    credit_lines: list[str] = []
    filtered_lines: list[str] = []
    for line in visible_lyrics:
        text = str(line or "").strip()
        if not text or IGNORED_CREDIT_LINE_PATTERN.search(text):
            continue
        filtered_lines.append(text)
        if CREDIT_PATTERNS.search(text) or COPYRIGHT_PATTERNS.search(text):
            credit_lines.append(text)
    filtered_extra = "\n".join(
        ln.strip()
        for ln in str(extra_text or "").splitlines()
        if ln.strip() and not IGNORED_CREDIT_LINE_PATTERN.search(ln)
    )
    combined_credits = "\n".join(filtered_lines)
    combined_copyright = "\n".join([*filtered_lines, *([filtered_extra] if filtered_extra else [])])
    has_credits = bool(credit_lines) or bool(CREDIT_PATTERNS.search(combined_credits))
    has_copyright = bool(COPYRIGHT_PATTERNS.search(combined_copyright))

    missing: list[str] = []
    if not has_title:
        missing.append("title")
    if not has_artist:
        missing.append("artist")
    if not has_credits:
        missing.append("credits")

    status = "OK" if not missing else "SCREENSHOT_PARTIAL"
    return {
        "status": status,
        "has_title": has_title,
        "has_artist": has_artist,
        "has_credits": has_credits,
        "has_copyright": has_copyright,
        "visible_credits": credit_lines,
        "missing_fields": missing,
    }
