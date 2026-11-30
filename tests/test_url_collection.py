from pathlib import Path

from music_material_agent.adapters.base import SearchResponse
from music_material_agent import url_collection


def test_soda_placeholder_page_is_delisted_not_ok(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        url_collection.GoMusicDlAdapter,
        "resolve_platform_id",
        lambda self, identifier: SearchResponse(
            backend="soda-agent-helper", platform="soda", query=identifier,
            status="RESOLVE_UNAVAILABLE", candidates=[], exhaustive=False,
        ),
    )
    monkeypatch.setattr(
        url_collection.ScraplingEvidenceCollector,
        "inspect",
        lambda self, url: {
            "final_url": url,
            "sha256": "a" * 64,
            "snapshot_path": str(tmp_path / "page.html"),
            "metadata": {
                "title_raw": "《-》@汽水音乐",
                "soda_track_id": None,
                "soda_placeholder_title": True,
            },
        },
    )
    result = url_collection.collect_music_url(
        "https://www.qishui.com/track/7672620321013090342",
        tmp_path,
        include_share_links=False,
        include_artist_detail=False,
    )
    assert result["status"] == "DELISTED_OR_UNAVAILABLE"


def test_page_language_does_not_override_native_language(monkeypatch, tmp_path: Path) -> None:
    native = {"platform_id": "1", "lyric_language": "ko", "lyric_source": "native"}
    monkeypatch.setattr(
        url_collection.GoMusicDlAdapter,
        "resolve_platform_id",
        lambda self, identifier: SearchResponse(
            backend="soda-agent-helper", platform="soda", query=identifier,
            status="OK", candidates=[native], exhaustive=False,
        ),
    )
    monkeypatch.setattr(
        url_collection.GoMusicDlAdapter,
        "enrich_candidate",
        lambda self, candidate, **kwargs: dict(candidate),
    )
    monkeypatch.setattr(
        url_collection.ScraplingEvidenceCollector,
        "inspect",
        lambda self, url: {
            "final_url": url, "sha256": "b" * 64,
            "snapshot_path": str(tmp_path / "page.html"),
            "metadata": {"lyric_language": "en", "lyric_source": "page", "soda_track_id": "1"},
        },
    )
    result = url_collection.collect_music_url(
        "https://www.qishui.com/track/1", tmp_path,
        include_share_links=False, include_artist_detail=False,
    )
    assert result["data"]["lyric_language"] == "ko"
    assert result["data"]["lyric_source"] == "native"


def test_collection_exception_is_credential_safe(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        url_collection.ScraplingEvidenceCollector,
        "inspect",
        lambda self, url: (_ for _ in ()).throw(
            RuntimeError("Authorization: Bearer hidden https://example.invalid/a?token=hidden Cookie: sid=hidden")
        ),
    )
    result = url_collection.collect_music_url(
        "https://music.163.com/song?id=1", tmp_path,
        include_share_links=False, include_artist_detail=False,
    )
    serialized = __import__("json").dumps(result)
    assert "hidden" not in serialized
    assert "REDACTED" in serialized


def test_soda_song_url_uses_douyin_ssr_route_and_preserves_zero_collect_and_instrumental(
    monkeypatch, tmp_path: Path
) -> None:
    inspected_urls: list[str] = []
    monkeypatch.setattr(
        url_collection.GoMusicDlAdapter,
        "resolve_platform_id",
        lambda self, identifier: SearchResponse(
            backend="soda-agent-helper",
            platform="soda",
            query=identifier,
            status="OK",
            candidates=[{"platform_id": identifier, "title_raw": "测试曲"}],
            exhaustive=False,
        ),
    )
    monkeypatch.setattr(
        url_collection.GoMusicDlAdapter,
        "enrich_candidate",
        lambda self, candidate, **kwargs: dict(candidate),
    )

    def fake_inspect(self, url: str):
        inspected_urls.append(url)
        return {
            "final_url": url,
            "sha256": "c" * 64,
            "snapshot_path": str(tmp_path / "page.html"),
            "metadata": {
                "soda_track_id": "7509082292974340137",
                "collect_count": 0,
                "comment_count": 0,
                "share_count": 0,
                "is_instrumental": True,
                "lyric_language": "zxx",
                "lyric_language_method": "platform_vocal_or_version",
                "lyric_source": "soda.track_info.vocal_or_title",
            },
        }

    monkeypatch.setattr(url_collection.ScraplingEvidenceCollector, "inspect", fake_inspect)
    result = url_collection.collect_music_url(
        "https://www.qishui.com/track/7509082292974340137",
        tmp_path,
        include_share_links=False,
        include_artist_detail=False,
    )
    assert inspected_urls == [
        "https://music.douyin.com/qishui/share/track?track_id=7509082292974340137"
    ]
    assert result["data"]["collect_count"] == 0
    assert result["data"]["is_instrumental"] is True
    assert result["data"]["lyric_language"] == "zxx"


def test_soda_delisted_song_skips_credit_merge_and_share_links(
    monkeypatch, tmp_path: Path
) -> None:
    share_called = False

    def fail_share(*args, **kwargs):
        nonlocal share_called
        share_called = True
        raise AssertionError("get_soda_share_links must not be called for delisted tracks")

    monkeypatch.setattr(url_collection, "get_soda_share_links", fail_share)
    monkeypatch.setattr(
        url_collection.GoMusicDlAdapter,
        "resolve_platform_id",
        lambda self, identifier: SearchResponse(
            backend="soda-agent-helper",
            platform="soda",
            query=identifier,
            status="RESOLVE_UNAVAILABLE",
            candidates=[],
            exhaustive=False,
        ),
    )
    monkeypatch.setattr(
        url_collection.ScraplingEvidenceCollector,
        "inspect",
        lambda self, url: {
            "final_url": url,
            "sha256": "d" * 64,
            "snapshot_path": str(tmp_path / "delisted.html"),
            "metadata": {
                "title_raw": "《-》@汽水音乐",
                "soda_track_id": None,
                "soda_placeholder_title": True,
                "soda_status_code": 1000091,
                "collect_count": None,
            },
        },
    )
    result = url_collection.collect_music_url(
        "https://www.qishui.com/track/7583164775377307686",
        tmp_path,
        include_share_links=True,
        include_artist_detail=False,
    )
    assert result["status"] == "DELISTED_OR_UNAVAILABLE"
    assert share_called is False
    assert result["data"]["title_raw"] is None
    assert "collect_count" not in result["data"]
    assert [e["kind"] for e in result["evidence"]] == ["official_page_snapshot"]


def test_resolve_qq_short_link_allowlists_hosts_and_rejects_external_redirect(monkeypatch) -> None:
    import httpx
    import pytest

    def fake_get(url: str, **kwargs):
        if "good" in url:
            return httpx.Response(
                302,
                headers={"Location": "https://i.y.qq.com/v8/playsong.html?songid=443857713#wechat_redirect"},
                request=httpx.Request("GET", url),
            )
        if url.startswith("https://i.y.qq.com/"):
            return httpx.Response(
                302,
                headers={"Location": "https://i2.y.qq.com/n3/other/pages/playsong/index.html?songid=443857713"},
                request=httpx.Request("GET", url),
            )
        if url.startswith("https://i2.y.qq.com/"):
            return httpx.Response(
                302,
                headers={"Location": "https://y.qq.com/n/ryqq_v2/songDetail/443857713?ADTAG=h5_play_song"},
                request=httpx.Request("GET", url),
            )
        if url.startswith("https://y.qq.com/"):
            return httpx.Response(200, request=httpx.Request("GET", url))
        if "spoof1" in url:
            return httpx.Response(
                302,
                headers={"Location": "https://evil-y.qq.com/x"},
                request=httpx.Request("GET", url),
            )
        return httpx.Response(
            302,
            headers={"Location": "https://y.qq.com.evil.example/x"},
            request=httpx.Request("GET", url),
        )

    monkeypatch.setattr(url_collection.httpx, "get", fake_get)
    resolved = url_collection.resolve_qq_short_link("https://c6.y.qq.com/base/fcgi-bin/u?__=good1234")
    assert resolved == "https://y.qq.com/n/ryqq_v2/songDetail/443857713?ADTAG=h5_play_song"

    with pytest.raises(ValueError, match="outside official QQ hosts"):
        url_collection.resolve_qq_short_link("https://c6.y.qq.com/base/fcgi-bin/u?__=spoof1")

    with pytest.raises(ValueError, match="outside official QQ hosts"):
        url_collection.resolve_qq_short_link("https://c6.y.qq.com/base/fcgi-bin/u?__=spoof2")


def test_collect_music_url_resolves_qq_short_link(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        url_collection,
        "resolve_qq_short_link",
        lambda url: "https://y.qq.com/n/ryqq_v2/songDetail/443857713?ADTAG=h5_play_song",
    )
    monkeypatch.setattr(
        url_collection.MusicDlAdapter,
        "resolve_platform_id",
        lambda self, identifier: SearchResponse(
            backend="musicdl",
            platform="qq",
            query=identifier,
            status="OK",
            candidates=[
                {
                    "platform": "qq",
                    "platform_id": "0003DWmI0RsxtB",
                    "title_raw": "为你拨云放晴",
                    "artists_raw": "DJ喜仔",
                    "album_raw": "为你拨云放晴",
                    "album_id": "003b8jaB3v2BEO",
                    "artist_ids": ["002nVzOI0O0LFq"],
                }
            ],
            exhaustive=False,
        ),
    )
    monkeypatch.setattr(
        url_collection.MusicDlAdapter,
        "enrich_candidate",
        lambda self, candidate: {**candidate, "album_description_raw": "为你拨云放晴\n纯音乐作品"},
    )
    monkeypatch.setattr(
        url_collection.ScraplingEvidenceCollector,
        "inspect",
        lambda self, url: {
            "final_url": url,
            "sha256": "e" * 64,
            "snapshot_path": str(tmp_path / "qq.html"),
            "metadata": {"title_raw": "为你拨云放晴"},
        },
    )

    result = url_collection.collect_music_url(
        "https://c6.y.qq.com/base/fcgi-bin/u?__=emXwgNCA9LAH",
        tmp_path,
        include_share_links=False,
        include_artist_detail=False,
    )
    assert result["status"] == "OK"
    assert result["platform"] == "qq"
    assert result["platform_id"] == "443857713"
    assert result["resolved_input_url"].startswith("https://y.qq.com/n/ryqq_v2/songDetail/443857713")
    assert result["evidence"][0]["kind"] == "official_short_link_redirect"
    assert result["data"]["album_description_raw"] == "为你拨云放晴\n纯音乐作品"
