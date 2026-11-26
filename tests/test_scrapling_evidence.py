from __future__ import annotations

from pathlib import Path

import httpx

from music_material_agent.adapters.scrapling_evidence import ScraplingEvidenceCollector, TransientPageEvidenceError, UnsafePageURL

PUBLIC_RESOLVER = lambda host, port: ["93.184.216.34"]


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
