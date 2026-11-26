from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import music_material_agent.adapters.scrapling_evidence as scrapling_module

from music_material_agent.adapters.scrapling_evidence import ScraplingEvidenceCollector, TransientPageEvidenceError, UnsafePageURL

PUBLIC_RESOLVER = lambda host, port: ["93.184.216.34"]


@pytest.fixture(autouse=True)
def _isolated_data_root(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MUSIC_MATERIAL_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.delenv("MUSIC_MATERIAL_ALLOW_FAKE_IP", raising=False)


def test_scrapling_collects_raw_and_structured_evidence(tmp_path: Path) -> None:
    html = '''<html><head>
      <title>fallback title</title>
      <meta property="og:title" content="平台原始歌名">
      <meta property="og:image" content="https://img.example/cover.jpg">
      <script type="application/ld+json">{"@type":"MusicRecording","name":"平台原始歌名","byArtist":{"@type":"MusicGroup","name":"歌手","image":"https://img.example/avatar.jpg"}}</script>
    </head></html>'''.encode("utf-8")

    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=html, request=request))

    def factory(**kwargs):
        return httpx.Client(transport=transport, **kwargs)

    result = ScraplingEvidenceCollector(tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER).inspect(
        "https://music.example/song/1?token=secret"
    )
    assert result["role"] == "page_evidence_fallback"
    assert result["exhaustive"] is False
    assert result["metadata"]["title_raw"] == "平台原始歌名"
    assert result["metadata"]["json_ld"][0]["@type"] == "MusicRecording"
    assert result["metadata"]["artist_avatar_urls"] == ["https://img.example/avatar.jpg"]
    assert "secret" not in result["requested_url"]
    assert Path(result["snapshot_path"]).read_bytes() == html


def test_scrapling_rejects_credential_urls(tmp_path: Path) -> None:
    collector = ScraplingEvidenceCollector(tmp_path)
    try:
        collector.inspect("https://user:password@example.com/song")
    except ValueError as error:
        assert "Credentials" in str(error)
    else:  # pragma: no cover
        raise AssertionError("credential URL should be rejected")


def test_scrapling_extracts_soda_song_maker_team(tmp_path: Path) -> None:
    html = b'''<html><body><script>window.__DATA__={"songMakerTeamSentences":["Composer: Composer A"],"lyrics":{"sentences":[{"text":"Composer: Composer A"},{"text":"hello from the other side"},{"text":"we sing another line"}]},"song_maker_team":{"composers":[{"name":"Composer A"}],"lyricists":[{"name":"Writer A"},{"name":"Writer B"}]},"media_type":"track"}</script></body></html>'''
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=html, request=request))

    def factory(**kwargs):
        return httpx.Client(transport=transport, **kwargs)

    result = ScraplingEvidenceCollector(tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER).inspect(
        "https://m.douyin.com/qishui/song/1"
    )
    assert result["metadata"]["composer_raw"] == "Composer A"
    assert result["metadata"]["composers_raw"] == ["Composer A"]
    assert result["metadata"]["lyricist_raw"] == "Writer A / Writer B"
    assert result["metadata"]["lyricists_raw"] == ["Writer A", "Writer B"]
    assert result["metadata"]["lyric_language"] == "en"
    assert result["metadata"]["lyric_source"] == "soda.song_page.lyrics.sentences"


def test_soda_empty_body_is_transient_and_not_saved(tmp_path: Path) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"", request=request))
    factory = lambda **kwargs: httpx.Client(transport=transport, **kwargs)
    with __import__("pytest").raises(TransientPageEvidenceError):
        ScraplingEvidenceCollector(tmp_path, client_factory=factory, max_attempts=1, resolver=PUBLIC_RESOLVER).inspect("https://www.qishui.com/track/1")
    assert not list(tmp_path.glob("page-*.html"))


def test_soda_missing_structure_is_transient(tmp_path: Path) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"<html>challenge</html>", request=request))
    factory = lambda **kwargs: httpx.Client(transport=transport, **kwargs)
    with __import__("pytest").raises(TransientPageEvidenceError):
        ScraplingEvidenceCollector(tmp_path, client_factory=factory, max_attempts=1, resolver=PUBLIC_RESOLVER).inspect("https://www.qishui.com/track/1")


def test_soda_transient_response_retries_successfully(tmp_path: Path) -> None:
    calls = 0
    def handler(request):
        nonlocal calls
        calls += 1
        body = b"" if calls == 1 else b'<html><script>{"media_type":"track"}</script></html>'
        return httpx.Response(200, content=body, request=request)
    factory = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler), **kwargs)
    result = ScraplingEvidenceCollector(tmp_path, client_factory=factory, sleep=lambda _: None, jitter=lambda: 0, resolver=PUBLIC_RESOLVER).inspect("https://www.qishui.com/track/1")
    assert calls == 2
    assert result["http_status"] == 200


def test_soda_instrumental_prompt_uses_platform_language_code(tmp_path: Path) -> None:
    html = b'''<html><script>window.x={"media_type":"track","lyrics":{"sentences":[{"text":"\xe6\x9a\x82\xe6\x97\xa0\xe6\xad\x8c\xe8\xaf\x8d"}]},"lang_codes":["YUE"],"vocal":1}</script></html>'''
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=html, request=request))
    factory = lambda **kwargs: httpx.Client(transport=transport, **kwargs)
    result = ScraplingEvidenceCollector(tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER).inspect("https://www.qishui.com/track/1")
    assert result["metadata"]["lyric_language"] == "yue"
    assert result["metadata"]["lyric_language_method"] == "platform_lang_codes"


def test_soda_zero_counts_are_preserved(tmp_path: Path) -> None:
    html = b'<html><script>{"media_type":"track","stats":{"count_collected":0,"count_comments":null,"count_shared":0}}</script></html>'
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=html, request=request))
    factory = lambda **kwargs: httpx.Client(transport=transport, **kwargs)
    metadata = ScraplingEvidenceCollector(tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER).inspect("https://www.qishui.com/track/1")["metadata"]
    assert metadata["collect_count"] == 0
    assert metadata["comment_count"] is None
    assert metadata["share_count"] == 0
    assert not list(tmp_path.rglob("scrapling-selectors.sqlite"))


def test_soda_dom_confirms_omitted_collect_count_is_zero(tmp_path: Path) -> None:
    html = b'<html><script>{"media_type":"track","stats":{}}</script><img alt="\xe6\x94\xb6\xe8\x97\x8f"/><span class="number">0</span></html>'
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=html, request=request))
    factory = lambda **kwargs: httpx.Client(transport=transport, **kwargs)
    metadata = ScraplingEvidenceCollector(tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER).inspect("https://www.qishui.com/track/1")["metadata"]
    assert metadata["collect_count"] == 0


def test_scrapling_rejects_private_initial_destination_without_request(tmp_path: Path) -> None:
    requests = 0
    def handler(request):
        nonlocal requests
        requests += 1
        return httpx.Response(200, request=request)
    factory = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler), **kwargs)
    with __import__("pytest").raises(UnsafePageURL):
        ScraplingEvidenceCollector(tmp_path, client_factory=factory, resolver=lambda host, port: ["127.0.0.1"]).inspect("https://example.invalid/a")
    assert requests == 0


def test_scrapling_rejects_private_redirect_and_dns_rebinding(tmp_path: Path) -> None:
    requested: list[str] = []
    def handler(request):
        requested.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://127.0.0.1/private"}, request=request)
    factory = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler), **kwargs)
    with __import__("pytest").raises(UnsafePageURL):
        ScraplingEvidenceCollector(tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER).inspect("https://example.invalid/a")
    assert len(requested) == 1

    answers = iter([["93.184.216.34"], ["10.0.0.1"]])
    with __import__("pytest").raises(UnsafePageURL):
        ScraplingEvidenceCollector(tmp_path, client_factory=factory, resolver=lambda host, port: next(answers)).inspect("https://example.invalid/a")


def test_scrapling_sanitizes_all_returned_url_surfaces(tmp_path: Path) -> None:
    html = b'''<html><head><meta property="og:image" content="https://img.example/a?X-Amz-Signature=hidden"><link rel="canonical" href="https://example.invalid/song?access_token=hidden"><script type="application/ld+json">{"@type":"MusicGroup","image":"https://img.example/avatar?sig=hidden","url":"https://example.invalid/a?api_key=hidden"}</script></head></html>'''
    factory = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, content=html, request=request)), **kwargs)
    result = ScraplingEvidenceCollector(tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER).inspect("https://example.invalid/a?X-Goog-Signature=hidden")
    serialized = __import__("json").dumps(result)
    assert "hidden" not in serialized
    assert "%5BREDACTED%5D" in serialized


def test_scrapling_binds_validated_address_to_each_connection(monkeypatch, tmp_path: Path) -> None:
    calls: list[tuple[str, tuple[str, ...]]] = []

    def pinned_get(url, addresses, **kwargs):
        calls.append((url, addresses))
        request = httpx.Request("GET", url)
        if len(calls) == 1:
            return httpx.Response(302, headers={"location": "https://redirect.example/final"}, request=request)
        return httpx.Response(200, content=b"<html><title>ok</title></html>", request=request)

    answers = {"origin.example": ["93.184.216.34"], "redirect.example": ["93.184.216.35"]}
    monkeypatch.setattr(scrapling_module, "pinned_get", pinned_get)
    result = ScraplingEvidenceCollector(tmp_path, resolver=lambda host, port: answers[host]).inspect(
        "https://origin.example/start"
    )
    assert calls == [
        ("https://origin.example/start", ("93.184.216.34",)),
        ("https://redirect.example/final", ("93.184.216.35",)),
    ]
    assert result["final_url"] == "https://redirect.example/final"


def test_scrapling_dns_rebinding_fails_before_second_connection(monkeypatch, tmp_path: Path) -> None:
    calls = 0

    def pinned_get(url, addresses, **kwargs):
        nonlocal calls
        calls += 1
        return httpx.Response(302, headers={"location": "/next"}, request=httpx.Request("GET", url))

    answers = iter([["93.184.216.34"], ["10.0.0.2"]])
    monkeypatch.setattr(scrapling_module, "pinned_get", pinned_get)
    with __import__("pytest").raises(UnsafePageURL):
        ScraplingEvidenceCollector(tmp_path, resolver=lambda host, port: next(answers)).inspect("https://origin.example/start")
    assert calls == 1


def test_scrapling_fake_ip_requires_explicit_opt_in_and_still_blocks_literals_and_private(
    monkeypatch, tmp_path: Path
) -> None:
    html = b'<html><script>{"media_type":"track"}</script></html>'
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=html, request=request))
    factory = lambda **kwargs: httpx.Client(transport=transport, **kwargs)
    url = "https://music.douyin.com/qishui/share/track?track_id=1"

    # Default off: domain resolving to 198.18.0.57 must be blocked.
    with pytest.raises(UnsafePageURL, match="MUSIC_MATERIAL_ALLOW_FAKE_IP"):
        ScraplingEvidenceCollector(
            tmp_path,
            client_factory=factory,
            resolver=lambda host, port: ["198.18.0.57"],
            sleep=lambda _: None,
            jitter=lambda: 0.0,
        ).inspect(url)

    # Explicit constructor opt-in or env opt-in permits domain Fake-IP mapping.
    ok_kwarg = ScraplingEvidenceCollector(
        tmp_path,
        client_factory=factory,
        resolver=lambda host, port: ["198.18.0.57"],
        sleep=lambda _: None,
        jitter=lambda: 0.0,
        allow_fake_ip=True,
    ).inspect(url)
    assert ok_kwarg["http_status"] == 200

    monkeypatch.setenv("MUSIC_MATERIAL_ALLOW_FAKE_IP", "1")
    ok_env = ScraplingEvidenceCollector(
        tmp_path,
        client_factory=factory,
        resolver=lambda host, port: ["198.18.0.57"],
        sleep=lambda _: None,
        jitter=lambda: 0.0,
    ).inspect(url)
    assert ok_env["http_status"] == 200

    for blocked, resolver in (
        ("https://198.18.0.57/track/1", PUBLIC_RESOLVER),
        ("https://localhost/track/1", PUBLIC_RESOLVER),
        ("https://service.local/track/1", PUBLIC_RESOLVER),
        ("https://example.invalid/a", lambda host, port: ["192.168.1.1"]),
    ):
        with pytest.raises(UnsafePageURL):
            ScraplingEvidenceCollector(tmp_path, client_factory=factory, resolver=resolver).inspect(blocked)


def test_soda_empty_router_data_is_rejected_as_transient(tmp_path: Path) -> None:
    for bad in (
        b"<html><script>window._ROUTER_DATA = {}</script></html>",
        b'<html><script>window._ROUTER_DATA = {"loaderData": {}}</script></html>',
        b'<html><script>window._ROUTER_DATA = {"loaderData": {"track_page": {}}}</script></html>',
        b"<html><script>window._ROUTER_DATA = {</script></html>",
    ):
        transport = httpx.MockTransport(lambda request, payload=bad: httpx.Response(200, content=payload, request=request))
        factory = lambda **kwargs: httpx.Client(transport=transport, **kwargs)
        with pytest.raises(TransientPageEvidenceError):
            ScraplingEvidenceCollector(
                tmp_path, client_factory=factory, max_attempts=1, resolver=PUBLIC_RESOLVER
            ).inspect("https://music.douyin.com/qishui/share/track?track_id=1")
    assert not list(tmp_path.glob("page-*.html"))

    album_ok = b'<html><script>_ROUTER_DATA = {"loaderData": {"album_page": {"albumInfo": {"id": "9", "name": "Album"}}}}</script></html>'
    factory = lambda **kwargs: httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=album_ok, request=req)),
        **kwargs,
    )
    res = ScraplingEvidenceCollector(
        tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER, sleep=lambda _: None, jitter=lambda: 0.0
    ).inspect("https://music.douyin.com/qishui/share/album?album_id=9")
    assert res["http_status"] == 200


def test_scrapling_rejects_oversized_response_without_retrying(tmp_path: Path) -> None:
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=b"x" * 2048, request=request)

    factory = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(handler), **kwargs)
    with pytest.raises(scrapling_module.ResponseTooLargeError):
        ScraplingEvidenceCollector(
            tmp_path,
            client_factory=factory,
            max_attempts=3,
            max_bytes=512,
            resolver=PUBLIC_RESOLVER,
        ).inspect("https://music.example/song/big")
    assert calls == 1


def test_soda_router_data_scopes_counts_to_target_track_not_recommendations(tmp_path: Path) -> None:
    payload = {
        "loaderData": {
            "track_page": {
                "audioWithLyricsOption": {
                    "trackInfo": {
                        "id": "7509082292974340137",
                        "name": "目标曲（纯伴奏）",
                        "vocal": 2,
                        "stats": {},
                    },
                    "relatedTracks": [
                        {
                            "id": "999",
                            "stats": {"count_collected": 46681, "count_comment": 99, "count_shared": 1315},
                            "song_maker_team": {"composers": [{"name": "Wrong Composer"}]},
                        }
                    ],
                }
            }
        }
    }
    html = (
        f'<html><script>window._ROUTER_DATA = {__import__("json").dumps(payload, ensure_ascii=False)}</script>'
        '<img alt="收藏"/><span class="number">0</span>'
        '<img alt="评论"/><span class="number">0</span>'
        '<img alt="分享"/><span class="number">0</span></html>'
    ).encode("utf-8")
    factory = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=html, request=req)), **kwargs)
    metadata = ScraplingEvidenceCollector(
        tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER, sleep=lambda _: None, jitter=lambda: 0.0
    ).inspect("https://music.douyin.com/qishui/share/track?track_id=7509082292974340137")["metadata"]
    assert metadata["collect_count"] == 0
    assert metadata["comment_count"] == 0
    assert metadata["share_count"] == 0
    assert "composer_raw" not in metadata


def test_soda_router_data_delisted_track_returns_placeholder_and_no_counts(tmp_path: Path) -> None:
    payload = {
        "loaderData": {
            "track_page": {
                "track_id": "7583164775377307686",
                "audioWithLyricsOption": {
                    "status_code": 1000091,
                    "trackName": "-",
                    "lyrics": None,
                },
            }
        }
    }
    html = (
        f'<html><head><title>《-》@汽水音乐</title></head><script>_ROUTER_DATA = {__import__("json").dumps(payload, ensure_ascii=False)}</script>'
        '<img alt="收藏"/><span class="number">0</span></html>'
    ).encode("utf-8")
    factory = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=html, request=req)), **kwargs)
    metadata = ScraplingEvidenceCollector(
        tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER, sleep=lambda _: None, jitter=lambda: 0.0
    ).inspect("https://music.douyin.com/qishui/share/track?track_id=7583164775377307686")["metadata"]
    assert metadata["soda_placeholder_title"] is True
    assert metadata["soda_track_id"] is None
    assert metadata["soda_status_code"] == 1000091
    assert metadata["collect_count"] is None


def test_soda_pure_music_prompt_and_contributor_line_do_not_yield_chinese(tmp_path: Path) -> None:
    payload = {
        "loaderData": {
            "track_page": {
                "audioWithLyricsOption": {
                    "songMakerTeamSentences": ["作曲：丁登音乐/御前带刀刺猬"],
                    "lyrics": {
                        "sentences": [
                            {"text": "作曲：丁登音乐/御前带刀刺猬"},
                            {"text": "此歌曲为没有填词的纯音乐，请欣赏"},
                            {"text": "滚动歌词&翻译贡献者：权慕白"},
                        ]
                    },
                    "trackInfo": {
                        "id": "7543803597605406737",
                        "name": "占有欲（Speed Up）",
                        "vocal": 2,
                        "lang_codes": None,
                        "stats": {"count_collected": 10},
                    },
                }
            }
        }
    }
    html = f'<html><script>_ROUTER_DATA = {__import__("json").dumps(payload, ensure_ascii=False)}</script></html>'.encode("utf-8")
    factory = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=html, request=req)), **kwargs)
    metadata = ScraplingEvidenceCollector(
        tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER, sleep=lambda _: None, jitter=lambda: 0.0
    ).inspect("https://music.douyin.com/qishui/share/track?track_id=7543803597605406737")["metadata"]
    assert metadata.get("lyric_language") is None


def test_soda_yue_lang_code_refines_chinese_lyrics_to_cantonese(tmp_path: Path) -> None:
    payload = {
        "loaderData": {
            "track_page": {
                "audioWithLyricsOption": {
                    "songMakerTeamSentences": [],
                    "lyrics": {"sentences": [{"text": "喜欢你 那双眼动人 笑声更迷人"}]},
                    "trackInfo": {
                        "id": "1001",
                        "name": "喜欢你",
                        "vocal": 1,
                        "lang_codes": ["YUE"],
                        "stats": {"count_collected": 99},
                    },
                }
            }
        }
    }
    html = f'<html><script>_ROUTER_DATA = {__import__("json").dumps(payload, ensure_ascii=False)}</script></html>'.encode("utf-8")
    factory = lambda **kwargs: httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=html, request=req)), **kwargs)
    metadata = ScraplingEvidenceCollector(
        tmp_path, client_factory=factory, resolver=PUBLIC_RESOLVER, sleep=lambda _: None, jitter=lambda: 0.0
    ).inspect("https://music.douyin.com/qishui/share/track?track_id=1001")["metadata"]
    assert metadata["lyric_language"] == "yue"
    assert metadata["lyric_language_method"] == "unicode_script_plus_platform_code"
