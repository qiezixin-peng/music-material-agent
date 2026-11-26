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
