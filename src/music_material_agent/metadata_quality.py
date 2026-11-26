from __future__ import annotations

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
