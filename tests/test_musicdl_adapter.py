from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from types import SimpleNamespace

from music_material_agent.adapters.base import SearchRequest
from music_material_agent.adapters import go_music_dl_adapter as go_music_dl_adapter_module
from music_material_agent.adapters import musicdl_adapter as musicdl_adapter_module
from music_material_agent.adapters.musicdl_adapter import (
    MusicDlAdapter,
    _detail_metadata_candidate,
    _qq_metadata_candidate,
    song_info_to_candidate,
)
from music_material_agent.adapters.musicdl_enrichment import normalize_release_date


@dataclass
class FakeSong:
    identifier: str = "123"
    song_name: str = "平台原始歌名"
    singers: str = "艺人甲,艺人乙"
    album: str = "平台原始专辑"
    duration_s: int = 180
    duration: str = "00:03:00"
    cover_url: str = "https://example.invalid/cover.jpg"
    lyric: str = "[00:00.00]歌词"
    download_url: str = "https://example.invalid/audio"
    ext: str = "flac"
    file_size_bytes: int = 100
    bitrate: int = 1000
    codec: str = "flac"
    samplerate: int = 44100
    channels: int = 2
    root_source: str = "official"
    raw_data: dict | None = None


class FakeClient:
    def search(self, keyword: str):
        assert keyword == "测试歌曲"
        return {"NeteaseMusicClient": [FakeSong()]}


def test_musicdl_adapter_preserves_platform_fields_and_hides_url(tmp_path: Path) -> None:
    captured = {}

    def factory(**kwargs):
        captured.update(kwargs)
        return FakeClient()

    adapter = MusicDlAdapter("netease", work_dir=tmp_path, client_factory=factory)
    response = adapter.search(SearchRequest(platform="netease", query="测试歌曲"))
    assert response.status == "OK"
    assert response.exhaustive is False
    assert captured["music_sources"] == ["NeteaseMusicClient"]
    candidate = response.candidates[0]
    assert candidate["title_raw"] == "平台原始歌名"
    assert candidate["artists"] == ["艺人甲", "艺人乙"]
    assert candidate["audio"]["available"] is True
    assert "download_url" not in candidate


def test_musicdl_extracts_only_allowlisted_netease_release_metadata() -> None:
    song = FakeSong(raw_data={
        "search": {"publishTime": 737308800000, "secret": "do-not-copy"},
        "download": {"url": "https://expiring.invalid/audio?token=secret"},
    })
    candidate = song_info_to_candidate(song, "netease")
    assert candidate["release_date"] == "1993-05-14"
    assert candidate["metadata_evidence"] == [{
        "field": "release_date",
        "source": "musicdl.raw_data.search.publishTime",
    }, {
        "field": "song_url",
        "source": "netease.verified_id_route",
    }]
    assert candidate["song_url"] == "https://music.163.com/#/song?id=123"
    assert "raw_data" not in candidate
    assert "secret" not in repr(candidate)


def test_musicdl_extracts_kugou_release_and_expands_avatar_template() -> None:
    song = FakeSong(raw_data={
        "search": {"PublishDate": "1993-05-14"},
        "lyric": {"artists": [{"base": {"avatar": "http://img.test/{size}/artist.jpg"}}]},
    })
    candidate = song_info_to_candidate(song, "kugou")
    assert candidate["release_date"] == "1993-05-14"
    assert candidate["artist_avatar_url"] == "http://img.test/400/artist.jpg"


def test_musicdl_constructs_reviewed_kuwo_avatar_url() -> None:
    song = FakeSong(raw_data={"search": {"web_artistpic_short": "120/s4s56/58/291211030.jpg"}})
    candidate = song_info_to_candidate(song, "kuwo")
    assert candidate["artist_avatar_url"] == (
        "https://img1.kuwo.cn/star/starheads/120/s4s56/58/291211030.jpg"
    )


def test_musicdl_constructs_reviewed_qq_avatar_url() -> None:
    song = FakeSong(raw_data={
        "search": {"singer": [{"mid": "002pUZT93gF4Cu", "name": "BEYOND"}]}
    })
    candidate = song_info_to_candidate(song, "qq")
    assert candidate["artist_avatar_url"] == (
        "https://y.gtimg.cn/music/photo_new/T001R500x500M000002pUZT93gF4Cu.jpg"
    )


def test_release_date_rejects_partial_or_invalid_dates() -> None:
    assert normalize_release_date("1993") is None
    assert normalize_release_date("1993-02-30") is None
    assert normalize_release_date(None) is None
    assert normalize_release_date(0) is None


def test_qq_official_metadata_candidate_survives_missing_audio() -> None:
    candidate = _qq_metadata_candidate({
        "mid": "001yS0N33yPm1B",
        "title": "海阔天空",
        "singer": [{"mid": "002pUZT93gF4Cu", "name": "BEYOND"}],
        "album": {"mid": "002qcJuX3lO3EZ", "title": "乐与怒"},
        "interval": 324,
        "time_public": "1993-05-14",
        "file": {"media_mid": "must-not-be-copied"},
    })
    assert candidate["platform_id"] == "001yS0N33yPm1B"
    assert candidate["album_id"] == "002qcJuX3lO3EZ"
    assert candidate["release_date"] == "1993-05-14"
    assert candidate["audio"]["available"] is False
    assert candidate["metadata_only"] is True
    assert candidate["artist_avatar_url"].endswith("002pUZT93gF4Cu.jpg")
    assert "must-not-be-copied" not in repr(candidate)


def test_qq_adapter_falls_back_to_official_search_metadata(tmp_path: Path) -> None:
    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "music.search.SearchCgiService.DoSearchForQQMusicMobile": {
                    "code": 0,
                    "data": {"body": {"item_song": [{
                        "mid": "qq-mid",
                        "title": "平台歌名",
                        "singer": [{"mid": "artist-mid", "name": "歌手"}],
                        "album": {"mid": "album-mid", "title": "专辑"},
                        "interval": 180,
                        "time_public": "2020-01-02",
                    }]}},
                }
            }

    class FakeSource:
        use_encrypted_endpoint = False

        def _constructsearchurls(self, keyword: str):
            assert keyword == "测试歌曲"
            return [{"url": "https://u.y.qq.com/search", "page_no": 1, "data": b"{}"}]

        def post(self, url: str, **kwargs):
            assert kwargs["data"] == b"{}"
            return FakeResponse()

    class EmptyQQClient:
        music_clients = {"QQMusicClient": FakeSource()}

        def search(self, keyword: str):
            return {"QQMusicClient": []}

    adapter = MusicDlAdapter("qq", work_dir=tmp_path, client_factory=lambda **_: EmptyQQClient())
    response = adapter.search(SearchRequest(platform="qq", query="测试歌曲"))
    assert response.status == "OK"
    assert response.candidates[0]["platform_id"] == "qq-mid"
    assert response.candidates[0]["release_date"] == "2020-01-02"


def test_qq_official_search_retries_transient_code_2001(tmp_path: Path, monkeypatch) -> None:
    class FakeResponse:
        def __init__(self, code: int):
            self.code = code

        def raise_for_status(self):
            return None

        def json(self):
            item_song = [] if self.code else [{
                "mid": "0016LEhu3KaZ8H",
                "title": "我们一起灿烂过的那些年",
                "singer": [{"name": "七哼Qhyung"}],
                "album": {"title": "同名专辑"},
            }]
            return {
                "music.search.SearchCgiService.DoSearchForQQMusicMobile": {
                    "code": self.code,
                    "data": {"body": {"item_song": item_song}},
                }
            }

    class FakeSource:
        use_encrypted_endpoint = False
        calls = 0

        def _constructsearchurls(self, keyword: str):
            return [{"url": "https://u.y.qq.com/search", "page_no": 1, "data": b"{}"}]

        def post(self, url: str, **kwargs):
            self.calls += 1
            return FakeResponse(2001 if self.calls == 1 else 0)

    source = FakeSource()

    class FakeClient:
        music_clients = {"QQMusicClient": source}

    monkeypatch.setattr(musicdl_adapter_module.time, "sleep", lambda _seconds: None)
    adapter = MusicDlAdapter("qq", work_dir=tmp_path, client_factory=lambda **_: FakeClient())
    response = adapter.search(SearchRequest(platform="qq", query="测试歌曲"))

    assert response.status == "OK"
    assert source.calls == 2
    assert response.candidates[0]["platform_id"] == "0016LEhu3KaZ8H"


def test_qq_adapter_resolves_exact_id_without_keyword_or_audio(tmp_path: Path) -> None:
    class FakeSource:
        def _getsongmetainfo(self, identifier: str):
            assert identifier == "qq-mid"
            return {
                "mid": identifier,
                "title": "平台官方名称",
                "singer": [{"mid": "artist-mid", "name": "歌手"}],
                "album": {"mid": "album-mid", "title": "专辑"},
                "interval": 200,
                "time_public": "2022-03-04",
            }

    class FakeQQClient:
        music_clients = {"QQMusicClient": FakeSource()}

        def search(self, keyword: str):
            raise AssertionError("exact ID must not run keyword search")

    adapter = MusicDlAdapter("qq", work_dir=tmp_path, client_factory=lambda **_: FakeQQClient())
    response = adapter.resolve_platform_id("qq-mid")
    assert response.status == "OK"
    assert response.candidates[0]["title_raw"] == "平台官方名称"
    assert response.candidates[0]["release_date"] == "2022-03-04"


def test_detail_candidate_converts_three_native_platform_shapes() -> None:
    netease = _detail_metadata_candidate(
        {
            "id": 347230,
            "name": "海阔天空",
            "ar": [{"name": "Beyond"}],
            "al": {"id": 12345, "name": "海阔天空"},
            "dt": 326000,
            "publishTime": 747504000000,
        },
        "netease",
        "347230",
    )
    assert netease["platform_id"] == "347230"
    assert netease["album_id"] == "12345"
    assert netease["release_date"] == "1993-09-09"
    assert netease["duration_s"] == 326

    kugou = _detail_metadata_candidate(
        {
            "songname": "海阔天空",
            "singername": "BEYOND",
            "album_name": "乐与怒",
            "album_id": "973001",
            "duration": 324.8,
            "song_detail": {
                "hash": "ABC123",
                "authors": [{"avatar": "http://img.test/{size}/artist.jpg"}],
            },
            "album_info": {"publishtime": "1993-05-14 00:00:00"},
        },
        "kugou",
        "ABC123",
    )
    assert kugou["release_date"] == "1993-05-14"
    assert kugou["album_id"] == "973001"
    assert kugou["artist_avatar_url"] == "http://img.test/400/artist.jpg"

    kuwo = _detail_metadata_candidate(
        {"id": "228908", "songName": "晴天", "artist": "周杰伦", "album": "叶惠美", "albumId": "123", "duration": 269},
        "kuwo",
        "228908",
    )
    assert kuwo["artists"] == ["周杰伦"]
    assert kuwo["album_id"] == "123"
    assert kuwo["metadata_only"] is True


def test_kugou_signed_album_metadata_extracts_publish_company(monkeypatch) -> None:
    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "status": 1,
                "data": [{
                    "album_id": "973001",
                    "publish_date": "1993-05-14",
                    "publish_company": "滚石唱片",
                }],
            }

    def fake_post(url, **kwargs):
        assert url == "http://kmr.service.kugou.com/v1/album"
        assert len(kwargs["params"]["signature"]) == 32
        body = json.loads(kwargs["content"].decode("utf-8"))
        assert body["data"][0]["album_id"] == "973001"
        assert "publish_company" in body["fields"]
        return FakeResponse()

    monkeypatch.setattr(musicdl_adapter_module.httpx, "post", fake_post)
    result = MusicDlAdapter._fetch_kugou_album_metadata("973001")

    assert result["release_date"] == "1993-05-14"
    assert result["release_company_raw"] == "滚石唱片"
    assert result["company_source"] == "kugou.kmr_album.publish_company"


def test_kugou_snapshot_contains_final_kmr_fields(tmp_path: Path, monkeypatch) -> None:
    helper = tmp_path / "helper.exe"
    helper.write_bytes(b"stub")
    monkeypatch.setattr(go_music_dl_adapter_module, "DEFAULT_SODA_HELPER", helper)
    helper_result = {
        "status": "OK",
        "album_metadata": {
            "platform": "kugou",
            "album_id": "973001",
            "release_date": "1993-05-01",
            "date_source": "kugou.album_detail.publish_time",
            "description_raw": "酷狗专辑简介原文",
        },
    }
    monkeypatch.setattr(
        musicdl_adapter_module.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            stdout=json.dumps(helper_result).encode("utf-8"), stderr=b"", returncode=0
        ),
    )
    monkeypatch.setattr(
        MusicDlAdapter,
        "_fetch_kugou_album_metadata",
        staticmethod(
            lambda album_id: {
                "release_date": "1993-05-14",
                "release_company_raw": "滚石唱片",
                "release_company_kind": "platform_publish_company",
                "date_source": "kugou.kmr_album.publish_date",
                "company_source": "kugou.kmr_album.publish_company",
            }
        ),
    )

    enriched = MusicDlAdapter("kugou", work_dir=tmp_path).enrich_candidate(
        {"album_id": "973001"}
    )
    snapshot = json.loads(next(tmp_path.glob("album-detail-*.json")).read_text("utf-8"))

    assert enriched["release_date"] == "1993-05-14"
    assert enriched["album_description_raw"] == "酷狗专辑简介原文"
    assert snapshot["album_metadata"]["release_company_raw"] == "滚石唱片"
    assert snapshot["album_metadata"]["company_source"] == "kugou.kmr_album.publish_company"


def test_musicdl_empty_result_is_not_exhaustive(tmp_path: Path) -> None:
    class EmptyClient:
        def search(self, keyword: str):
            return {"SodaMusicClient": []}

    adapter = MusicDlAdapter("soda", work_dir=tmp_path, client_factory=lambda **_: EmptyClient())
    response = adapter.search(SearchRequest(platform="soda", query="不存在"))
    assert response.status == "OK"
    assert response.candidates == []
    assert response.exhaustive is False


def test_musicdl_captures_swallowed_backend_error(tmp_path: Path) -> None:
    class FakeLogger:
        def error(self, message, *args, **kwargs):
            return None

    class BrokenClient:
        def __init__(self):
            self.logger_handle = FakeLogger()

        def search(self, keyword: str):
            self.logger_handle.error(
                "SodaMusicClient._search (Error: 'result_groups'; token=secret)"
            )
            return {"SodaMusicClient": []}

    adapter = MusicDlAdapter("soda", work_dir=tmp_path, client_factory=lambda **_: BrokenClient())
    response = adapter.search(SearchRequest(platform="soda", query="测试"))
    assert response.status == "SEARCH_PARTIAL"
    assert response.candidates == []
    assert "result_groups" in (response.error or "")
    assert "secret" not in (response.error or "")
    assert "[REDACTED]" in (response.error or "")


def test_qq_resolve_platform_id_supports_numeric_song_id(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        MusicDlAdapter,
        "_fetch_qq_song_by_numeric_id",
        staticmethod(
            lambda song_id: {
                "id": 443857713,
                "mid": "0003DWmI0RsxtB",
                "name": "为你拨云放晴",
                "title": "为你拨云放晴",
                "interval": 160,
                "time_public": "2023-10-17",
                "album": {
                    "id": 42883193,
                    "mid": "003b8jaB3v2BEO",
                    "name": "为你拨云放晴",
                    "time_public": "2023-10-17",
                },
                "singer": [
                    {
                        "id": 14018829,
                        "mid": "002nVzOI0O0LFq",
                        "name": "DJ喜仔",
                    }
                ],
            }
        ),
    )

    response = MusicDlAdapter("qq", work_dir=tmp_path).resolve_platform_id("443857713")

    assert response.status == "OK"
    assert len(response.candidates) == 1
    candidate = response.candidates[0]
    assert candidate["platform_id"] == "0003DWmI0RsxtB"
    assert candidate["native_song_ids"] == {"mid": "0003DWmI0RsxtB", "id": "443857713"}
    assert candidate["album_raw"] == "为你拨云放晴"
    assert candidate["album_id"] == "003b8jaB3v2BEO"
