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


def test_url_batch_statuses_reflect_business_outcomes(monkeypatch, tmp_path: Path) -> None:
    outcomes = {
        "1": "OK",
        "2": "DELISTED_OR_UNAVAILABLE",
        "3": "SEARCH_UNAVAILABLE",
        "4": "SEARCH_PARTIAL",
    }

    def collect(url, trace_dir, **kwargs):
        return {"status": outcomes[url.rsplit("=", 1)[-1]]}

    monkeypatch.setattr(url_batch, "collect_music_url", collect)

    def run(name: str, identifiers: list[str]):
        return url_batch.collect_music_urls_batch(
            [f"https://music.163.com/song?id={identifier}" for identifier in identifiers],
            trace_root=tmp_path / "traces",
            cache_path=tmp_path / f"{name}.sqlite",
            batch_id=name,
        )

    assert run("all-success", ["1", "2"])["status"] == "OK"
    assert run("some-success", ["1", "3"])["status"] == "SEARCH_PARTIAL"
    assert run("all-failed", ["3", "3"])["status"] == "SEARCH_UNAVAILABLE"
    assert run("all-partial", ["4", "4"])["status"] == "SEARCH_PARTIAL"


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


def test_url_batch_does_not_resume_reordered_inputs_or_changed_parameters(monkeypatch, tmp_path: Path) -> None:
    calls: list[tuple[str, bool]] = []

    def collect(url, trace_dir, **kwargs):
        calls.append((url, kwargs["include_share_links"]))
        return {"status": "OK", "input_url": url}

    monkeypatch.setattr(url_batch, "collect_music_url", collect)
    common = {
        "trace_root": tmp_path / "traces",
        "cache_path": tmp_path / "cache.sqlite",
        "batch_id": "stable-fingerprint",
    }
    first_urls = ["https://music.163.com/song?id=1", "https://music.163.com/song?id=2"]
    url_batch.collect_music_urls_batch(first_urls, **common)
    reordered = url_batch.collect_music_urls_batch(list(reversed(first_urls)), **common)
    changed_params = url_batch.collect_music_urls_batch(
        list(reversed(first_urls)), include_share_links=True, **common
    )

    assert reordered["resume_hits"] == 0
    assert [item["input_url"] for item in reordered["results"]] == list(reversed(first_urls))
    assert changed_params["resume_hits"] == 0
    assert len(calls) == 4
    assert calls[-1][1] is True


def test_url_batch_fingerprint_files_do_not_contain_query_credentials(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(url_batch, "collect_music_url", lambda *args, **kwargs: {"status": "OK"})
    secret = "credential-value"
    result = url_batch.collect_music_urls_batch(
        [f"https://example.invalid/song?token={secret}&id=1"],
        trace_root=tmp_path / "traces",
        cache_path=tmp_path / "cache.sqlite",
        batch_id="credential-safe",
    )

    checkpoint = tmp_path / "traces" / "credential-safe" / "items" / "00000000.json"
    manifest = tmp_path / "traces" / "credential-safe" / "manifest.json"
    assert secret not in checkpoint.read_text(encoding="utf-8")
    assert secret not in manifest.read_text(encoding="utf-8")
    assert len(result["input_fingerprint"]) == 64


def test_url_batch_checkpoint_redacts_exception_and_headers(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        url_batch,
        "collect_music_url",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("Authorization: Bearer hidden https://example.invalid/a?access_token=hidden Cookie: sid=hidden")
        ),
    )
    url_batch.collect_music_urls_batch(
        ["https://music.163.com/song?id=1"], trace_root=tmp_path / "traces",
        cache_path=tmp_path / "cache.sqlite", batch_id="redacted-error",
    )
    checkpoint = (tmp_path / "traces" / "redacted-error" / "items" / "00000000.json").read_text("utf-8")
    assert "hidden" not in checkpoint
    assert "REDACTED" in checkpoint


def test_url_batch_resume_retries_failed_items_and_does_not_cache_failures(
    monkeypatch, tmp_path: Path
) -> None:
    calls: list[str] = []
    fail_second = True

    def collect(url, trace_dir, **kwargs):
        calls.append(url)
        if url.endswith("id=2") and fail_second:
            return {"status": "SEARCH_UNAVAILABLE", "input_url": url}
        return {"status": "OK", "input_url": url}

    monkeypatch.setattr(url_batch, "collect_music_url", collect)
    cache_path = tmp_path / "cache.sqlite"
    urls = ["https://music.163.com/song?id=1", "https://music.163.com/song?id=2"]

    first = url_batch.collect_music_urls_batch(
        urls, trace_root=tmp_path / "traces", cache_path=cache_path, batch_id="retry-resume"
    )
    assert first["status"] == "SEARCH_PARTIAL"
    assert first["failed"] == 1
    assert url_batch.MusicUrlCache(cache_path).get("netease:song:2:share=0:artist=0") is None

    fail_second = False
    second = url_batch.collect_music_urls_batch(
        urls, trace_root=tmp_path / "traces", cache_path=cache_path, batch_id="retry-resume"
    )
    assert second["status"] == "OK"
    assert second["failed"] == 0
    assert second["resume_hits"] == 1
    assert calls == [urls[0], urls[1], urls[1]] or calls == [urls[1], urls[0], urls[1]]


def test_url_batch_retry_failed_ignores_legacy_and_failed_sqlite_cache_entries(
    monkeypatch, tmp_path: Path
) -> None:
    import json
    import sqlite3
    import time

    cache_path = tmp_path / "cache.sqlite"
    url_batch.MusicUrlCache(cache_path)
    expires = time.time() + 3600
    with sqlite3.connect(cache_path) as connection:
        connection.execute(
            "INSERT INTO url_cache(cache_key,schema_version,stored_at,expires_at,payload_json) VALUES(?,?,?,?,?)",
            (
                "netease:song:10:share=0:artist=0",
                1,
                time.time(),
                expires,
                json.dumps({"status": "SEARCH_UNAVAILABLE"}),
            ),
        )
        connection.execute(
            "INSERT INTO url_cache(cache_key,schema_version,stored_at,expires_at,payload_json) VALUES(?,?,?,?,?)",
            (
                "netease:song:20:share=0:artist=0",
                url_batch._CACHE_SCHEMA,
                time.time(),
                expires,
                json.dumps({"status": "SEARCH_PARTIAL"}),
            ),
        )

    calls: list[str] = []

    def collect(url, trace_dir, **kwargs):
        calls.append(url)
        return {"status": "OK", "input_url": url}

    monkeypatch.setattr(url_batch, "collect_music_url", collect)
    urls = [
        "https://music.163.com/song?id=10",
        "https://music.163.com/song?id=20",
    ]
    result = url_batch.collect_music_urls_batch(
        urls,
        trace_root=tmp_path / "traces",
        cache_path=cache_path,
        batch_id="ignore-stale-and-failed-cache",
        retry_failed=True,
    )
    assert result["status"] == "OK"
    assert result["cache_hits"] == 0
    assert set(calls) == set(urls)
