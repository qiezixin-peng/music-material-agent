from __future__ import annotations

from pathlib import Path
import json
import sqlite3
import subprocess

import httpx

from music_material_agent.adapters.base import SearchRequest
from music_material_agent.adapters import go_music_dl_adapter
from music_material_agent.adapters.go_music_dl_adapter import GoMusicDlAdapter, read_soda_client_cookie


def test_go_music_dl_parses_soda_platform_fields(tmp_path: Path, monkeypatch) -> None:
    body = '''<article class="song-card" data-id="s1" data-source="soda"
      data-name="汽水原始名" data-artist="歌手甲 / 歌手乙" data-album="专辑"
      data-duration="181" data-cover="https://img.example/c.jpg" data-extra="{&quot;x&quot;:1}"></article>'''
    monkeypatch.setattr(httpx, "get", lambda *args, **kwargs: httpx.Response(200, text=body, request=httpx.Request("GET", "http://local/music/search")))
    adapter = GoMusicDlAdapter(tmp_path, base_url="http://local/music/")
    response = adapter.search(SearchRequest(platform="soda", query="汽水原始名"))
    assert response.status == "OK"
    assert response.exhaustive is False
    assert response.candidates[0]["title_raw"] == "汽水原始名"
    assert response.candidates[0]["platform_id"] == "s1"
    assert Path(response.raw_trace_path).exists()


def test_reads_plaintext_soda_desktop_cookie_without_trace(tmp_path: Path, monkeypatch) -> None:
    profile = tmp_path / "SodaMusic"
    database = profile / "Network" / "Cookies"
    database.parent.mkdir(parents=True)
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, path TEXT)"
        )
        connection.executemany(
            "INSERT INTO cookies VALUES (?,?,?,?)",
            [
                (".qishui.com", "sessionid", "secret-one", "/"),
                ("api.qishui.com", "uid_tt", "secret-two", "/"),
                (".unrelated.example", "ignored", "secret-three", "/"),
                (".bytedance.com", "empty", "", "/"),
            ],
        )
    monkeypatch.setattr(go_music_dl_adapter, "SODA_PROFILE", profile)

    cookie, count = read_soda_client_cookie()

    assert count == 2
    assert cookie == "sessionid=secret-one; uid_tt=secret-two"
    assert [path for path in tmp_path.rglob("*") if path.is_file()] == [database]


def test_soda_helper_search_maps_candidates_without_cookie_trace(tmp_path: Path, monkeypatch) -> None:
    helper = tmp_path / "soda-agent-helper.exe"
    helper.write_bytes(b"test")
    monkeypatch.setattr(go_music_dl_adapter, "DEFAULT_SODA_HELPER", helper)
    monkeypatch.setattr(
        go_music_dl_adapter, "read_soda_client_cookie", lambda: ("sessionid=secret", 1)
    )
    payload = {
        "status": "OK",
        "candidates": [
            {
                "id": "soda-1",
                "name": "平台原名",
                "artist": "歌手甲 / 歌手乙",
                "album": "平台专辑",
                "duration": 180,
                "release_date": 1763308800,
                "release_company_raw": "深圳市丁香文化传媒有限公司",
                "release_company_kind": "copyright_notice",
                "extra": {
                    "track_id": "soda-1",
                    "unsafe_url": "https://temporary.invalid/from-extra",
                },
                "link": "https://temporary.invalid/audio",
            }
        ],
    }

    def fake_run(*args, **kwargs):
        assert b"sessionid=secret" in kwargs["input"]
        return subprocess.CompletedProcess(args[0], 0, json.dumps(payload, ensure_ascii=False).encode(), b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    adapter = GoMusicDlAdapter(tmp_path / "trace")
    response = adapter.search(SearchRequest(platform="soda", query="平台原名"))

    assert response.status == "OK"
    assert response.backend == "soda-agent-helper"
    assert response.candidates[0]["platform_id"] == "soda-1"
    trace = Path(response.raw_trace_path).read_text(encoding="utf-8")
    assert "sessionid" not in trace
    assert "secret" not in trace
    assert "temporary.invalid" not in trace
    assert response.candidates[0]["backend_ref"]["extra"] == {"track_id": "soda-1"}
    assert response.candidates[0]["release_date"] == "2025-11-17"
    assert response.candidates[0]["release_company_raw"] == "深圳市丁香文化传媒有限公司"
    assert response.candidates[0]["release_company_kind"] == "copyright_notice"
    assert response.candidates[0]["metadata_evidence"] == [
        {"field": "release_date", "source": "soda.album_detail.release_date"},
        {
            "field": "release_company_raw",
            "source": "soda.album_detail.copyright_or_company",
        },
    ]


def test_soda_helper_resolves_platform_id_through_official_metadata(tmp_path: Path, monkeypatch) -> None:
    helper = tmp_path / "soda-agent-helper.exe"
    helper.write_bytes(b"test")
    monkeypatch.setattr(go_music_dl_adapter, "DEFAULT_SODA_HELPER", helper)
    monkeypatch.setattr(
        go_music_dl_adapter, "read_soda_client_cookie", lambda: ("sessionid=secret", 1)
    )
    payload = {
        "status": "OK",
        "candidates": [
            {
                "id": "6705003948140398594",
                "name": "海阔天空",
                "artist": "Beyond",
                "release_date": "1993-05-14",
                "release_company_raw": "华纳唱片",
                "release_company_kind": "platform_company",
                "album_description_raw": "测试专辑简介文案",
            }
        ],
    }

    def fake_run(*args, **kwargs):
        request = json.loads(kwargs["input"].decode("utf-8"))
        assert request["operation"] == "resolve"
        assert request["song"]["id"] == "6705003948140398594"
        return subprocess.CompletedProcess(args[0], 0, json.dumps(payload, ensure_ascii=False).encode(), b"")

    monkeypatch.setattr(subprocess, "run", fake_run)
    response = GoMusicDlAdapter(tmp_path / "trace").resolve_platform_id(
        "6705003948140398594"
    )

    assert response.status == "OK"
    assert response.candidates[0]["title_raw"] == "海阔天空"
    assert response.candidates[0]["artists_raw"] == "Beyond"
    assert response.candidates[0]["release_date"] == "1993-05-14"
    assert response.candidates[0]["release_company_raw"] == "华纳唱片"
    assert response.candidates[0]["album_description_raw"] == "测试专辑简介文案"


def test_soda_helper_native_fields_preserve_zero_and_language_codes() -> None:
    candidate = GoMusicDlAdapter._candidate_from_helper(
        {
            "id": "1",
            "name": "示例",
            "artist": "歌手",
            "extra": {
                "collect_count": "0",
                "comment_count": "0",
                "share_count": "2",
                "vocal": "0",
                "lang_codes": '["YUE"]',
            },
        }
    )
    assert candidate["collect_count"] == 0
    assert candidate["comment_count"] == 0
    assert candidate["share_count"] == 2
    assert candidate["vocal"] == 0
    assert candidate["lang_codes"] == ["YUE"]


def test_soda_helper_download_uses_authorized_staging_contract(monkeypatch, tmp_path: Path) -> None:
    adapter = GoMusicDlAdapter(tmp_path / "state")
    captured = {}
    def run(request, timeout):
        captured.update(request)
        target = Path(request["staging_root"]) / request["output_path"]
        target.write_bytes(b"audio")
        return {"status": "DOWNLOADED", "path": str(target), "bytes": 5}
    monkeypatch.setattr(adapter, "_run_soda_helper", run)
    monkeypatch.setattr("music_material_agent.adapters.go_music_dl_adapter.inspect_media_file", lambda path, expected_duration_s=None: {"valid": True, "signature": "mpeg_or_aac"})
    result = adapter._download_soda_with_helper(
        {"platform_id": "1", "title_raw": "title", "artists_raw": "artist", "backend_ref": {"source": "soda", "id": "1", "extra": {}}},
        tmp_path / "stage",
        tmp_path / "output",
    )
    assert result["status"] == "DOWNLOADED_VERIFIED"
    assert captured["staging_root"] == str((tmp_path / "stage").resolve())
    assert not Path(captured["output_path"]).is_absolute()
    assert ".." not in Path(captured["output_path"]).parts


def test_soda_helper_download_exception_has_safe_code_and_no_exception_details(
    monkeypatch, tmp_path: Path
) -> None:
    adapter = GoMusicDlAdapter(tmp_path / "state")
    secret = "credential-that-must-not-escape"
    monkeypatch.setattr(
        adapter,
        "_run_soda_helper",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError(
                f"Authorization: Bearer {secret} Cookie: sid={secret} "
                f"https://example.invalid/media?token={secret} {tmp_path}"
            )
        ),
    )

    result = adapter._download_soda_with_helper(
        {
            "platform_id": "1",
            "title_raw": "title",
            "artists_raw": "artist",
            "backend_ref": {"source": "soda", "id": "1", "extra": {}},
        },
        tmp_path / "stage",
        tmp_path / "output",
    )

    assert result["status"] == "DOWNLOAD_FAILED"
    assert result["error_code"] == "SODA_HELPER_EXECUTION_FAILED"
    serialized = json.dumps(result)
    assert secret not in serialized
    assert str(tmp_path) not in serialized
    assert "example.invalid" not in serialized


def test_download_media_validation_exception_is_bounded(monkeypatch, tmp_path: Path) -> None:
    adapter = GoMusicDlAdapter(tmp_path / "state")
    monkeypatch.setattr(
        adapter,
        "_download_soda_with_helper",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError(f"Cookie: hidden {tmp_path}")
        ),
    )

    result = adapter.download(
        {"platform_id": "1", "backend_ref": {"source": "soda", "id": "1"}},
        tmp_path / "stage",
        tmp_path / "output",
    )

    assert result["status"] == "DOWNLOAD_FAILED"
    assert result["error_code"] == "SODA_DOWNLOAD_BOUNDARY_FAILED"
    assert result["error"].endswith("download operation failed safely")
    assert str(tmp_path) not in json.dumps(result)


def test_instrumental_keeps_lyric_content_source_separate_from_language_source(
    tmp_path: Path, monkeypatch
) -> None:
    adapter = GoMusicDlAdapter(tmp_path / "trace")
    monkeypatch.setattr(
        adapter,
        "_run_soda_helper",
        lambda *args, **kwargs: {"status": "OK", "lyric": "[00:01.00]原曲歌词"},
    )

    result = adapter.enrich_candidate(
        {
            "platform_id": "1",
            "title_raw": "示例（伴奏）",
            "vocal": 0,
            "artist_ids": [],
            "_officially_resolved": True,
        },
        include_share_links=False,
        include_artist_detail=False,
    )

    assert result["lyric_content_source"] == "soda.seo_track.lyric.content"
    assert result["lyric_language_source"] == "soda.track_info.vocal_or_title"
    assert result["lyric_source"] == "soda.seo_track.lyric.content"
    assert result["lyric_language_method"] == "platform_vocal_or_version"
    assert result["lyric_language"] == "zxx"
    assert result["instrumental_has_attached_lyric"] is True


def test_helper_search_errors_and_trace_are_credential_safe(tmp_path: Path, monkeypatch) -> None:
    adapter = GoMusicDlAdapter(tmp_path / "trace")
    secret = "not-for-output"
    monkeypatch.setattr(
        adapter,
        "_run_soda_helper",
        lambda *args, **kwargs: {
            "status": "SEARCH_UNAVAILABLE",
            "error": f"Authorization: Bearer {secret} Cookie: sid={secret}",
            "Authorization": f"Bearer {secret}",
            "Cookie": f"sid={secret}",
        },
    )
    response = adapter.search(SearchRequest(platform="soda", query="query"))
    assert secret not in (response.error or "")
    assert secret not in Path(response.raw_trace_path).read_text("utf-8")


def test_helper_exception_is_credential_safe(tmp_path: Path, monkeypatch) -> None:
    adapter = GoMusicDlAdapter(tmp_path / "trace")
    secret = "not-for-output"
    monkeypatch.setattr(
        adapter,
        "_run_soda_helper",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError(f"Cookie: sid={secret} Authorization: Bearer {secret}")
        ),
    )
    response = adapter.resolve_platform_id("opaque")
    assert secret not in (response.error or "")


def test_soda_helper_candidate_expands_song_maker_team_fields() -> None:
    candidate = GoMusicDlAdapter._candidate_from_helper(
        {
            "id": "1",
            "name": "示例",
            "artist": "歌手",
            "extra": {
                "song_maker_team": '{"composers":[{"name":"丁登音乐\\\\LvJam橙"}],"lyricists":[{"name":"词作者"}]}',
            },
        }
    )
    assert candidate["composer_raw"] == "丁登音乐\\LvJam橙"
    assert candidate["composer_display"] == "丁登音乐 / LvJam橙"
    assert candidate["lyricist_raw"] == "词作者"


def test_enrich_candidate_ignores_instrumental_prompt_and_refines_cantonese(
    tmp_path: Path, monkeypatch
) -> None:
    adapter = GoMusicDlAdapter(tmp_path / "trace")
    monkeypatch.setattr(
        adapter,
        "_run_soda_helper",
        lambda *args, **kwargs: {
            "status": "OK",
            "lyric": "[00:00.87]此歌曲为没有填词的纯音乐，请欣赏",
        },
    )
    prompt_res = adapter.enrich_candidate(
        {"platform_id": "1", "title_raw": "占有欲（Speed Up）", "vocal": 2, "artist_ids": [], "_officially_resolved": True},
        include_share_links=False,
        include_artist_detail=False,
    )
    assert prompt_res.get("lyric_language") is None

    monkeypatch.setattr(
        adapter,
        "_run_soda_helper",
        lambda *args, **kwargs: {
            "status": "OK",
            "lyric": "[00:01.00]喜欢你 那双眼动人",
        },
    )
    yue_res = adapter.enrich_candidate(
        {
            "platform_id": "2",
            "title_raw": "喜欢你",
            "vocal": 1,
            "lang_codes": ["YUE"],
            "artist_ids": [],
            "_officially_resolved": True,
        },
        include_share_links=False,
        include_artist_detail=False,
    )
    assert yue_res["lyric_language"] == "yue"
    assert yue_res["lyric_language_method"] == "unicode_script_plus_platform_code"
    assert yue_res["lyric_language_source"] == "soda.seo_track.lyric_and_lang_codes"
