from music_material_agent.lyrics import (
    detect_lyric_language,
    is_instrumental_track,
    language_from_platform_codes,
    plain_lyric,
)


def test_plain_lyric_preserves_text_and_removes_lrc_metadata() -> None:
    value = "[ar:歌手]\n[00:01.20]你好 world\n[00:04.00]第二行"
    assert plain_lyric(value) == "你好 world\n第二行"


def test_language_analysis_reports_mixed_scripts() -> None:
    result = detect_lyric_language("你好世界 hello world this is music")
    assert result["lyric_language"] in {"zh-Hans", "en"}
    assert {"zh-Hans", "en"}.issubset(set(result["lyric_languages"]))


def test_instrumental_prompt_is_removed_instead_of_becoming_chinese() -> None:
    assert plain_lyric("[00:00.00]此歌曲为没有填词的纯音乐，请欣赏") == ""
    assert is_instrumental_track(title="歌曲（和声伴奏）") is True


def test_platform_yue_code_is_authoritative_fallback() -> None:
    result = language_from_platform_codes(["YUE"])
    assert result["lyric_language"] == "yue"
    assert result["lyric_language_method"] == "platform_lang_codes"
