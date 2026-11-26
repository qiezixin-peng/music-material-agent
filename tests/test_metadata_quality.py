from music_material_agent.metadata_quality import annotate_release_company


def test_company_annotation_preserves_raw_and_cleans_display() -> None:
    result = annotate_release_company({"release_company_raw": " 丁登音乐\\\\LvJam橙 "})
    assert result["release_company_raw"] == " 丁登音乐\\\\LvJam橙 "
    assert result["release_company_display"] == "丁登音乐 / LvJam橙"
    assert result["is_generic_platform_company"] is False


def test_generic_platform_company_is_flagged() -> None:
    result = annotate_release_company({"release_company_raw": "抖音音乐"})
    assert result["is_generic_platform_company"] is True
