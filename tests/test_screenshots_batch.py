from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from music_material_agent.screenshots import (
    PLATFORM_CAPTURERS,
    capture_player_screenshots_batch,
    run_resilient_screenshot_batch,
)
import music_material_agent.screenshots.service as shot_service_mod


def _sample_png_bytes(width: int = 800, height: int = 800) -> bytes:
    img = Image.new("RGB", (width, height), (240, 240, 240))
    draw = ImageDraw.Draw(img)
    draw.rectangle((60, 60, 280, 280), fill=(40, 90, 140))
    draw.rectangle((320, 80, width - 60, height - 80), fill=(30, 30, 35))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _TrackedBrowser:
    def __init__(self, log: list["_TrackedBrowser"], *, browser_id: int) -> None:
        self.browser_id = browser_id
        self.entered = False
        self.exited = False
        log.append(self)

    def __enter__(self) -> "_TrackedBrowser":
        self.entered = True
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.exited = True


def test_resilient_batch_isolates_unrecoverable_platform_exception(tmp_path: Path) -> None:
    browsers: list[_TrackedBrowser] = []
    executed: list[tuple[str, str]] = []

    def capture_fn(url_or_id: str, out_dir: Path, **kwargs: Any) -> dict[str, Any]:
        plat = str(kwargs.get("platform") or "")
        executed.append((plat, url_or_id))
        if plat == "netease":
            raise RuntimeError("netease renderer crashed")
        return {
            "status": "OK",
            "platform": plat,
            "platform_id": url_or_id,
        }

    tasks = [
        {"url_or_id": "101", "output_dir": tmp_path, "platform": "qq", "platform_id": "101"},
        {"url_or_id": "202", "output_dir": tmp_path, "platform": "netease", "platform_id": "202"},
        {"url_or_id": "303", "output_dir": tmp_path, "platform": "kuwo", "platform_id": "303"},
        {"url_or_id": "404", "output_dir": tmp_path, "platform": "kugou", "platform_id": "404"},
        {"url_or_id": "505", "output_dir": tmp_path, "platform": "soda", "platform_id": "505"},
    ]

    results, captcha_triggered = run_resilient_screenshot_batch(
        tasks,
        capture_fn=capture_fn,
        browser_factory=lambda: _TrackedBrowser(browsers, browser_id=len(browsers) + 1),
        max_retries=1,
        delay_s=0.0,
    )

    assert captcha_triggered is False
    assert len(results) == 5
    by_platform = {item["platform"]: item for item in results}
    assert by_platform["qq"]["status"] == "OK"
    assert by_platform["kuwo"]["status"] == "OK"
    assert by_platform["kugou"]["status"] == "OK"
    assert by_platform["soda"]["status"] == "OK"
    assert by_platform["netease"]["status"] == "SCREENSHOT_FAILED"
    assert "netease renderer crashed" in by_platform["netease"]["error"]
    assert executed.count(("netease", "202")) == 2
    assert all(b.entered and b.exited for b in browsers)


def test_resilient_batch_does_not_retry_deterministic_value_error_and_continues(tmp_path: Path) -> None:
    browsers: list[_TrackedBrowser] = []
    calls: dict[str, int] = {}

    def capture_fn(url_or_id: str, out_dir: Path, **kwargs: Any) -> dict[str, Any]:
        plat = str(kwargs.get("platform") or "")
        calls[plat] = calls.get(plat, 0) + 1
        if plat == "kuwo":
            raise ValueError("invalid song identifier")
        return {"status": "OK", "platform": plat, "platform_id": url_or_id}

    tasks = [
        {"url_or_id": "11", "output_dir": tmp_path, "platform": "kuwo", "platform_id": "11"},
        {"url_or_id": "22", "output_dir": tmp_path, "platform": "qq", "platform_id": "22"},
    ]

    results, _ = run_resilient_screenshot_batch(
        tasks,
        capture_fn=capture_fn,
        browser_factory=lambda: _TrackedBrowser(browsers, browser_id=len(browsers) + 1),
        max_retries=2,
        delay_s=0.0,
    )

    assert calls == {"kuwo": 1, "qq": 1}
    assert results[0]["status"] == "SCREENSHOT_FAILED"
    assert results[0]["retryable"] is False
    assert results[0]["platform"] == "kuwo"
    assert "invalid song identifier" in results[0]["error"]
    assert results[1]["status"] == "OK"
    assert results[1]["platform"] == "qq"
    assert len(browsers) == 1 and browsers[0].exited


def test_resilient_batch_captcha_only_blocks_failing_platform(tmp_path: Path) -> None:
    browsers: list[_TrackedBrowser] = []
    seen_ids: list[str] = []

    def capture_fn(url_or_id: str, out_dir: Path, **kwargs: Any) -> dict[str, Any]:
        seen_ids.append(url_or_id)
        plat = str(kwargs.get("platform") or "")
        if plat == "kugou":
            return {"status": "CAPTCHA_OR_LOGIN_REQUIRED", "platform": "kugou", "platform_id": url_or_id}
        return {"status": "OK", "platform": plat, "platform_id": url_or_id}

    tasks = [
        {"url_or_id": "kg1", "output_dir": tmp_path, "platform": "kugou", "platform_id": "kg1"},
        {"url_or_id": "kg2", "output_dir": tmp_path, "platform": "kugou", "platform_id": "kg2"},
        {"url_or_id": "qq1", "output_dir": tmp_path, "platform": "qq", "platform_id": "qq1"},
        {"url_or_id": "ne1", "output_dir": tmp_path, "platform": "netease", "platform_id": "ne1"},
    ]

    results, triggered = run_resilient_screenshot_batch(
        tasks,
        capture_fn=capture_fn,
        browser_factory=lambda: _TrackedBrowser(browsers, browser_id=len(browsers) + 1),
        stop_on_captcha=True,
        delay_s=0.0,
    )

    assert triggered is True
    assert [r["status"] for r in results] == [
        "CAPTCHA_OR_LOGIN_REQUIRED",
        "CAPTCHA_ABORTED",
        "OK",
        "OK",
    ]
    assert "kg2" not in seen_ids
    assert all(b.exited for b in browsers)


def test_capture_player_screenshots_batch_continues_when_single_platform_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    browsers: list[_TrackedBrowser] = []
    png_bytes = _sample_png_bytes(800, 800)

    monkeypatch.setattr(
        shot_service_mod,
        "CdpBrowser",
        lambda: _TrackedBrowser(browsers, browser_id=len(browsers) + 1),
    )
    monkeypatch.delenv("MUSIC_MATERIAL_BROWSER_PROFILE", raising=False)

    def _ok_for(plat: str):
        def _cap(_browser: Any, pid: str, **kwargs: Any) -> dict[str, Any]:
            return {
                "status": "OK",
                "platform": plat,
                "platform_id": pid,
                "title_raw": f"Title_{plat}",
                "artists_raw": "Artist",
                "image_bytes": png_bytes,
                "format": "png",
                "width": 1000,
                "height": 1000,
                "is_square": True,
                "size_bytes": len(png_bytes),
                "sha256": f"sha-{plat}-{pid}",
            }

        return _cap

    def _failing_netease(_browser: Any, pid: str, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError(f"NetEase failure for {pid}")

    monkeypatch.setitem(PLATFORM_CAPTURERS, "qq", _ok_for("qq"))
    monkeypatch.setitem(PLATFORM_CAPTURERS, "netease", _failing_netease)
    monkeypatch.setitem(PLATFORM_CAPTURERS, "kuwo", _ok_for("kuwo"))
    monkeypatch.setitem(PLATFORM_CAPTURERS, "kugou", _ok_for("kugou"))
    monkeypatch.setitem(PLATFORM_CAPTURERS, "soda", _ok_for("soda"))

    summary = capture_player_screenshots_batch(
        [
            "https://y.qq.com/n/ryqq_v2/songDetail/0038nIbd0MFyZG",
            "https://music.163.com/#/song?id=186016",
            "https://www.kuwo.cn/play_detail/550931654",
            {"platform": "spotify", "platform_id": "sp123"},
            "https://example.com/not-a-music-platform",
            "https://www.kugou.com/mixsong/ekv6a248.html",
            "https://www.qishui.com/track/7603249217210238977",
        ],
        tmp_path,
        max_retries=1,
        delay_s=0.0,
    )

    assert summary["total"] == 7
    assert summary["ok"] == 4
    assert summary["failed"] == 3
    assert summary["partial"] == 0
    assert summary["skipped"] == 0
    assert summary["captcha_triggered"] is False

    statuses = [r["status"] for r in summary["results"]]
    assert statuses == [
        "OK",
        "SCREENSHOT_FAILED",
        "OK",
        "UNSUPPORTED_PLATFORM",
        "SCREENSHOT_FAILED",
        "OK",
        "OK",
    ]
    assert summary["results"][1]["platform"] == "netease"
    assert "NetEase failure" in summary["results"][1]["error"]
    assert summary["results"][3]["platform"] == "spotify"
    assert all(
        Path(summary["results"][idx]["path"]).is_file()
        for idx in (0, 2, 5, 6)
    )
    assert all(b.exited for b in browsers)


def test_capture_player_screenshots_batch_empty_items_returns_zero_summary(tmp_path: Path) -> None:
    summary = capture_player_screenshots_batch([], tmp_path)
    assert summary["total"] == 0
    assert summary["ok"] == 0
    assert summary["failed"] == 0
    assert summary["partial"] == 0
    assert summary["skipped"] == 0
    assert summary["captcha_triggered"] is False
    assert summary["results"] == []
