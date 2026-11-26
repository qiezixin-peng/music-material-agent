from pathlib import Path

from music_material_agent import url_batch


def test_url_batch_uses_persistent_cache_across_batches(monkeypatch, tmp_path: Path) -> None:
    calls = 0

    def collect(url, trace_dir, **kwargs):
        nonlocal calls
        calls += 1
        return {"status": "OK", "platform": "netease", "platform_id": "123", "input_url": url}

    monkeypatch.setattr(url_batch, "collect_music_url", collect)
    url = "https://music.163.com/song?id=123"
    first = url_batch.collect_music_urls_batch(
        [url], trace_root=tmp_path / "traces", cache_path=tmp_path / "cache.sqlite", batch_id="one"
    )
    second = url_batch.collect_music_urls_batch(
        [url], trace_root=tmp_path / "traces", cache_path=tmp_path / "cache.sqlite", batch_id="two"
    )
    assert calls == 1
    assert first["cache_hits"] == 0
    assert second["cache_hits"] == 1


def test_url_batch_resumes_completed_items(monkeypatch, tmp_path: Path) -> None:
    calls = 0

    def collect(url, trace_dir, **kwargs):
        nonlocal calls
        calls += 1
        return {"status": "OK", "platform": "netease", "platform_id": "123", "input_url": url}

    monkeypatch.setattr(url_batch, "collect_music_url", collect)
    arguments = dict(
        urls=["https://music.163.com/song?id=123"],
        trace_root=tmp_path / "traces",
        cache_path=tmp_path / "cache.sqlite",
        batch_id="resume",
    )
    url_batch.collect_music_urls_batch(**arguments)
    resumed = url_batch.collect_music_urls_batch(**arguments)
    assert calls == 1
    assert resumed["resume_hits"] == 1


def test_url_batch_reports_partial_when_item_failed(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        url_batch,
        "collect_music_url",
        lambda *args, **kwargs: {"status": "SEARCH_PARTIAL", "error": "temporary"},
    )

    result = url_batch.collect_music_urls_batch(
        ["https://music.163.com/song?id=123"],
        trace_root=tmp_path / "traces",
        cache_path=tmp_path / "cache.sqlite",
        batch_id="partial",
    )

    assert result["status"] == "SEARCH_PARTIAL"
    assert result["failed"] == 1


def test_url_batch_does_not_resume_changed_input_at_same_index(monkeypatch, tmp_path: Path) -> None:
    calls: list[str] = []

    def collect(url, trace_dir, **kwargs):
        calls.append(url)
        return {"status": "OK", "platform": "netease", "input_url": url}

    monkeypatch.setattr(url_batch, "collect_music_url", collect)
    common = {
        "trace_root": tmp_path / "traces",
        "cache_path": tmp_path / "cache.sqlite",
        "batch_id": "reused-id",
    }
    url_batch.collect_music_urls_batch(["https://music.163.com/song?id=123"], **common)
    changed = url_batch.collect_music_urls_batch(
        ["https://music.163.com/song?id=456"], **common
    )

    assert calls == [
        "https://music.163.com/song?id=123",
        "https://music.163.com/song?id=456",
    ]
    assert changed["resume_hits"] == 0
    assert changed["results"][0]["input_url"].endswith("id=456")
