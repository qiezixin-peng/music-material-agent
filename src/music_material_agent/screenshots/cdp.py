from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    import websocket


def _import_websocket() -> Any:
    """Lazily import websocket-client with an actionable installation hint."""
    try:
        import websocket
    except ImportError as error:
        raise ImportError(
            'websocket-client is required for CDP player screenshots; '
            'install with `pip install "music-material-agent[screenshots]"` '
            'or `uv sync --extra screenshots`.'
        ) from error
    return websocket


def find_browser_executable() -> Path:
    """Locate a locally installed Chromium-based browser (Chrome or Edge)."""
    configured = os.environ.get("MUSIC_MATERIAL_BROWSER_EXE", "").strip()
    if configured:
        candidate = Path(configured).expanduser().resolve()
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"Configured browser not found: {candidate}")

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if local_app_data
        else None,
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    ]
    for candidate in candidates:
        if candidate is not None and candidate.is_file():
            return candidate
    for name in ("google-chrome", "chromium", "chromium-browser", "msedge"):
        found = shutil.which(name)
        if found:
            return Path(found).resolve()
    raise FileNotFoundError(
        "No Chromium browser (Chrome or Edge) found; set MUSIC_MATERIAL_BROWSER_EXE."
    )


def _free_localhost_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class CdpBrowser:
    """Minimal headless Chromium controller over Chrome DevTools Protocol."""

    def __init__(
        self,
        browser_exe: str | Path | None = None,
        *,
        timeout_s: float = 30.0,
        user_data_dir: str | Path | None = None,
    ) -> None:
        self.browser_exe = Path(browser_exe).resolve() if browser_exe else find_browser_executable()
        self.timeout_s = float(timeout_s)
        configured_profile = (
            str(user_data_dir).strip()
            if user_data_dir is not None and str(user_data_dir).strip()
            else os.environ.get("MUSIC_MATERIAL_BROWSER_PROFILE", "").strip()
        )
        self._external_profile_dir: Path | None = (
            Path(configured_profile).expanduser().resolve() if configured_profile else None
        )
        self._owns_profile_dir = self._external_profile_dir is None
        self._port: int | None = None
        self._profile_dir: Path | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._ws: websocket.WebSocket | None = None
        self._next_id = 1
        self._has_navigated = False

    def __enter__(self) -> "CdpBrowser":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def start(self) -> None:
        if self._ws is not None:
            return
        ws_mod = _import_websocket()
        port = _free_localhost_port()
        if self._external_profile_dir is not None:
            self._external_profile_dir.mkdir(parents=True, exist_ok=True)
            profile_dir = self._external_profile_dir
            self._owns_profile_dir = False
        else:
            profile_dir = Path(tempfile.mkdtemp(prefix="music-cdp-"))
            self._owns_profile_dir = True
        self._port = port
        self._profile_dir = profile_dir
        args = [
            str(self.browser_exe),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            "--mute-audio",
            "--lang=zh-CN",
            "--hide-scrollbars",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile_dir}",
            "about:blank",
        ]
        self._process = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        ws_url = self._wait_for_page_ws(port)
        self._ws = ws_mod.create_connection(ws_url, timeout=self.timeout_s, suppress_origin=True)
        for domain in ("Page.enable", "Runtime.enable", "Network.enable"):
            self.send(domain)

    def _wait_for_page_ws(self, port: int) -> str:
        deadline = time.monotonic() + 15.0
        list_url = f"http://127.0.0.1:{port}/json/list"
        with httpx.Client(trust_env=False, timeout=2.0) as client:
            while time.monotonic() < deadline:
                if self._process and self._process.poll() is not None:
                    raise RuntimeError("Headless browser exited during startup")
                try:
                    resp = client.get(list_url)
                    if resp.status_code == 200:
                        targets = resp.json()
                        for target in targets:
                            if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                                return str(target["webSocketDebuggerUrl"])
                except httpx.HTTPError:
                    pass
                time.sleep(0.15)
        raise TimeoutError(f"Headless browser CDP endpoint on port {port} did not become ready")

    def send(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._ws is None:
            raise RuntimeError("CDP browser is not started")
        msg_id = self._next_id
        self._next_id += 1
        payload: dict[str, Any] = {"id": msg_id, "method": method}
        if params:
            payload["params"] = params
        self._ws.send(json.dumps(payload))
        deadline = time.monotonic() + self.timeout_s
        while time.monotonic() < deadline:
            raw = self._ws.recv()
            message = json.loads(raw)
            if message.get("id") != msg_id:
                continue
            if "error" in message:
                err = message["error"]
                raise RuntimeError(f"CDP error in {method}: {err}")
            return dict(message.get("result") or {})
        raise TimeoutError(f"CDP call timed out: {method}")

    def set_viewport(self, width: int, height: int, *, device_scale_factor: float = 2.0) -> None:
        self.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": int(width),
                "height": int(height),
                "deviceScaleFactor": float(device_scale_factor),
                "mobile": False,
            },
        )

    def navigate(self, url: str, *, timeout_s: float = 25.0) -> None:
        target_url = str(url or "").strip()
        if self._has_navigated and target_url != "about:blank":
            self.send("Page.navigate", {"url": "about:blank"})
            try:
                self.wait_for(
                    "window.location.href === 'about:blank'",
                    timeout_s=3.0,
                    poll_s=0.05,
                )
            except TimeoutError:
                pass
        nav = self.send("Page.navigate", {"url": target_url})
        if isinstance(nav, dict) and nav.get("errorText"):
            raise RuntimeError(f"CDP navigation failed: {nav['errorText']}")
        if target_url == "about:blank":
            self.wait_for(
                "window.location.href === 'about:blank'",
                timeout_s=timeout_s,
                poll_s=0.05,
            )
            self._has_navigated = False
            return
        self.wait_for(
            "window.location.href !== 'about:blank' && document.readyState !== 'loading'",
            timeout_s=timeout_s,
            poll_s=0.2,
        )
        self._has_navigated = True

    def evaluate(self, expression: str) -> Any:
        result = self.send(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            text = (
                (details.get("exception") or {}).get("description")
                or details.get("text")
                or "JavaScript evaluation error"
            )
            raise RuntimeError(str(text))
        return (result.get("result") or {}).get("value")

    def wait_for(
        self, predicate_js: str, *, timeout_s: float = 15.0, poll_s: float = 0.25
    ) -> Any:
        deadline = time.monotonic() + float(timeout_s)
        while time.monotonic() < deadline:
            try:
                value = self.evaluate(predicate_js)
                if value:
                    return value
            except RuntimeError:
                pass
            time.sleep(poll_s)
        raise TimeoutError(f"Timed out waiting for page condition: {predicate_js[:80]}")

    def capture_png(self, clip: dict[str, float] | None = None) -> bytes:
        params: dict[str, Any] = {"format": "png", "fromSurface": True}
        if clip is not None:
            params["clip"] = {
                "x": float(clip["x"]),
                "y": float(clip["y"]),
                "width": float(clip["width"]),
                "height": float(clip["height"]),
                "scale": float(clip.get("scale", 1)),
            }
        result = self.send("Page.captureScreenshot", params)
        encoded = result.get("data")
        if not isinstance(encoded, str) or not encoded:
            raise RuntimeError("CDP Page.captureScreenshot returned no image data")
        return base64.b64decode(encoded)

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._process is not None:
            if self._process.poll() is None:
                self._process.terminate()
                try:
                    self._process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    self._process.wait(timeout=3)
            self._process = None
        if self._profile_dir is not None and self._owns_profile_dir:
            shutil.rmtree(self._profile_dir, ignore_errors=True)
        self._profile_dir = None
        self._has_navigated = False
