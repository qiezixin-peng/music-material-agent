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
        return {item_key: sanitize_returned_urls(item, key=str(item_key)) for item_key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [sanitize_returned_urls(item, key=key) for item in value]
    if isinstance(value, str):
        candidate = value.strip()
        if candidate.casefold().startswith(("http://", "https://")) and ("url" in key.casefold() or "link" in key.casefold() or key.casefold() in {"image", "contenturl", "sameas"} or key == ""):
            return sanitize_url(candidate)
    return value


_URL_IN_TEXT = re.compile(r"https?://[^\s<>'\"]+", re.IGNORECASE)


def sanitize_text_urls(value: str) -> str:
    """Redact credentials in URLs embedded in otherwise human-readable text."""
    return _URL_IN_TEXT.sub(lambda match: sanitize_url(match.group(0)), str(value))
