from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from music_material_agent.exporter import FIELDS
from music_material_agent.screenshots import (
    capture_player_screenshot,
    capture_player_screenshots_batch,
)
from music_material_agent.screenshots.soda import _build_frame_js, capture_soda_screenshot
from music_material_agent.screenshots.validator import (
    assess_screenshot_completeness,
    finalize_square_image,
    resolve_output_path,
    safe_song_stem,
)


def _sample_png_bytes(width: int = 800, height: int = 600) -> bytes:
    img = Image.new("RGB", (width, height), (36, 48, 32))
    draw = ImageDraw.Draw(img)
    draw.rectangle((120, 60, width - 120, height - 180), fill=(210, 195, 160))
    draw.rectangle((160, height - 140, width - 160, height - 90), fill=(245, 245, 245))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeBrowser:
    def __init__(self, *, state: dict[str, Any], framed: dict[str, Any], raw_png: bytes | None = None) -> None:
        self.state = state
        self.framed = framed
        self.raw_png = raw_png or _sample_png_bytes(800, 640)
        self.navigated: list[str] = []
        self.viewports: list[tuple[int, int]] = []

    def __enter__(self) -> "_FakeBrowser":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def set_viewport(self, width: int, height: int, *, device_scale_factor: float = 2.0) -> None:
        self.viewports.append((width, height))

    def navigate(self, url: str, *, timeout_s: float = 25.0) -> None:
        self.navigated.append(url)

    def wait_for(self, predicate_js: str, *, timeout_s: float = 15.0, poll_s: float = 0.25) -> bool:
        return True

    def evaluate(self, expression: str) -> Any:
        if "hasCaptcha" in expression:
            return self.state
        return self.framed

    def capture_png(self, clip: dict[str, float] | None = None) -> bytes:
        return self.raw_png


def test_safe_song_stem_and_output_path_naming(tmp_path: Path) -> None:
    assert safe_song_stem('一抹春妆: 赴/春光? ', "123") == "一抹春妆_ 赴_春光_"
    assert safe_song_stem("   ...", "fallback_1") == "fallback_1"

    reserved: set[Path] = set()
    p1 = resolve_output_path(tmp_path, "云端梦境", "png", fallback_id="1", artist="汪居北", reserved_paths=reserved)
    p2 = resolve_output_path(tmp_path, "云端梦境", "png", fallback_id="2", artist="另一歌手", reserved_paths=reserved)
    p3 = resolve_output_path(tmp_path, "云端梦境", "png", fallback_id="3", artist="另一歌手", reserved_paths=reserved)

    assert p1 == (tmp_path / "云端梦境.png").resolve()
    assert p2 == (tmp_path / "云端梦境-另一歌手.png").resolve()
    assert p3 == (tmp_path / "云端梦境-3.png").resolve()


def test_finalize_square_image_centers_rejects_blank_and_enforces_size() -> None:
    data, ext, width, height = finalize_square_image(_sample_png_bytes(800, 520), output_format="png", square_size=1000)
    assert ext == "png"
    assert (width, height) == (1000, 1000)
    with Image.open(io.BytesIO(data)) as out:
        assert out.size == (1000, 1000)

    # Reject blank / solid image
    solid = Image.new("RGB", (600, 600), (18, 18, 18))
    sbuf = io.BytesIO()
    solid.save(sbuf, format="PNG")
    with pytest.raises(ValueError, match="blank or solid"):
        finalize_square_image(sbuf.getvalue(), square_size=1000)

    # Automatic JPEG fallback when PNG limit is tighter than PNG output
    fb_data, fb_ext, fb_w, fb_h = finalize_square_image(
        _sample_png_bytes(900, 900), output_format="png", square_size=1000, max_size_bytes=20000
    )
    assert fb_ext in {"png", "jpg"}
    assert len(fb_data) <= 20000
    assert (fb_w, fb_h) == (1000, 1000)


def test_assess_screenshot_completeness() -> None:
    full = assess_screenshot_completeness(
        title_visible="一抹春妆赴春光",
        artist_visible="姜南溪",
        visible_lyrics=["作词：搞什么音乐\\山踏崹", "作曲：搞什么音乐\\Leicha"],
    )
    assert full["status"] == "OK"
    assert full["has_credits"] is True
    assert full["missing_fields"] == []

    multi = assess_screenshot_completeness(
        title_visible="爱上了现在的自己",
        artist_visible="小鬼阿莉",
        visible_lyrics=[
            "作曲：曦林之音\\桃汁00",
            "作词：曦林之音\\刘云",
            "词 Lyrics：曦林之音\\刘云",
            "OP：听见极光",
            "出品人 Publisher：苏彬",
            "【未经著作权人许可不得翻唱翻录或使用】",
        ],
    )
    assert multi["status"] == "OK"
    assert multi["has_credits"] is True
    assert multi["has_copyright"] is True
    assert len(multi["visible_credits"]) == 6

    guarded = assess_screenshot_completeness(
        title_visible="English Track",
        artist_visible="Artist",
        visible_lyrics=[
            "Car windows open",
            "Whisper to the spark",
            "滚动歌词&翻译贡献者：smile",
        ],
    )
    assert guarded["status"] == "SCREENSHOT_PARTIAL"
    assert guarded["has_credits"] is False
    assert guarded["has_copyright"] is False
    assert guarded["missing_fields"] == ["credits"]

    partial = assess_screenshot_completeness(
        title_visible="纯音乐Demo",
        artist_visible="DJ喜仔",
        visible_lyrics=["纯音乐，请欣赏"],
    )
    assert partial["status"] == "SCREENSHOT_PARTIAL"
    assert partial["missing_fields"] == ["credits"]


def test_capture_soda_screenshot_states() -> None:
    ok_browser = _FakeBrowser(
        state={"title": "真爱假说", "docTitle": "《真爱假说》@汽水音乐", "coverLoaded": True, "hasCaptcha": False},
        framed={
            "titleVisible": "真爱假说",
            "artistVisible": "庄东茹",
            "visibleLyrics": ["作曲：丁登音乐\\LvJam橙", "作词：丁登音乐\\招牌蟹黄堡"],
            "clip": {"x": 50, "y": 50, "width": 760, "height": 760, "scale": 1},
        },
    )
    res_ok = capture_soda_screenshot(ok_browser, "7603249217210238977")
    assert res_ok["status"] == "OK"
    assert (res_ok["width"], res_ok["height"]) == (1000, 1000)
    assert res_ok["is_square"] is True
    assert len(res_ok["image_bytes"]) > 0

    multi_browser = _FakeBrowser(
        state={
            "title": "爱上了现在的自己",
            "docTitle": "《爱上了现在的自己》@汽水音乐",
            "coverLoaded": True,
            "hasCaptcha": False,
        },
        framed={
            "titleVisible": "爱上了现在的自己",
            "artistVisible": "小鬼阿莉",
            "visibleLyrics": [
                "作曲：曦林之音\\桃汁00",
                "作词：曦林之音\\刘云",
                "词 Lyrics：曦林之音\\刘云",
                "曲 Composed：曦林之音\\桃汁00",
                "【未经著作权人许可不得翻唱翻录或使用】",
            ],
            "clip": {"x": 50, "y": 50, "width": 760, "height": 760, "scale": 1},
        },
    )
    res_multi = capture_soda_screenshot(multi_browser, "7668181709783369766")
    assert res_multi["status"] == "OK"
    assert res_multi["has_copyright"] is True
    assert len(res_multi["visible_credits"]) == 5
    assert (res_multi["width"], res_multi["height"]) == (1000, 1000)

    delisted_browser = _FakeBrowser(
        state={"title": "-", "docTitle": "《-》@汽水音乐", "coverLoaded": False, "hasCaptcha": False},
        framed={},
    )
    res_delisted = capture_soda_screenshot(delisted_browser, "7583164775377307686")
    assert res_delisted["status"] == "DELISTED_OR_UNAVAILABLE"

    partial_browser = _FakeBrowser(
        state={"title": "纯音乐", "docTitle": "《纯音乐》@汽水音乐", "coverLoaded": True, "hasCaptcha": False},
        framed={
            "titleVisible": "纯音乐",
            "artistVisible": "测试歌手",
            "visibleLyrics": ["暂无歌词"],
            "clip": {"x": 50, "y": 50, "width": 760, "height": 760, "scale": 1},
        },
    )
    res_partial = capture_soda_screenshot(partial_browser, "7603249217210238978")
    assert res_partial["status"] == "SCREENSHOT_PARTIAL"
    assert res_partial["missing_fields"] == ["credits"]


def test_soda_vip_chorus_offset_credit_recovery_rules() -> None:
    frame_js = _build_frame_js()
    assert "headCreditsMissingFromActive" in frame_js
    assert "activeLineSet" in frame_js
    assert "if (count <= 2)" in frame_js

    vip_placeholder_browser = _FakeBrowser(
        state={
            "title": "绝版的昨天（1.2x）",
            "docTitle": "《绝版的昨天（1.2x）》@汽水音乐",
            "coverLoaded": True,
            "hasCaptcha": False,
        },
        framed={
            "titleVisible": "绝版的昨天（1.2x）",
            "artistVisible": "椰奶国际大酒店",
            "visibleLyrics": ["作曲：丁登音乐\\solo一下", "作词：\\"],
            "clip": {"x": 50, "y": 50, "width": 760, "height": 760, "scale": 1},
        },
    )
    res_placeholder = capture_soda_screenshot(vip_placeholder_browser, "7556077029633230890")
    assert res_placeholder["status"] == "OK"
    assert res_placeholder["has_credits"] is True
    assert res_placeholder["missing_fields"] == []
    assert (res_placeholder["width"], res_placeholder["height"]) == (1000, 1000)

    vip_chorus_browser = _FakeBrowser(
        state={
            "title": "FAKE LOVE（加速版）",
            "docTitle": "《FAKE LOVE（加速版）》@汽水音乐",
            "coverLoaded": True,
            "hasCaptcha": False,
        },
        framed={
            "titleVisible": "FAKE LOVE（加速版）",
            "artistVisible": "忘了我吧",
            "visibleLyrics": ["作曲：丁登音乐\\渡", "作词：丁登音乐\\渡"],
            "clip": {"x": 50, "y": 50, "width": 760, "height": 760, "scale": 1},
        },
    )
    res_chorus = capture_soda_screenshot(vip_chorus_browser, "7594662537015576602")
    assert res_chorus["status"] == "OK"
    assert res_chorus["has_credits"] is True
    assert res_chorus["missing_fields"] == []
    assert (res_chorus["width"], res_chorus["height"]) == (1000, 1000)


def test_capture_player_screenshots_batch_and_exporter_fields(monkeypatch, tmp_path: Path) -> None:
    created_browsers: list[_FakeBrowser] = []

    def make_browser(*args, **kwargs):
        browser = _FakeBrowser(
            state={"title": "云端梦境", "docTitle": "《云端梦境》@汽水音乐", "coverLoaded": True, "hasCaptcha": False},
            framed={
                "titleVisible": "云端梦境",
                "artistVisible": "汪居北",
                "visibleLyrics": ["作词：测试", "作曲：测试"],
                "clip": {"x": 50, "y": 50, "width": 760, "height": 760, "scale": 1},
            },
        )
        created_browsers.append(browser)
        return browser

    monkeypatch.setattr("music_material_agent.screenshots.service.CdpBrowser", make_browser)

    batch = capture_player_screenshots_batch(
        [
            "https://music.douyin.com/qishui/share/track?track_id=7603249217210238977",
            {"platform": "soda", "platform_id": "7603249217210238978", "artist": "歌手二"},
        ],
        tmp_path,
    )
    assert len(created_browsers) == 1
    assert batch["total"] == 2
    assert batch["ok"] == 2
    assert batch["results"][0]["filename"] == "云端梦境.png"
    assert batch["results"][1]["filename"] == "云端梦境-汪居北.png"
    assert Path(batch["results"][0]["path"]).is_file()
    assert Path(batch["results"][1]["path"]).is_file()

    assert {"player_screenshot_path", "player_screenshot_status"} <= set(FIELDS)

    single = capture_player_screenshot(
        "7603249217210238977", tmp_path / "single", platform="spotify", browser=created_browsers[0]
    )
    assert single["status"] == "UNSUPPORTED_PLATFORM"
