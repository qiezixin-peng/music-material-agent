from __future__ import annotations

import ssl

import pytest

import httpx

from music_material_agent.adapters.pinned_http import ResponseTooLargeError, pinned_get


class FakeSocket:
    def __init__(self, response: bytes = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok") -> None:
        self.response = bytearray(response)
        self.sent = b""
        self.closed = False

    def sendall(self, data: bytes) -> None: self.sent += data
    def makefile(self, mode: str, buffering: int | None = None):
        import io
        return io.BytesIO(bytes(self.response))
    def close(self) -> None: self.closed = True


class FakeTLS:
    def __init__(self) -> None: self.server_names: list[str] = []
    def wrap_socket(self, sock, *, server_hostname: str):
        self.server_names.append(server_hostname)
        return sock


@pytest.mark.parametrize(
    ("url", "address", "expected_host"),
    [
        ("http://example.test/a", "192.0.2.1", "example.test"),
        ("http://example.test:8080/a", "192.0.2.1", "example.test:8080"),
        ("http://[2001:db8::1]/a", "2001:db8::1", "[2001:db8::1]"),
        ("https://[2001:db8::1]:8443/a", "2001:db8::1", "[2001:db8::1]:8443"),
    ],
)
def test_pinned_get_formats_host_and_dials_validated_address(url, address, expected_host):
    sockets: list[FakeSocket] = []
    tls = FakeTLS()
    def dial(endpoint, *, timeout):
        assert endpoint[0] == address
        sockets.append(FakeSocket())
        return sockets[-1]
    response = pinned_get(url, (address,), timeout=2, headers={}, dial=dial, ssl_context=tls)  # type: ignore[arg-type]
    assert response.content == b"ok"
    assert f"Host: {expected_host}\r\n".encode() in sockets[0].sent
    if url.startswith("https:"):
        assert tls.server_names == [url.split("//", 1)[1].split("]", 1)[0].lstrip("[") if "[" in url else "example.test"]


def test_pinned_get_tries_each_address_without_changing_host_or_sni():
    attempts = []
    sock = FakeSocket()
    tls = FakeTLS()
    def dial(endpoint, *, timeout):
        attempts.append(endpoint)
        if len(attempts) == 1: raise OSError("offline failure")
        return sock
    response = pinned_get("https://origin.test:444/path", ("192.0.2.1", "2001:db8::2"), timeout=1, headers={}, dial=dial, ssl_context=tls)  # type: ignore[arg-type]
    assert response.status_code == 200
    assert attempts == [("192.0.2.1", 444), ("2001:db8::2", 444)]
    assert tls.server_names == ["origin.test"]
    assert b"Host: origin.test:444\r\n" in sock.sent


def test_pinned_get_masks_transport_failures():
    def dial(*args, **kwargs): raise OSError("credential=hidden")
    with pytest.raises(httpx.ConnectError, match="validated destination connection failed") as caught:
        pinned_get("http://origin.test/", ("192.0.2.1",), timeout=1, headers={}, dial=dial)
    assert "hidden" not in str(caught.value)


def test_pinned_get_encodes_unicode_path_and_query():
    sockets: list[FakeSocket] = []
    tls = FakeTLS()

    def dial(endpoint, *, timeout):
        sockets.append(FakeSocket())
        return sockets[-1]

    response = pinned_get(
        "https://example.test/歌曲/爱?q=测试&keep=%E6%AD%8C",
        ("192.0.2.1",),
        timeout=2,
        headers={"User-Agent": "Test/1.0"},
        dial=dial,
        ssl_context=tls,  # type: ignore[arg-type]
    )
    assert response.status_code == 200
    assert b"GET /%E6%AD%8C%E6%9B%B2/%E7%88%B1?q=%E6%B5%8B%E8%AF%95&keep=%E6%AD%8C HTTP/1.1\r\n" in sockets[0].sent


def test_pinned_get_rejects_oversized_content_length_and_streaming_body():
    oversized_header_sock = FakeSocket(b"HTTP/1.1 200 OK\r\nContent-Length: 2048\r\n\r\nok")
    with pytest.raises(ResponseTooLargeError, match="Content-Length"):
        pinned_get(
            "http://example.test/big",
            ("192.0.2.1",),
            timeout=2,
            headers={},
            dial=lambda *a, **k: oversized_header_sock,
            max_bytes=1024,
        )

    oversized_stream_sock = FakeSocket(b"HTTP/1.1 200 OK\r\n\r\n" + (b"x" * 2048))
    with pytest.raises(ResponseTooLargeError, match="body exceeds limit"):
        pinned_get(
            "http://example.test/stream",
            ("192.0.2.1",),
            timeout=2,
            headers={},
            dial=lambda *a, **k: oversized_stream_sock,
            max_bytes=1024,
        )


@pytest.mark.parametrize(
    "broken",
    [
        b"not-http\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\n\r\nshort",
    ],
)
def test_pinned_get_retries_after_protocol_or_truncated_response(broken):
    sockets = [FakeSocket(broken), FakeSocket()]
    attempts = []

    def dial(endpoint, *, timeout):
        attempts.append(endpoint)
        return sockets[len(attempts) - 1]

    response = pinned_get(
        "http://origin.test/media",
        ("192.0.2.1", "192.0.2.2"),
        timeout=1,
        headers={},
        dial=dial,
    )

    assert response.content == b"ok"
    assert attempts == [("192.0.2.1", 80), ("192.0.2.2", 80)]
    assert sockets[0].closed is True
    assert sockets[1].closed is True
