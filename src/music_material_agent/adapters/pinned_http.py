from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
from collections.abc import Callable
from urllib.parse import quote, urlsplit

import httpx


DEFAULT_MAX_RESPONSE_BYTES = 10 * 1024 * 1024


class ResponseTooLargeError(ValueError):
    """Raised when an HTTP response exceeds the configured byte cap."""


def _read_bounded_response(
    received: http.client.HTTPResponse, *, max_bytes: int
) -> bytes:
    limit = max(1, int(max_bytes))
    content_length = received.getheader("Content-Length")
    declared: int | None = None
    if content_length is not None:
        try:
            declared = int(str(content_length).strip())
        except ValueError:
            declared = None
        if declared is not None and declared > limit:
            raise ResponseTooLargeError(
                f"HTTP response Content-Length ({declared} bytes) exceeds limit ({limit} bytes)"
            )
    chunks = bytearray()
    while True:
        remaining = limit - len(chunks)
        chunk = received.read(min(65536, remaining + 1))
        if not chunk:
            break
        chunks.extend(chunk)
        if len(chunks) > limit:
            raise ResponseTooLargeError(
                f"HTTP response body exceeds limit ({limit} bytes)"
            )
    if declared is not None and declared > 0 and len(chunks) < declared and not received.chunked:
        raise http.client.IncompleteRead(bytes(chunks), declared - len(chunks))
    return bytes(chunks)


def pinned_get(
    url: str,
    addresses: tuple[str, ...],
    *,
    timeout: float,
    headers: dict[str, str],
    dial: Callable[..., socket.socket] = socket.create_connection,
    ssl_context: ssl.SSLContext | None = None,
    max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> httpx.Response:
    """GET through an already validated IP while retaining origin Host/SNI/cert checks."""
    if "\r" in url or "\n" in url:
        raise ValueError("URL must not contain CR/LF characters")
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    port = parts.port or (443 if parts.scheme.casefold() == "https" else 80)
    try:
        ipaddress.ip_address(host)
        wire_host = host
        host_literal = f"[{host}]" if ":" in host else host
    except ValueError:
        wire_host = host.encode("idna").decode("ascii")
        host_literal = wire_host
    default_port = 443 if parts.scheme.casefold() == "https" else 80
    host_header = host_literal if port == default_port else f"{host_literal}:{port}"
    raw_path = parts.path or "/"
    raw_query = parts.query or ""
    if any("\r" in value or "\n" in value for value in (raw_path, raw_query)):
        raise ValueError("URL path/query must not contain CR/LF characters")
    target = quote(raw_path, safe="/:@!$&'()*+,;=-._~%")
    if raw_query:
        target += "?" + quote(raw_query, safe="/?:@!$&'()*+,;=-._~%")
    for name, value in headers.items():
        if any("\r" in text or "\n" in text for text in (str(name), str(value))):
            raise ValueError("Request headers must not contain CR/LF characters")
    last_error: BaseException | None = None
    for address in addresses:
        connection: socket.socket | None = None
        received: http.client.HTTPResponse | None = None
        try:
            connection = dial((address, port), timeout=timeout)
            if parts.scheme.casefold() == "https":
                context = ssl_context or ssl.create_default_context()
                connection = context.wrap_socket(connection, server_hostname=wire_host)
            request_headers = {**headers, "Host": host_header, "Connection": "close"}
            wire = [f"GET {target} HTTP/1.1\r\n"]
            wire.extend(f"{name}: {value}\r\n" for name, value in request_headers.items())
            wire.append("\r\n")
            connection.sendall("".join(wire).encode("latin-1"))
            received = http.client.HTTPResponse(connection)
            received.begin()
            body = _read_bounded_response(received, max_bytes=max_bytes)
            return httpx.Response(
                received.status,
                headers=list(received.getheaders()),
                content=body,
                request=httpx.Request("GET", url, headers=headers),
            )
        except (OSError, ssl.SSLError, http.client.HTTPException, EOFError) as error:
            last_error = error
        finally:
            if received is not None:
                received.close()
            if connection is not None:
                connection.close()
    raise httpx.ConnectError("validated destination connection failed") from last_error
