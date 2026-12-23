from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from PIL import Image, ImageDraw

import music_material_agent.doctor as doctor_mod
import music_material_agent.materials as materials_mod
import music_material_agent.screenshots.batch as batch_mod
import music_material_agent.screenshots.cdp as cdp_mod
import music_material_agent.screenshots.service as shot_service_mod
from music_material_agent.constants import PLATFORMS
from music_material_agent.materials import run_material_batch
from music_material_agent.mcp_server import mcp
from music_material_agent.screenshots import (
    PLATFORM_CAPTURERS,
    capture_kuwo_screenshot,
    capture_player_screenshot,
    capture_player_screenshots_batch,
    capture_qq_screenshot,
    run_resilient_screenshot_batch,
    validate_existing_screenshot,
)
from music_material_agent.screenshots.cdp import CdpBrowser
from music_material_agent.screenshots.kugou import _KUGOU_OBSERVER_JS
from music_material_agent.screenshots.service import _resolve_song_target
from music_material_agent.service import MusicMaterialService


def _sample_png(width: int = 800, height: int = 640) -> bytes:
    img = Image.new("RGB", (width, height), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    draw.rectangle((40, 40, 260, 260), fill=(48, 120, 96))
    draw.rectangle((300, 60, width - 40, height - 60), fill=(30, 34, 40))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeWs:
    def __init__(self, *, error_text: str | None = None) -> None:
        self.sent: list[tuple[str, dict[str, Any] | None]] = []
        self.error_text = error_text

    def send(self, raw: str) -> None:
        msg = json.loads(raw)
        self._last_id = msg["id"]
        self.sent.append((msg["method"], msg.get("params")))

    def recv(self) -> str:
        method, _ = self.sent[-1]
        if method == "Page.navigate" and self.error_text:
            return json.dumps({"id": self._last_id, "result": {"errorText": self.error_text}})
        return json.dumps({"id": self._last_id, "result": {"result": {"value": True}}})

    def close(self) -> None:
        return None


def test_layer1_url_and_id_resolution_all_platforms(monkeypatch) -> None:
    monkeypatch.setattr(
        shot_service_mod,
        "resolve_soda_short_link",
        lambda u: "https://music.douyin.com/qishui/share/track?track_id=7668181709783369766",
    )
    cases = [
        ("https://www.qishui.com/track/7603249217210238977", ("soda", "7603249217210238977")),
        ("https://qishui.douyin.com/s/test123/?utm=1", ("soda", "7668181709783369766")),
        ("https://y.qq.com/n/ryqq_v2/songDetail/0038nIbd0MFyZG", ("qq", "0038nIbd0MFyZG")),
        ("https://y.qq.com/n/ryqq/songDetail/97773", ("qq", "97773")),
        ("https://i.y.qq.com/v8/playsong.html?songmid=0003DWmI0RsxtB", ("qq", "0003DWmI0RsxtB")),
        ("https://i2.y.qq.com/n3/other/pages/playsong/index.html?songid=443857713", ("qq", "443857713")),
        ("https://music.163.com/#/song?id=186016", ("netease", "186016")),
        ("https://music.163.com/m/song?id=2717228546", ("netease", "2717228546")),
        ("https://www.kuwo.cn/play_detail/550931654", ("kuwo", "550931654")),
        ("http://www.kuwo.cn/yinyue/308969424", ("kuwo", "308969424")),
        ("https://www.kugou.com/mixsong/ekv6a248.html", ("kugou", "ekv6a248")),
        (
            "https://www.kugou.com/song/#hash=c41e80a18d1448fa47086372999c7f43&album_id=973001",
            ("kugou", "C41E80A18D1448FA47086372999C7F43"),
        ),
    ]
    for target, expected in cases:
        assert _resolve_song_target(target) == expected

    for invalid, plat in [
        ("https://y.qq.com/n/ryqq_v2/albumDetail/002qcJuX3lO3EZ", None),
        ("https://music.163.com/#/artist?id=6452", None),
        ("https://example.com/song/123", None),
        ("97773", None),
    ]:
        with pytest.raises(ValueError):
            _resolve_song_target(invalid, platform=plat)


def test_layer2_cdp_navigate_reset_and_profile_safety(monkeypatch, tmp_path: Path) -> None:
    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_bytes(b"")

    ws = _FakeWs()
    browser = CdpBrowser(fake_exe)
    browser._ws = ws  # type: ignore[assignment]
    browser.navigate("https://y.qq.com/n/ryqq_v2/songDetail/0038nIbd0MFyZG")
    browser.navigate("https://y.qq.com/n/ryqq_v2/songDetail/97773")
    nav_urls = [p["url"] for m, p in ws.sent if m == "Page.navigate" and p]
    assert nav_urls == [
        "https://y.qq.com/n/ryqq_v2/songDetail/0038nIbd0MFyZG",
        "about:blank",
        "https://y.qq.com/n/ryqq_v2/songDetail/97773",
    ]
    browser._ws = None

    err_browser = CdpBrowser(fake_exe)
    err_browser._ws = _FakeWs(error_text="net::ERR_NAME_NOT_RESOLVED")  # type: ignore[assignment]
    with pytest.raises(RuntimeError, match="CDP navigation failed"):
        err_browser.navigate("https://y.qq.com/n/ryqq_v2/songDetail/97773")
    err_browser._ws = None

    monkeypatch.delenv("MUSIC_MATERIAL_BROWSER_PROFILE", raising=False)
    owned = CdpBrowser(fake_exe)
    temp_dir = tmp_path / "owned-temp"
    temp_dir.mkdir()
    owned._profile_dir = temp_dir
    owned._owns_profile_dir = True
    owned.close()
    assert not temp_dir.exists()

    ext_dir = tmp_path / "persistent-profile"
    ext_dir.mkdir()
    sentinel = ext_dir / "Cookies"
    sentinel.write_text("keep", encoding="utf-8")
    monkeypatch.setenv("MUSIC_MATERIAL_BROWSER_PROFILE", str(ext_dir))
    borrowed = CdpBrowser(fake_exe)
    borrowed._profile_dir = ext_dir
    borrowed.close()
    assert sentinel.is_file()

    seen_concurrencies: list[int] = []
    monkeypatch.setattr(
        shot_service_mod,
        "run_resilient_screenshot_batch",
        lambda tasks, **kw: (seen_concurrencies.append(kw["concurrency"]) or [], False),
    )
    capture_player_screenshots_batch(
        ["https://y.qq.com/n/ryqq_v2/songDetail/97773"],
        tmp_path,
        concurrency=3,
    )
    assert seen_concurrencies == [1]


def test_layer3_registry_and_kugou_observer_scoping() -> None:
    assert set(PLATFORM_CAPTURERS) == set(PLATFORMS)
    assert r"kugou\.com" in _KUGOU_OBSERVER_JS

    for cap_fn, sid in ((capture_qq_screenshot, "97773"), (capture_kuwo_screenshot, "567974859")):
        preds: list[str] = []

        class _WaitSpy:
            def set_viewport(self, w: int, h: int, *, device_scale_factor: float = 2.0) -> None:
                return None

            def navigate(self, url: str, *, timeout_s: float = 25.0) -> None:
                return None

            def wait_for(self, js: str, *, timeout_s: float = 15.0, poll_s: float = 0.25) -> bool:
                preds.append(js)
                return True

            def evaluate(self, js: str) -> Any:
                if "unavailable" in js:
                    return {"title": "曲目", "coverLoaded": True, "hasCaptcha": False, "unavailable": False}
                return {
                    "titleVisible": "曲目",
                    "artistVisible": "歌手",
                    "visibleLyrics": ["词：A", "曲：B"],
                    "extraInfo": [],
                    "ssrHasCredits": True,
                    "clip": {"x": 10, "y": 10, "width": 760, "height": 760, "scale": 1},
                }

            def capture_png(self, clip: dict[str, float] | None = None) -> bytes:
                return _sample_png(800, 800)

        res = cap_fn(_WaitSpy(), sid)
        assert res["status"] == "OK"
        assert len(preds) == 2
        assert "querySelectorAll('p').length > 0" in preds[1]
        assert "暂无歌词" in preds[1]


def test_layer4_mixed_batch_per_platform_captcha_and_fail_fast(monkeypatch, tmp_path: Path) -> None:
    browsers: list[Any] = []
    calls: list[str] = []

    class _Tracked:
        def __enter__(self) -> "_Tracked":
            browsers.append(self)
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

    monkeypatch.setattr(shot_service_mod, "CdpBrowser", _Tracked)
    monkeypatch.delenv("MUSIC_MATERIAL_BROWSER_PROFILE", raising=False)

    def _fake_cap(_browser: Any, pid: str, **kw: Any) -> dict[str, Any]:
        calls.append(pid)
        if pid.startswith("ekv"):
            return {"status": "CAPTCHA_OR_LOGIN_REQUIRED", "platform": "kugou", "platform_id": pid}
        return {
            "status": "OK",
            "platform": "mock",
            "platform_id": pid,
            "title_raw": f"song_{pid}",
            "artists_raw": "artist",
            "image_bytes": _sample_png(),
            "format": "png",
            "width": 1000,
            "height": 1000,
            "is_square": True,
            "size_bytes": 1234,
            "sha256": "abc",
        }

    for key in list(PLATFORM_CAPTURERS):
        monkeypatch.setitem(PLATFORM_CAPTURERS, key, _fake_cap)

    mixed = capture_player_screenshots_batch(
        [
            "https://www.kugou.com/mixsong/ekv6a248.html",
            "https://www.kugou.com/mixsong/j576z7e.html",
            "https://y.qq.com/n/ryqq_v2/albumDetail/002qcJuX3lO3EZ",
            "https://y.qq.com/n/ryqq_v2/songDetail/0038nIbd0MFyZG",
            "https://music.163.com/#/song?id=186016",
            "https://www.kuwo.cn/play_detail/550931654",
            "https://music.douyin.com/qishui/share/track?track_id=7668181709783369766",
        ],
        tmp_path,
        max_retries=2,
        delay_s=0.0,
    )
    statuses = [r["status"] for r in mixed["results"]]
    assert statuses == [
        "CAPTCHA_OR_LOGIN_REQUIRED",
        "CAPTCHA_ABORTED",
        "SCREENSHOT_FAILED",
        "OK",
        "OK",
        "OK",
        "OK",
    ]
    assert mixed["captcha_triggered"] is True
    assert mixed["ok"] == 4
    assert mixed["failed"] == 3
    assert len(browsers) == 1
    assert "j576z7e" not in calls


def test_layer5_durable_job_material_retry_and_export(
    service: MusicMaterialService, monkeypatch, tmp_path: Path
) -> None:
    wb = Workbook()
    ws = wb.active
    ws.append(["歌曲名"])
    ws.append(["有那么一种爱"])
    ws.append(["晴天"])
    src = tmp_path / "songs.xlsx"
    wb.save(src)

    job_id = service.create_job(str(src))["job_id"]
    rows = service.get_rows(job_id)["rows"]
    url_templates = {
        "soda": "https://music.douyin.com/qishui/share/track?track_id={}",
        "netease": "https://music.163.com/#/song?id={}",
        "qq": "https://y.qq.com/n/ryqq_v2/songDetail/{}",
        "kugou": "https://www.kugou.com/mixsong/{}.html",
        "kuwo": "https://www.kuwo.cn/play_detail/{}",
    }
    for plat in PLATFORMS:
        service.claim_partition(job_id, plat, f"agent-{plat}")
        for idx, row in enumerate(rows, 1):
            pid = f"{plat}{idx}"
            service.record_observation(
                job_id,
                row["row_id"],
                plat,
                f"agent-{plat}",
                "FOUND_EXACT",
                data={
                    "platform_id": pid,
                    "song_url": url_templates[plat].format(pid),
                    "title_raw": row["data"]["歌曲名"],
                    "artists_raw": "歌手",
                },
            )

    kugou_unlocked = False

    def fake_capture(url_or_id: str, output_dir: Path, **kw: Any) -> dict[str, Any]:
        plat = str(kw.get("platform") or "")
        pid = str(kw.get("platform_id") or url_or_id.rsplit("/", 1)[-1].split("=")[-1].split(".")[0])
        if plat == "kugou" and not kugou_unlocked:
            return {"status": "CAPTCHA_OR_LOGIN_REQUIRED", "platform": "kugou", "platform_id": pid}
        dest = Path(output_dir) / f"{kw.get('title_hint') or pid}.png"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(_sample_png(1000, 1000))
        return {
            "status": "OK",
            "platform": plat,
            "platform_id": pid,
            "path": str(dest),
            "filename": dest.name,
            "size_bytes": dest.stat().st_size,
            "sha256": f"sha-{plat}-{pid}",
        }

    class _DummyBrowser:
        def __enter__(self) -> "_DummyBrowser":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

    monkeypatch.setattr(materials_mod, "CdpBrowser", _DummyBrowser)
    monkeypatch.setattr(materials_mod, "capture_player_screenshot", fake_capture)
    monkeypatch.setattr(batch_mod.time, "sleep", lambda _s: None)

    for plat in PLATFORMS:
        res = run_material_batch(service, job_id, plat, "asset-agent", max_rows=5, include_player_screenshot=True)
        if plat == "kugou":
            statuses = [item["materials"]["player_screenshot"] for item in res["processed"]]
            assert statuses == ["CAPTCHA_OR_LOGIN_REQUIRED", "SCREENSHOT_FAILED"]
        else:
            assert all(item["materials"]["player_screenshot"] == "OK" for item in res["processed"])

    kugou_unlocked = True
    retried = run_material_batch(
        service, job_id, "kugou", "asset-agent", max_rows=5, include_player_screenshot=True, retry_failed=True
    )
    assert [item["materials"]["player_screenshot"] for item in retried["processed"]] == ["OK", "OK"]

    exported = service.export_job(job_id, allow_partial=True)
    sheet = load_workbook(exported["path"], read_only=True)["采集结果"]
    rows_out = list(sheet.iter_rows(values_only=True))
    headers = list(rows_out[0])
    for row_vals in rows_out[1:]:
        record = dict(zip(headers, row_vals))
        for plat in PLATFORMS:
            assert record[f"{plat}.player_screenshot_status"] == "OK"
            shot_path = Path(record[f"{plat}.player_screenshot_path"])
            assert validate_existing_screenshot(shot_path) is not None


@pytest.mark.anyio
async def test_layer6_mcp_screenshot_tool_contract(monkeypatch, tmp_path: Path) -> None:
    tools = {tool.name for tool in await mcp.list_tools()}
    assert {
        "capture_player_screenshot",
        "capture_player_screenshots_batch",
        "resolve_soda_screenshot_tracks",
        "collect_materials_batch",
    } <= tools

    class _McpFakeBrowser:
        def __enter__(self) -> "_McpFakeBrowser":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def set_viewport(self, w: int, h: int, *, device_scale_factor: float = 2.0) -> None:
            return None

        def navigate(self, url: str, *, timeout_s: float = 25.0) -> None:
            return None

        def wait_for(self, js: str, *, timeout_s: float = 15.0, poll_s: float = 0.25) -> bool:
            return True

        def evaluate(self, js: str) -> Any:
            if "没有找到相关内容" in js:
                return {"title": "晴天", "docTitle": "晴天", "unavailable": False, "coverLoaded": True, "hasCaptcha": False}
            return {
                "titleVisible": "晴天",
                "artistVisible": "周杰伦",
                "visibleLyrics": ["词：周杰伦", "曲：周杰伦"],
                "extraInfo": ["唱片公司：杰威尔音乐有限公司"],
                "ssrHasCredits": True,
                "clip": {"x": 10, "y": 10, "width": 760, "height": 760, "scale": 1},
            }

        def capture_png(self, clip: dict[str, float] | None = None) -> bytes:
            return _sample_png(800, 800)

    monkeypatch.setattr(shot_service_mod, "CdpBrowser", _McpFakeBrowser)
    single_out = tmp_path / "mcp_single"
    single = (
        await mcp.call_tool(
            "capture_player_screenshot",
            {"url_or_id": "https://y.qq.com/n/ryqq_v2/songDetail/97773", "output_dir": str(single_out)},
        )
    ).structured_content
    assert single["status"] == "OK"
    assert single["platform"] == "qq"
    assert Path(single["path"]).is_file()

    batch_out = tmp_path / "mcp_batch"
    batch = (
        await mcp.call_tool(
            "capture_player_screenshots_batch",
            {"items": ["https://y.qq.com/n/ryqq_v2/songDetail/97773"], "output_dir": str(batch_out)},
        )
    ).structured_content
    assert batch["ok"] == 1
    assert Path(batch["results"][0]["path"]).is_file()


def test_missing_websocket_lazy_import_fail_fast_and_doctor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clean_import = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "sys.modules['websocket'] = None; "
                "import music_material_agent.screenshots; "
                "import music_material_agent.screenshots.cdp; "
                "import music_material_agent.screenshots.service; "
                "import music_material_agent.materials"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert clean_import.returncode == 0, clean_import.stderr

    fake_exe = tmp_path / "chrome.exe"
    fake_exe.write_bytes(b"")
    monkeypatch.setenv("MUSIC_MATERIAL_BROWSER_EXE", str(fake_exe))
    monkeypatch.setitem(sys.modules, "websocket", None)

    popen_calls: list[Any] = []
    mkdtemp_calls: list[Any] = []
    monkeypatch.setattr(
        cdp_mod.subprocess,
        "Popen",
        lambda *args, **kwargs: popen_calls.append((args, kwargs)),
    )
    monkeypatch.setattr(
        cdp_mod.tempfile,
        "mkdtemp",
        lambda *args, **kwargs: mkdtemp_calls.append((args, kwargs)) or str(tmp_path / "unused"),
    )

    browser = CdpBrowser()
    assert browser.browser_exe == fake_exe.resolve()

    with pytest.raises(ImportError, match="music-material-agent\\[screenshots\\]") as exc_info:
        browser.start()
    assert "uv sync --extra screenshots" in str(exc_info.value)
    assert popen_calls == []
    assert mkdtemp_calls == []

    single = capture_player_screenshot(
        "https://y.qq.com/n/ryqq_v2/songDetail/97773",
        tmp_path,
    )
    assert single["status"] == "SCREENSHOT_FAILED"
    assert single["retryable"] is False
    assert "ImportError" in single["error"]
    assert "music-material-agent[screenshots]" in single["error"]
    assert "uv sync --extra screenshots" in single["error"]
    assert popen_calls == []

    start_calls = 0
    orig_start = CdpBrowser.start

    def _counting_start(self: CdpBrowser) -> None:
        nonlocal start_calls
        start_calls += 1
        orig_start(self)

    sleep_calls: list[float] = []
    monkeypatch.setattr(CdpBrowser, "start", _counting_start)
    monkeypatch.setattr(batch_mod.time, "sleep", lambda s: sleep_calls.append(s))

    batch_summary = capture_player_screenshots_batch(
        ["https://y.qq.com/n/ryqq_v2/songDetail/97773"],
        tmp_path,
        max_retries=2,
        delay_s=0.1,
    )
    assert start_calls == 1
    assert sleep_calls == []
    assert batch_summary["failed"] == 1
    assert batch_summary["results"][0]["status"] == "SCREENSHOT_FAILED"
    assert batch_summary["results"][0]["retryable"] is False
    assert "screenshots" in batch_summary["results"][0]["error"]

    cap_calls = 0

    def _raise_import_error(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal cap_calls
        cap_calls += 1
        raise ImportError('missing websocket-client; install "music-material-agent[screenshots]"')

    class _NoopBrowser:
        def __enter__(self) -> "_NoopBrowser":
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    direct_results, _ = run_resilient_screenshot_batch(
        [{"url_or_id": "97773", "output_dir": tmp_path, "platform": "qq", "platform_id": "97773"}],
        capture_fn=_raise_import_error,
        browser_factory=_NoopBrowser,
        max_retries=2,
        delay_s=0.1,
    )
    assert cap_calls == 1
    assert sleep_calls == []
    assert direct_results[0]["status"] == "SCREENSHOT_FAILED"
    assert direct_results[0]["retryable"] is False
    assert "screenshots" in direct_results[0]["error"]

    orig_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        doctor_mod.importlib.util,
        "find_spec",
        lambda name: None if name == "websocket" else orig_find_spec(name),
    )
    diag = doctor_mod.run_doctor()
    assert diag["ok"] is True
    assert diag["optional_adapters"]["websocket"] is False
    assert any("screenshots" in warning for warning in diag["warnings"])
