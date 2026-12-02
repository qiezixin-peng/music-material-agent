from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from music_material_agent.constants import PLATFORMS
from music_material_agent.screenshots import (
    PLATFORM_CAPTURERS,
    capture_kugou_screenshot,
    capture_kuwo_screenshot,
    capture_netease_screenshot,
    capture_player_screenshot,
    capture_qq_screenshot,
)
from music_material_agent.screenshots.cdp import CdpBrowser
from music_material_agent.screenshots.kugou import _build_kugou_url
from music_material_agent.screenshots.kuwo import _build_kuwo_frame_js
from music_material_agent.screenshots.netease import _build_netease_frame_js
from music_material_agent.screenshots.qq import _build_qq_frame_js


def _sample_png(width: int = 900, height: int = 860) -> bytes:
    img = Image.new("RGB", (width, height), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((60, 60, 310, 310), fill=(40, 80, 120))
    draw.rectangle((340, 60, 760, 140), fill=(25, 25, 25))
    draw.rectangle((60, 350, 760, 760), fill=(235, 235, 235))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _PlatformFakeBrowser:
    def __init__(self, *, state: dict[str, Any], framed: dict[str, Any] | None = None, raw_png: bytes | None = None) -> None:
        self.state = state
        self.framed = framed or {}
        self.raw_png = raw_png or _sample_png()
        self.navigated: list[str] = []
        self.sent_methods: list[str] = []
        self.wait_predicates: list[str] = []

    def set_viewport(self, width: int, height: int, *, device_scale_factor: float = 2.0) -> None:
        return None

    def navigate(self, url: str, *, timeout_s: float = 25.0) -> None:
        self.navigated.append(url)

    def wait_for(self, predicate_js: str, *, timeout_s: float = 15.0, poll_s: float = 0.25) -> bool:
        self.wait_predicates.append(predicate_js)
        return True

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.sent_methods.append(method)
        return {}

    def evaluate(self, expression: str) -> Any:
        if "unavailable" in expression or "explicitVerify" in expression:
            return self.state
        return self.framed

    def capture_png(self, clip: dict[str, float] | None = None) -> bytes:
        return self.raw_png


def test_qq_screenshot_states() -> None:
    ok_res = capture_qq_screenshot(
        _PlatformFakeBrowser(
            state={"title": "有那么一种爱", "docTitle": "有那么一种爱", "coverLoaded": True, "hasCaptcha": False, "unavailable": False},
            framed={
                "titleVisible": "有那么一种爱",
                "artistVisible": "半块冰糖",
                "visibleLyrics": [
                    "词 Lyrics：听见极光\\L",
                    "曲 Composed：听见极光\\L",
                    "OP：听见极光",
                    "出品人 Publisher：苏彬",
                    "【未经著作权人许可不得翻唱翻录或使用】",
                ],
                "extraInfo": ["专辑：有那么一种爱", "唱片公司：YeastVibe"],
                "ssrHasCredits": True,
                "clip": {"x": 20, "y": 20, "width": 860, "height": 860, "scale": 1},
            },
        ),
        "0038nIbd0MFyZG",
    )
    assert ok_res["status"] == "OK"
    assert ok_res["has_copyright"] is True
    assert (ok_res["width"], ok_res["height"]) == (1000, 1000)

    inst_res = capture_qq_screenshot(
        _PlatformFakeBrowser(
            state={"title": "Peace At Dawn", "coverLoaded": True, "hasCaptcha": False, "unavailable": False},
            framed={
                "titleVisible": "Peace At Dawn",
                "artistVisible": "Musica Relajante",
                "visibleLyrics": ["暂无歌词"],
                "extraInfo": ["专辑：Nature Is Future Vision", "唱片公司：Lider Music"],
                "ssrHasCredits": False,
                "clip": {"x": 20, "y": 20, "width": 860, "height": 860, "scale": 1},
            },
        ),
        "004Q3KSk04RvYZ",
    )
    assert inst_res["status"] == "SCREENSHOT_PARTIAL"
    assert inst_res["missing_fields"] == ["credits"]
    assert inst_res["has_copyright"] is True

    delisted = capture_qq_screenshot(
        _PlatformFakeBrowser(state={"title": "", "coverLoaded": False, "hasCaptcha": False, "unavailable": True}),
        "00000000000000",
    )
    assert delisted["status"] == "DELISTED_OR_UNAVAILABLE"

    captcha = capture_qq_screenshot(
        _PlatformFakeBrowser(state={"title": "", "coverLoaded": False, "hasCaptcha": True, "unavailable": False}),
        "0038nIbd0MFyZG",
    )
    assert captcha["status"] == "CAPTCHA_OR_LOGIN_REQUIRED"

    with pytest.raises(ValueError, match="QQ screenshot"):
        capture_qq_screenshot(_PlatformFakeBrowser(state={}), "bad/id")


def test_netease_screenshot_states() -> None:
    ok_res = capture_netease_screenshot(
        _PlatformFakeBrowser(
            state={"title": "晴天", "coverLoaded": True, "hasCaptcha": False, "unavailable": False},
            framed={
                "titleVisible": "晴天",
                "artistVisible": "周杰伦",
                "visibleLyrics": ["作词 : 周杰伦", "作曲 : 周杰伦", "编曲 : 周杰伦"],
                "extraInfo": ["歌手：周杰伦", "所属专辑：叶惠美"],
                "ssrHasCredits": True,
                "clip": {"x": 10, "y": 10, "width": 800, "height": 800, "scale": 1},
            },
        ),
        "186016",
    )
    assert ok_res["status"] == "OK"
    assert ok_res["has_credits"] is True
    assert (ok_res["width"], ok_res["height"]) == (1000, 1000)

    partial = capture_netease_screenshot(
        _PlatformFakeBrowser(
            state={"title": "纯音乐", "coverLoaded": True, "hasCaptcha": False, "unavailable": False},
            framed={
                "titleVisible": "纯音乐",
                "artistVisible": "某歌手",
                "visibleLyrics": ["纯音乐，请欣赏"],
                "extraInfo": ["所属专辑：某专辑"],
                "ssrHasCredits": False,
                "clip": {"x": 10, "y": 10, "width": 800, "height": 800, "scale": 1},
            },
        ),
        "2640110782",
    )
    assert partial["status"] == "SCREENSHOT_PARTIAL"
    assert partial["missing_fields"] == ["credits"]

    assert (
        capture_netease_screenshot(
            _PlatformFakeBrowser(state={"title": "", "coverLoaded": False, "hasCaptcha": False, "unavailable": True}),
            "999999",
        )["status"]
        == "DELISTED_OR_UNAVAILABLE"
    )
    captcha_browser = _PlatformFakeBrowser(
        state={"title": "", "coverLoaded": False, "hasCaptcha": True, "unavailable": False}
    )
    assert capture_netease_screenshot(captcha_browser, "186016")["status"] == "CAPTCHA_OR_LOGIN_REQUIRED"
    assert any("data-song-id" in pred and "id=" in pred for pred in captcha_browser.wait_predicates)

    ne_frame_js = _build_netease_frame_js()
    assert "#g-topbar" in ne_frame_js and "#g_top" in ne_frame_js and "#g_nav" in ne_frame_js
    assert ".copy" in _build_kuwo_frame_js()
    assert ".btn_bottom_player" in _build_qq_frame_js()

    with pytest.raises(ValueError, match="numeric song_id"):
        capture_netease_screenshot(_PlatformFakeBrowser(state={}), "abc")


def test_kuwo_screenshot_states() -> None:
    ok_res = capture_kuwo_screenshot(
        _PlatformFakeBrowser(
            state={"title": "有那么一种爱", "coverLoaded": True, "hasCaptcha": False, "unavailable": False},
            framed={
                "titleVisible": "有那么一种爱",
                "artistVisible": "半块冰糖",
                "visibleLyrics": ["词 Lyrics：听见极光\\L", "曲 Composed：听见极光\\L", "【未经著作权人许可不得翻唱翻录或使用】"],
                "extraInfo": ["专辑： 有那么一种爱 发行时间： 2026-04-22"],
                "ssrHasCredits": True,
                "clip": {"x": 20, "y": 20, "width": 860, "height": 860, "scale": 1},
            },
        ),
        "567974859",
    )
    assert ok_res["status"] == "OK"
    assert ok_res["has_copyright"] is True

    partial = capture_kuwo_screenshot(
        _PlatformFakeBrowser(
            state={"title": "Peace At Dawn", "coverLoaded": True, "hasCaptcha": False, "unavailable": False},
            framed={
                "titleVisible": "Peace At Dawn",
                "artistVisible": "Musica Relajante",
                "visibleLyrics": ["暂无歌词"],
                "extraInfo": ["专辑： Serenity Without Anxiety"],
                "ssrHasCredits": False,
                "clip": {"x": 20, "y": 20, "width": 860, "height": 860, "scale": 1},
            },
        ),
        "438338302",
    )
    assert partial["status"] == "SCREENSHOT_PARTIAL"
    assert partial["missing_fields"] == ["credits"]

    assert (
        capture_kuwo_screenshot(
            _PlatformFakeBrowser(state={"title": "", "coverLoaded": False, "hasCaptcha": False, "unavailable": True}),
            "99999999999",
        )["status"]
        == "DELISTED_OR_UNAVAILABLE"
    )
    assert (
        capture_kuwo_screenshot(
            _PlatformFakeBrowser(state={"title": "", "coverLoaded": False, "hasCaptcha": True, "unavailable": False}),
            "567974859",
        )["status"]
        == "CAPTCHA_OR_LOGIN_REQUIRED"
    )
    with pytest.raises(ValueError, match="numeric song_id"):
        capture_kuwo_screenshot(_PlatformFakeBrowser(state={}), "not-num")


def test_kugou_screenshot_states_and_hash_url() -> None:
    ident, url = _build_kugou_url("535c32bf6bf7a28fe1fc68702e50ca14")
    assert ident == "535C32BF6BF7A28FE1FC68702E50CA14"
    assert url == "https://www.kugou.com/song/#hash=535C32BF6BF7A28FE1FC68702E50CA14"

    ok_browser = _PlatformFakeBrowser(
        state={
            "title": "半块冰糖 - 有那么一种爱",
            "isPlaceholder": False,
            "coverLoaded": True,
            "hasLyrics": True,
            "unavailable": False,
            "explicitVerify": False,
            "verifyObs": False,
        },
        framed={
            "titleVisible": "有那么一种爱",
            "artistVisible": "半块冰糖",
            "visibleLyrics": ["词 Lyrics：听见极光\\L", "曲 Composed：听见极光\\L"],
            "extraInfo": ["专辑：有那么一种爱"],
            "ssrHasCredits": True,
            "clip": {"x": 20, "y": 20, "width": 860, "height": 860, "scale": 1},
        },
    )
    ok_res = capture_kugou_screenshot(ok_browser, "ekv6a248")
    assert ok_res["status"] == "OK"
    assert ok_res["source_url"] == "https://www.kugou.com/mixsong/ekv6a248.html"
    assert "Page.addScriptToEvaluateOnNewDocument" in ok_browser.sent_methods

    gate_res = capture_kugou_screenshot(
        _PlatformFakeBrowser(
            state={
                "title": "半块冰糖 - 有那么一种爱",
                "isPlaceholder": False,
                "coverLoaded": False,
                "hasLyrics": False,
                "unavailable": False,
                "explicitVerify": False,
                "verifyObs": True,
            }
        ),
        "ekv6a248",
    )
    assert gate_res["status"] == "CAPTCHA_OR_LOGIN_REQUIRED"
    assert "MUSIC_MATERIAL_BROWSER_PROFILE" in gate_res["error"]

    delisted_res = capture_kugou_screenshot(
        _PlatformFakeBrowser(
            state={
                "title": "酷狗音乐-就是歌多",
                "isPlaceholder": True,
                "coverLoaded": False,
                "hasLyrics": False,
                "unavailable": True,
                "explicitVerify": False,
                "verifyObs": False,
            }
        ),
        "ekv6a248",
    )
    assert delisted_res["status"] == "DELISTED_OR_UNAVAILABLE"

    with pytest.raises(ValueError, match="Kugou screenshot"):
        capture_kugou_screenshot(_PlatformFakeBrowser(state={}), "bad")


def test_all_five_platforms_registered_and_cdp_preserves_external_profile(tmp_path: Path) -> None:
    assert set(PLATFORM_CAPTURERS) == set(PLATFORMS)

    browser = _PlatformFakeBrowser(
        state={"title": "晴天", "coverLoaded": True, "hasCaptcha": False, "unavailable": False},
        framed={
            "titleVisible": "晴天",
            "artistVisible": "周杰伦",
            "visibleLyrics": ["作词 : 周杰伦", "作曲 : 周杰伦"],
            "extraInfo": [],
            "ssrHasCredits": True,
            "clip": {"x": 20, "y": 20, "width": 860, "height": 860, "scale": 1},
        },
    )
    res = capture_player_screenshot("https://y.qq.com/n/ryqq_v2/songDetail/0038nIbd0MFyZG", tmp_path, browser=browser)
    assert res["status"] == "OK"
    assert res["platform"] == "qq"
    assert Path(res["path"]).is_file()

    profile = tmp_path / "persisted_profile"
    profile.mkdir(parents=True, exist_ok=True)
    marker = profile / "keep.txt"
    marker.write_text("session", encoding="utf-8")
    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_bytes(b"")
    cdp = CdpBrowser(browser_exe=fake_exe, user_data_dir=profile)
    cdp._profile_dir = profile
    cdp.close()
    assert marker.is_file()
