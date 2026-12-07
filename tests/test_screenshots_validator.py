from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from music_material_agent.constants import PLATFORMS
import music_material_agent.screenshots.service as shot_service_mod
from music_material_agent.screenshots import (
    PLATFORM_CAPTURERS,
    capture_player_screenshot,
    validate_existing_screenshot,
)
from music_material_agent.screenshots.service import _infer_url_platform
from music_material_agent.screenshots.validator import (
    assess_screenshot_completeness,
    finalize_square_image,
    normalize_output_format,
    resolve_output_path,
    safe_song_stem,
)


def _sample_png_bytes(width: int = 800, height: int = 800, *, solid: bool = False) -> bytes:
    img = Image.new("RGB", (width, height), (28, 36, 48))
    if not solid:
        draw = ImageDraw.Draw(img)
        draw.rectangle((80, 80, width - 80, height - 180), fill=(215, 200, 170))
        draw.rectangle((140, height - 140, width - 140, height - 60), fill=(245, 245, 245))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _DummyBrowser:
    def __enter__(self) -> "_DummyBrowser":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


@pytest.mark.parametrize(
    ("url", "expected_platform"),
    [
        ("https://www.qishui.com/track/7603249217210238977", "soda"),
        ("https://music.douyin.com/qishui/share/track?track_id=7603249217210238977", "soda"),
        ("https://qishui.douyin.com/s/abc123/", "soda"),
        ("https://y.qq.com/n/ryqq_v2/songDetail/0038nIbd0MFyZG", "qq"),
        ("https://c6.y.qq.com/base/fcgi-bin/u?__=abc123", "qq"),
        ("https://music.163.com/#/song?id=186016", "netease"),
        ("https://www.kuwo.cn/play_detail/550931654", "kuwo"),
        ("https://www.kugou.com/mixsong/ekv6a248.html", "kugou"),
    ],
)
def test_infer_url_platform_accepts_valid_urls(url: str, expected_platform: str) -> None:
    assert _infer_url_platform(url) == expected_platform


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "   ",
        "not-a-url",
        "123456",
        "ftp://y.qq.com/n/ryqq_v2/songDetail/0038nIbd0MFyZG",
        "https://example.com/song/123",
        "https://music.163.com/#/unknown?id=186016",
    ],
)
def test_infer_url_platform_rejects_invalid_urls_without_raising(bad_url: str) -> None:
    assert _infer_url_platform(bad_url) is None


@pytest.mark.parametrize(
    ("target", "platform_arg", "expected_platform"),
    [
        ("https://www.qishui.com/track/7603249217210238977", None, "soda"),
        ("https://y.qq.com/n/ryqq_v2/songDetail/0038nIbd0MFyZG", None, "qq"),
        ("https://music.163.com/#/song?id=186016", None, "netease"),
        ("https://www.kuwo.cn/play_detail/550931654", None, "kuwo"),
        ("https://www.kugou.com/mixsong/ekv6a248.html", None, "kugou"),
        ("7603249217210238977", "soda", "soda"),
        ("0038nIbd0MFyZG", " QQ ", "qq"),
        ("186016", "NetEase", "netease"),
        ("550931654", "kuwo", "kuwo"),
        ("ekv6a248", "kugou", "kugou"),
    ],
)
def test_capture_player_screenshot_valid_platforms_and_urls_pass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    target: str,
    platform_arg: str | None,
    expected_platform: str,
) -> None:
    assert set(PLATFORM_CAPTURERS) == set(PLATFORMS)
    sample_bytes = _sample_png_bytes(1000, 1000)

    def _ok_capturer(_browser: Any, pid: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "status": "OK",
            "platform": expected_platform,
            "platform_id": pid,
            "title_raw": f"Song-{pid}",
            "artists_raw": "Artist",
            "image_bytes": sample_bytes,
            "format": "png",
            "width": 1000,
            "height": 1000,
            "is_square": True,
            "size_bytes": len(sample_bytes),
            "sha256": "deadbeef",
        }

    monkeypatch.setitem(PLATFORM_CAPTURERS, expected_platform, _ok_capturer)

    result = capture_player_screenshot(
        target,
        tmp_path,
        platform=platform_arg,
        browser=_DummyBrowser(),
    )
    assert result["status"] == "OK"
    assert result["platform"] == expected_platform
    assert Path(result["path"]).is_file()


@pytest.mark.parametrize("bad_platform", ["spotify", "apple_music", "youtube", "unknown_platform"])
def test_capture_player_screenshot_invalid_platform_returns_explicit_failure(
    tmp_path: Path, bad_platform: str
) -> None:
    result = capture_player_screenshot(
        "123456",
        tmp_path,
        platform=bad_platform,
        browser=_DummyBrowser(),
    )
    assert result["status"] == "UNSUPPORTED_PLATFORM"
    assert result["platform"] == bad_platform
    assert result["platform_id"] == "123456"
    assert isinstance(result.get("error"), str) and result["error"].strip()


@pytest.mark.parametrize(
    ("bad_target", "platform_arg"),
    [
        ("", None),
        ("   ", None),
        ("raw_song_id_without_platform", None),
        ("raw_song_id_blank_platform", ""),
        ("raw_song_id_whitespace_platform", "   "),
        ("https://example.com/song/123", None),
        ("https://example.com/song/123", "qq"),
        ("ftp://y.qq.com/n/ryqq_v2/songDetail/0038nIbd0MFyZG", None),
        ("https://y.qq.com/n/ryqq_v2/albumDetail/002qcJuX3lO3EZ", None),
        ("https://music.163.com/#/artist?id=6452", None),
        ("https://www.kuwo.cn/singer_detail/336", None),
    ],
)
def test_capture_player_screenshot_invalid_url_or_missing_platform_returns_failure_no_exception(
    tmp_path: Path,
    bad_target: str,
    platform_arg: str | None,
) -> None:
    result = capture_player_screenshot(
        bad_target,
        tmp_path,
        platform=platform_arg,
        browser=_DummyBrowser(),
    )
    assert result["status"] == "SCREENSHOT_FAILED"
    assert result.get("retryable") is False
    assert isinstance(result.get("error"), str) and result["error"].strip()


def test_capture_player_screenshot_rejects_bad_short_link_and_bad_format_without_raising(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _broken_short_link(_url: str) -> str:
        raise ValueError("Short link resolution failed")

    monkeypatch.setattr(shot_service_mod, "resolve_soda_short_link", _broken_short_link)

    short_res = capture_player_screenshot(
        "https://qishui.douyin.com/s/badlink/",
        tmp_path,
        browser=_DummyBrowser(),
    )
    assert short_res["status"] == "SCREENSHOT_FAILED"
    assert short_res["retryable"] is False
    assert "Short link resolution failed" in short_res["error"]

    fmt_res = capture_player_screenshot(
        "https://y.qq.com/n/ryqq_v2/songDetail/0038nIbd0MFyZG",
        tmp_path,
        output_format="bmp",
        browser=_DummyBrowser(),
    )
    assert fmt_res["status"] == "SCREENSHOT_FAILED"
    assert fmt_res["retryable"] is False
    assert "output_format" in fmt_res["error"]


def test_capture_player_screenshot_invalid_platform_song_id_returns_failure(tmp_path: Path) -> None:
    bad_qq = capture_player_screenshot("bad/id", tmp_path, platform="qq", browser=_DummyBrowser())
    assert bad_qq["status"] == "SCREENSHOT_FAILED"
    assert bad_qq["platform"] == "qq"
    assert "QQ screenshot" in bad_qq["error"]

    bad_ne = capture_player_screenshot("not-numeric", tmp_path, platform="netease", browser=_DummyBrowser())
    assert bad_ne["status"] == "SCREENSHOT_FAILED"
    assert bad_ne["platform"] == "netease"
    assert "numeric song_id" in bad_ne["error"]


def test_validate_existing_screenshot_accepts_valid_and_rejects_invalid_files(tmp_path: Path) -> None:
    ok_png = tmp_path / "valid.png"
    ok_png.write_bytes(_sample_png_bytes(1000, 1000))
    meta = validate_existing_screenshot(ok_png, output_format="png", square_size=1000)
    assert meta is not None
    assert meta["format"] == "png"
    assert meta["is_square"] is True
    assert (meta["width"], meta["height"]) == (1000, 1000)
    assert len(meta["sha256"]) == 64

    assert validate_existing_screenshot(tmp_path / "does_not_exist.png") is None
    assert validate_existing_screenshot(tmp_path) is None

    empty_file = tmp_path / "empty.png"
    empty_file.write_bytes(b"")
    assert validate_existing_screenshot(empty_file) is None

    corrupt_file = tmp_path / "corrupt.png"
    corrupt_file.write_bytes(b"<html>502 Bad Gateway</html>")
    assert validate_existing_screenshot(corrupt_file) is None

    blank_file = tmp_path / "blank.png"
    blank_file.write_bytes(_sample_png_bytes(1000, 1000, solid=True))
    assert validate_existing_screenshot(blank_file) is None

    wrong_size = tmp_path / "small.png"
    wrong_size.write_bytes(_sample_png_bytes(500, 500))
    assert validate_existing_screenshot(wrong_size, square_size=1000) is None

    assert validate_existing_screenshot(ok_png, output_format="jpg", square_size=1000) is None
    assert validate_existing_screenshot(ok_png, max_size_bytes=16) is None


def test_validator_helpers_completeness_and_normalization(tmp_path: Path) -> None:
    assert normalize_output_format(".PNG") == "png"
    assert normalize_output_format("jpg") == "jpg"
    with pytest.raises(ValueError, match="output_format"):
        normalize_output_format("webp")

    assert safe_song_stem('Test: Song/Name?* ', "fallback") == "Test_ Song_Name_"
    assert safe_song_stem("...", "track_1") == "track_1"

    reserved: set[Path] = set()
    p1 = resolve_output_path(tmp_path, "Song", "png", fallback_id="1", artist="Artist", reserved_paths=reserved)
    p2 = resolve_output_path(tmp_path, "Song", "png", fallback_id="2", artist="Artist", reserved_paths=reserved)
    assert p1 != p2

    data, ext, w, h = finalize_square_image(_sample_png_bytes(800, 500), output_format="png", square_size=1000)
    assert ext == "png" and (w, h) == (1000, 1000) and len(data) > 0

    with pytest.raises(ValueError, match="blank or solid"):
        finalize_square_image(_sample_png_bytes(600, 600, solid=True))

    ok = assess_screenshot_completeness(
        title_visible="晴天",
        artist_visible="周杰伦",
        visible_lyrics=["作词：周杰伦", "作曲：周杰伦"],
    )
    assert ok["status"] == "OK"
    assert ok["missing_fields"] == []

    partial = assess_screenshot_completeness(
        title_visible="",
        artist_visible="周杰伦",
        visible_lyrics=["滚动歌词贡献者：tester", "第一句歌词"],
    )
    assert partial["status"] == "SCREENSHOT_PARTIAL"
    assert partial["missing_fields"] == ["title", "credits"]
