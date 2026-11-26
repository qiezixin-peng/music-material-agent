from __future__ import annotations

from collections.abc import Mapping, Sequence
import re
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_SENSITIVE_QUERY_KEYS = {"access_key", "access_token", "api_key", "apikey", "auth", "authorization", "awsaccesskeyid", "code", "cookie", "credential", "key", "password", "policy", "secret", "sig", "signature", "sign", "token", "x-amz-credential", "x-amz-security-token", "x-amz-signature", "x-goog-credential", "x-goog-signature"}


def _is_sensitive_query_key(key: str) -> bool:
    normalized = key.strip().casefold().replace("_", "-")
    sensitive = {item.replace("_", "-") for item in _SENSITIVE_QUERY_KEYS}
    return normalized in sensitive or normalized.startswith(("x-amz-", "x-goog-", "x-oss-", "x-cos-")) or normalized.endswith(("-token", "-signature", "-credential"))


def sanitize_url(value: str) -> str:
    parts = urlsplit(str(value))
    if parts.scheme.casefold() not in {"http", "https"} or not parts.hostname:
        raise ValueError("Only absolute HTTP(S) URLs are supported")
    if parts.username or parts.password:
        raise ValueError("Credentials must not be embedded in URLs")
    query = urlencode([(key, "[REDACTED]" if _is_sensitive_query_key(key) else item) for key, item in parse_qsl(parts.query, keep_blank_values=True)])
    return urlunsplit((parts.scheme.casefold(), parts.netloc, parts.path, query, ""))


def sanitize_returned_urls(value: Any, *, key: str = "") -> Any:
    if isinstance(value, Mapping):
        result: dict[Any, Any] = {}
        for item_key, item in value.items():
            normalized = str(item_key).casefold().replace("_", "-")
            if normalized in {"authorization", "proxy-authorization", "cookie", "set-cookie"}:
                result[item_key] = "[REDACTED]"
            elif "error" in normalized and isinstance(item, str):
                result[item_key] = safe_error(item)
            else:
                result[item_key] = sanitize_returned_urls(item, key=str(item_key))
        return result
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [sanitize_returned_urls(item, key=key) for item in value]
    if isinstance(value, str):
        candidate = value.strip()
        if candidate.casefold().startswith(("http://", "https://")) and ("url" in key.casefold() or "link" in key.casefold() or key.casefold() in {"image", "contenturl", "sameas"} or key == ""):
            return sanitize_url(candidate)
    return value


_URL_IN_TEXT = re.compile(r"https?://[^\s<>'\"]+", re.IGNORECASE)
_HEADER_SECRET = re.compile(
    r"(?im)\b(authorization|proxy-authorization|cookie|set-cookie)\s*:\s*[^\r\n]+"
)
_NAMED_SECRET = re.compile(
    r"(?i)\b(token|password|secret|api[_-]?key|access[_-]?key|credential|signature)"
    r"(\s*[=:]\s*)[^\s,;]+"
)


def sanitize_text_urls(value: str) -> str:
    """Redact credentials in URLs embedded in otherwise human-readable text."""
    def replace_url(match: re.Match[str]) -> str:
        try:
            return sanitize_url(match.group(0))
        except ValueError:
            return "[REDACTED URL]"

    return _URL_IN_TEXT.sub(replace_url, str(value))


def safe_error(error: BaseException | str, *, limit: int = 500) -> str:
    """Map arbitrary exceptions to a bounded, persistable, credential-safe string."""
    kind = type(error).__name__ if isinstance(error, BaseException) else "Error"
    message = str(error).strip() or "operation failed"
    message = _HEADER_SECRET.sub(lambda match: f"{match.group(1)}: [REDACTED]", message)
    message = _NAMED_SECRET.sub(r"\1\2[REDACTED]", message)
    message = sanitize_text_urls(message)
    return f"{kind}: {message}"[: max(1, int(limit))]
