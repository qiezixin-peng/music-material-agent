from music_material_agent.lyrics import (
    detect_lyric_language,
    is_instrumental_track,
    language_from_platform_codes,
    plain_lyric,
    refine_language_with_platform_codes,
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


def test_detect_lyric_language_does_not_fallback_on_instrumental_prompt_or_contributor() -> None:
    timed = "[00:00.87]此歌曲为没有填词的纯音乐，请欣赏\n[00:06.26]滚动歌词&翻译贡献者：权慕白"
    assert plain_lyric(timed) == ""
    assert detect_lyric_language(timed)["lyric_language"] == "und"


def test_refine_language_with_platform_codes_refines_cantonese() -> None:
    detected = detect_lyric_language("喜欢你 那双眼动人")
    refined = refine_language_with_platform_codes(detected, ["YUE"])
    assert refined["lyric_language"] == "yue"
    assert refined["lyric_language_method"] == "unicode_script_plus_platform_code"


def test_is_instrumental_track_matches_variants_without_word_substring_false_positive() -> None:
    assert is_instrumental_track(title="某歌（原版伴奏）") is True
    assert is_instrumental_track(title="Instrumentalists Guild") is False
