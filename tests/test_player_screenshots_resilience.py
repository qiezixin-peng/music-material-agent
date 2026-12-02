from __future__ import annotations

import io
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any

from openpyxl import Workbook
from PIL import Image, ImageDraw

import music_material_agent.materials as materials_mod
import music_material_agent.screenshots.batch as batch_mod
from music_material_agent.materials import run_material_batch
from music_material_agent.screenshots import (
    capture_player_screenshots_batch,
    resolve_soda_tracks,
    run_resilient_screenshot_batch,
    validate_existing_screenshot,
)
from music_material_agent.service import MusicMaterialService


def _make_sample_bytes(fmt: str = "PNG", size: tuple[int, int] = (1000, 1000), *, solid: bool = False) -> bytes:
    img = Image.new("RGB", size, (24, 28, 32))
    if not solid:
        draw = ImageDraw.Draw(img)
        draw.rectangle((100, 80, size[0] - 100, size[1] - 180), fill=(210, 195, 160))
        draw.rectangle((140, size[1] - 140, size[0] - 140, size[1] - 80), fill=(245, 245, 245))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


class _TrackedBrowser:
    def __init__(self, log: list[_TrackedBrowser], *, browser_id: int) -> None:
        self.browser_id = browser_id
        self.entered = False
        self.exited = False
        log.append(self)

    def __enter__(self) -> "_TrackedBrowser":
        self.entered = True
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.exited = True


def test_validate_existing_screenshot_edge_cases(tmp_path: Path) -> None:
    png_path = tmp_path / "ok.png"
    png_path.write_bytes(_make_sample_bytes("PNG", (1000, 1000)))
    meta = validate_existing_screenshot(png_path, output_format="png", square_size=1000)
    assert meta is not None
    assert meta["format"] == "png"
    assert (meta["width"], meta["height"]) == (1000, 1000)
    assert meta["sha256"]

    jpg_path = tmp_path / "ok.jpg"
    jpg_path.write_bytes(_make_sample_bytes("JPEG", (1000, 1000)))
    jpg_meta = validate_existing_screenshot(jpg_path, output_format="jpg", square_size=1000)
    assert jpg_meta is not None
    assert jpg_meta["format"] == "jpg"

    assert validate_existing_screenshot(tmp_path / "missing.png") is None

    empty = tmp_path / "empty.png"
    empty.write_bytes(b"")
    assert validate_existing_screenshot(empty) is None

    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(b"not-an-image")
    assert validate_existing_screenshot(corrupt) is None

    blank = tmp_path / "blank.png"
    blank.write_bytes(_make_sample_bytes("PNG", (1000, 1000), solid=True))
    assert validate_existing_screenshot(blank) is None

    wrong_dim = tmp_path / "small.png"
    wrong_dim.write_bytes(_make_sample_bytes("PNG", (600, 600)))
    assert validate_existing_screenshot(wrong_dim, square_size=1000) is None

    assert validate_existing_screenshot(png_path, output_format="jpg", square_size=1000) is None
    assert validate_existing_screenshot(png_path, output_format="png", square_size=1000, max_size_bytes=64) is None


def test_batch_browser_rotation_and_crash_recovery(tmp_path: Path) -> None:
    browsers: list[_TrackedBrowser] = []

    def factory() -> _TrackedBrowser:
        return _TrackedBrowser(browsers, browser_id=len(browsers) + 1)

    tasks = [{"url_or_id": f"760324921721023890{i}", "output_dir": tmp_path, "platform": "soda"} for i in range(5)]
    results, captcha = run_resilient_screenshot_batch(
        tasks,
        capture_fn=lambda uid, out_dir, **kw: {"status": "OK", "platform_id": uid, "browser_id": kw["browser"].browser_id},
        browser_factory=factory,
        restart_every=2,
        delay_s=0.0,
    )
    assert captcha is False
    assert [r["browser_id"] for r in results] == [1, 1, 2, 2, 3]
    assert len(browsers) == 3
    assert all(b.entered and b.exited for b in browsers)

    crash_browsers: list[_TrackedBrowser] = []
    seen: dict[str, int] = {}

    def flaky_capture(uid: str, out_dir: Path, **kw: Any) -> dict[str, Any]:
        seen[uid] = seen.get(uid, 0) + 1
        if uid == "1" and seen[uid] == 1:
            return {"status": "SCREENSHOT_FAILED", "error": "temporary timeout"}
        if uid == "2" and seen[uid] == 1:
            raise RuntimeError("Target closed")
        return {"status": "OK", "platform_id": uid, "browser_id": kw["browser"].browser_id}

    crash_tasks = [{"url_or_id": uid, "output_dir": tmp_path, "platform": "soda"} for uid in ("1", "2", "3")]
    crash_res, _ = run_resilient_screenshot_batch(
        crash_tasks,
        capture_fn=flaky_capture,
        browser_factory=lambda: _TrackedBrowser(crash_browsers, browser_id=len(crash_browsers) + 1),
        max_retries=2,
        delay_s=0.0,
    )
    assert [r["status"] for r in crash_res] == ["OK", "OK", "OK"]
    assert len(crash_browsers) == 3
    assert all(b.exited for b in crash_browsers)


def test_batch_smart_partial_recheck_and_captcha_breaker(tmp_path: Path) -> None:
    calls: dict[str, int] = {}

    def capture_partial(uid: str, out_dir: Path, **kw: Any) -> dict[str, Any]:
        calls[uid] = calls.get(uid, 0) + 1
        if uid == "slow_vip" and calls[uid] == 1:
            return {"status": "SCREENSHOT_PARTIAL", "hydration_timed_out": True, "ssr_has_credits": True}
        if uid == "slow_vip":
            return {"status": "OK", "platform_id": uid}
        return {"status": "SCREENSHOT_PARTIAL", "hydration_timed_out": False, "ssr_has_credits": False}

    browsers: list[_TrackedBrowser] = []
    partial_tasks = [
        {"url_or_id": "slow_vip", "output_dir": tmp_path, "platform": "soda"},
        {"url_or_id": "genuinely_empty", "output_dir": tmp_path, "platform": "soda"},
    ]
    partial_res, _ = run_resilient_screenshot_batch(
        partial_tasks,
        capture_fn=capture_partial,
        browser_factory=lambda: _TrackedBrowser(browsers, browser_id=len(browsers) + 1),
        max_retries=2,
        delay_s=0.0,
    )
    assert [r["status"] for r in partial_res] == ["OK", "SCREENSHOT_PARTIAL"]
    assert calls == {"slow_vip": 2, "genuinely_empty": 1}

    cap_browsers: list[_TrackedBrowser] = []
    cap_calls: list[str] = []

    def capture_captcha(uid: str, out_dir: Path, **kw: Any) -> dict[str, Any]:
        cap_calls.append(uid)
        return {"status": "CAPTCHA_OR_LOGIN_REQUIRED", "platform_id": uid}

    cap_tasks = [{"url_or_id": uid, "output_dir": tmp_path, "platform": "soda"} for uid in ("a", "b", "c")]
    cap_res, triggered = run_resilient_screenshot_batch(
        cap_tasks,
        capture_fn=capture_captcha,
        browser_factory=lambda: _TrackedBrowser(cap_browsers, browser_id=len(cap_browsers) + 1),
        stop_on_captcha=True,
        delay_s=0.0,
    )
    assert triggered is True
    assert [r["status"] for r in cap_res] == ["CAPTCHA_OR_LOGIN_REQUIRED", "CAPTCHA_ABORTED", "CAPTCHA_ABORTED"]
    assert cap_calls == ["a"]
    assert len(cap_browsers) == 1 and cap_browsers[0].exited


def test_batch_backfill_skip_existing_and_concurrency(monkeypatch, tmp_path: Path) -> None:
    created: list[Any] = []
    png_bytes = _make_sample_bytes("PNG", (640, 640))

    class _FakeConcurBrowser:
        def __init__(self) -> None:
            self._tid = ""
            created.append(self)

        def __enter__(self) -> "_FakeConcurBrowser":
            return self

        def __exit__(self, exc_type, exc, tb) -> None:
            return None

        def set_viewport(self, w: int, h: int, *, device_scale_factor: float = 2.0) -> None:
            return None

        def navigate(self, url: str, *, timeout_s: float = 25.0) -> None:
            self._tid = url.split("track_id=")[-1]

        def wait_for(self, js: str, *, timeout_s: float = 15.0, poll_s: float = 0.25) -> bool:
            return True

        def evaluate(self, js: str) -> Any:
            if "hasCaptcha" in js:
                return {"title": "同首歌", "docTitle": "《同首歌》@汽水音乐", "coverLoaded": True, "hasCaptcha": False}
            return {
                "titleVisible": "同首歌",
                "artistVisible": f"歌手{self._tid[-1]}",
                "visibleLyrics": ["作曲：测试", "作词：测试"],
                "clip": {"x": 20, "y": 20, "width": 600, "height": 600, "scale": 1},
            }

        def capture_png(self, clip: dict[str, float] | None = None) -> bytes:
            return png_bytes

    monkeypatch.setattr("music_material_agent.screenshots.service.CdpBrowser", _FakeConcurBrowser)

    dir_a = tmp_path / "歌手A-曲目甲"
    dir_b = tmp_path / "歌手B-曲目乙"
    items = [
        {"platform": "soda", "track_id": "7600000000000000001", "title": "曲目甲", "output_dir": str(dir_a), "filename_stem": "曲目甲"},
        {"platform": "soda", "track_id": "7600000000000000002", "title": "曲目乙", "output_dir": str(dir_b), "filename_stem": "曲目乙"},
    ]
    first = capture_player_screenshots_batch(items, tmp_path, delay_s=0.0)
    assert first["ok"] == 2
    assert (dir_a / "曲目甲.png").is_file()
    assert (dir_b / "曲目乙.png").is_file()
    assert len(created) == 1

    created.clear()
    resumed = capture_player_screenshots_batch(items, tmp_path, skip_existing=True, delay_s=0.0)
    assert resumed["skipped"] == 2
    assert resumed["ok"] == 0
    assert len(created) == 0

    (dir_b / "曲目乙.png").write_bytes(b"corrupt")
    repaired = capture_player_screenshots_batch(items, tmp_path, skip_existing=True, delay_s=0.0)
    assert repaired["skipped"] == 1
    assert repaired["ok"] == 1
    assert len(created) == 1
    assert validate_existing_screenshot(dir_b / "曲目乙.png") is not None

    concur_dir = tmp_path / "concurrent"
    concur_items = [{"platform": "soda", "platform_id": f"760000000000000001{i}", "output_dir": str(concur_dir)} for i in range(6)]
    concur_res = capture_player_screenshots_batch(concur_items, concur_dir, concurrency=2, delay_s=0.0)
    assert concur_res["total"] == 6
    assert concur_res["ok"] == 6
    assert len(list(concur_dir.glob("*.png"))) == 6


def _soda_html(tid: str, title: str, artist: str, album: str, album_tracks: list[dict[str, Any]], lyrics: list[str] | None = None) -> str:
    payload = {
        "loaderData": {
            "track_page": {
                "audioWithLyricsOption": {
                    "track_id": tid,
                    "trackName": title,
                    "artistName": artist,
                    "trackInfo": {"id": tid, "name": title, "artists": [{"name": artist}], "album": {"name": album}},
                    "lyrics": {"sentences": [{"text": ln} for ln in (lyrics or [])]},
                    "albumTracks": [{"track": t} for t in album_tracks],
                }
            }
        }
    }
    return f"<html><script>_ROUTER_DATA = {json.dumps(payload, ensure_ascii=False)};</script></html>"


def test_resolve_soda_tracks_multihop_and_sqlite_seeds(tmp_path: Path) -> None:
    db_path = tmp_path / "jobs.sqlite"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE observations (platform TEXT, data_json TEXT)")
    con.execute(
        "INSERT INTO observations VALUES (?, ?)",
        ("soda", json.dumps({"platform_id": "1001", "title_raw": "绝版的昨天", "artists_raw": "椰奶国际大酒店", "album_raw": "绝版的昨天"})),
    )
    con.commit()
    con.close()

    album = "绝版的昨天"
    artist = "椰奶国际大酒店"
    first_ten = [
        {"id": str(1002 + i), "name": f"绝版的昨天（v{i}）", "artists": [{"name": artist}], "album": {"name": album}}
        for i in range(10)
    ]
    first_ten[1]["name"] = "绝版的昨天（1.2x）"  # id 1003
    track_12 = {"id": "1012", "name": "绝版的昨天（0.8x）", "artists": [{"name": artist}], "album": {"name": album}}

    pages = {
        "1001": _soda_html("1001", "绝版的昨天", artist, album, first_ten, ["作曲：A", "作词：B"]),
        "1002": _soda_html("1002", "绝版的昨天（v0）", artist, album, [first_ten[0], track_12]),
    }
    for item in first_ten[1:]:
        pages[item["id"]] = _soda_html(item["id"], item["name"], artist, album, [item, first_ten[0]])

    targets = [
        {"title": "绝版的昨天", "artist": artist, "album": album},
        {"title": "绝版的昨天（1.2x）", "artist": artist, "album": album},
        {"title": "绝版的昨天（0.8x）", "artist": artist, "album": album},
        {"title": "绝版的昨天（不存在版）", "artist": artist, "album": album},
    ]
    res = resolve_soda_tracks(targets, jobs_db_path=db_path, max_hops=2, fetch_html=lambda tid: pages[tid])
    assert res["resolved_count"] == 3
    assert res["unresolved_count"] == 1
    assert res["hops_executed"] == 2
    by_title = {item["title"]: item for item in res["resolved"]}
    assert by_title["绝版的昨天"]["track_id"] == "1001"
    assert by_title["绝版的昨天（1.2x）"]["track_id"] == "1003"
    assert by_title["绝版的昨天（0.8x）"]["track_id"] == "1012"
    assert res["unresolved"][0]["title"] == "绝版的昨天（不存在版）"


def test_materials_batch_recovers_mid_batch_screenshot_failure(
    service: MusicMaterialService, monkeypatch, tmp_path: Path
) -> None:
    wb = Workbook()
    ws = wb.active
    ws.append(["歌曲名"])
    ws.append(["歌一"])
    ws.append(["歌二"])
    xlsx = tmp_path / "jobs.xlsx"
    wb.save(xlsx)
    job_id = service.create_job(str(xlsx))["job_id"]
    rows = service.get_rows(job_id)["rows"]
    service.claim_partition(job_id, "soda", "soda-agent")
    for idx, row in enumerate(rows, 1):
        service.record_observation(
            job_id,
            row["row_id"],
            "soda",
            "soda-agent",
            "FOUND_EXACT",
            data={"platform_id": f"760324921721023890{idx}", "title_raw": f"歌{idx}", "artists_raw": "歌手"},
        )

    browsers: list[_TrackedBrowser] = []
    attempts: dict[str, int] = {}

    def fake_capture(url_or_id: str, output_dir: Path, **kw: Any) -> dict[str, Any]:
        attempts[url_or_id] = attempts.get(url_or_id, 0) + 1
        if url_or_id.endswith("2") and attempts[url_or_id] == 1:
            return {"status": "SCREENSHOT_FAILED", "platform": "soda", "platform_id": url_or_id, "error": "cdp drop"}
        dest = Path(output_dir) / f"{url_or_id}.png"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(_make_sample_bytes("PNG", (1000, 1000)))
        return {"status": "OK", "platform": "soda", "platform_id": url_or_id, "path": str(dest), "filename": dest.name}

    monkeypatch.setattr(materials_mod, "CdpBrowser", lambda: _TrackedBrowser(browsers, browser_id=len(browsers) + 1))
    monkeypatch.setattr(materials_mod, "capture_player_screenshot", fake_capture)
    monkeypatch.setattr(batch_mod.time, "sleep", lambda _s: None)

    out = run_material_batch(service, job_id, "soda", "asset-agent", max_rows=2, include_player_screenshot=True)
    assert len(browsers) == 2
    assert all(b.exited for b in browsers)
    assert all(item["materials"]["player_screenshot"] == "OK" for item in out["processed"])
    assert out["progress"]["kinds"]["player_screenshot"] == {"OK": 2}
    assert out["progress"]["complete"] is True
