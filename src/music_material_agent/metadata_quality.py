from __future__ import annotations

import json
import re
from typing import Any


GENERIC_PLATFORM_COMPANIES = (
    "抖音音乐",
    "北京字跳网络技术有限公司",
    "深圳市腾讯计算机系统有限公司",
    "网易云音乐",
    "酷狗音乐",
    "酷我音乐",
)


def company_display(value: Any) -> str | None:
    text = re.sub(r"\\+", " / ", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip(" /\t\r\n")
    return text or None


def is_generic_platform_company(value: Any) -> bool:
    normalized = re.sub(r"\s+", "", str(value or ""))
    return any(name in normalized for name in GENERIC_PLATFORM_COMPANIES)


def annotate_release_company(data: dict[str, Any]) -> dict[str, Any]:
    company = data.get("release_company_raw")
    if company not in (None, ""):
        data["release_company_display"] = company_display(company)
        data["is_generic_platform_company"] = is_generic_platform_company(company)
    return data


def song_maker_fields(value: Any) -> dict[str, Any]:
    """Normalize song_maker_team composer/lyricist fields while keeping raw names."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return {"song_maker_team_raw": value}
    if not isinstance(value, dict):
        return {}
    result: dict[str, Any] = {"song_maker_team": value}
    for source, plural, single in (
        ("composers", "composers_raw", "composer_raw"),
        ("lyricists", "lyricists_raw", "lyricist_raw"),
    ):
        names: list[str] = []
        for item in value.get(source) or []:
            name = item.get("name") if isinstance(item, dict) else item
            name = str(name or "").strip()
            if name and name not in names:
                names.append(name)
        if names:
            result[plural] = names
            result[single] = " / ".join(names)
            result[single.replace("_raw", "_display")] = " / ".join(
                company_display(name) or name for name in names
            )
    return result
