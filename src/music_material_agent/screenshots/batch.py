from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import time
from typing import Any, Callable

from ..url_safety import safe_error
from .validator import (
    DEFAULT_SQUARE_SIZE,
    MAX_SCREENSHOT_BYTES,
    normalize_output_format,
    safe_song_stem,
    validate_existing_screenshot,
)


def _open_browser(factory: Callable[[], Any]) -> Any:
    browser = factory()
    enter = getattr(browser, "__enter__", None)
    try:
        if callable(enter):
            entered = enter()
            return browser if entered is None else entered
        start = getattr(browser, "start", None)
        if callable(start):
            start()
        return browser
    except Exception:
        _close_browser(browser)
        raise


def _close_browser(browser: Any) -> None:
    if browser is None:
        return
    exit_fn = getattr(browser, "__exit__", None)
    if callable(exit_fn):
        try:
            exit_fn(None, None, None)
            return
        except Exception:
            return
    close_fn = getattr(browser, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _platform_key(value: Any) -> str:
    return str(value or "").strip().casefold() or "_default"


def _should_retry(
    result: dict[str, Any],
    *,
    attempt: int,
    max_retries: int,
    recheck_partial: bool,
) -> bool:
    if result.get("retryable") is False:
        return False
    status = str(result.get("status") or "")
    if status in {"CAPTCHA_OR_LOGIN_REQUIRED", "OK", "UNSUPPORTED_PLATFORM", "SKIPPED_EXISTING", "NOT_AVAILABLE"}:
        return False
    if attempt >= max_retries:
        return False
    if status == "SCREENSHOT_PARTIAL":
        if not recheck_partial or attempt >= 1:
            return False
        return bool(result.get("hydration_timed_out") or result.get("ssr_has_credits"))
    if status == "DELISTED_OR_UNAVAILABLE":
        return attempt < 1
    return True


def run_resilient_screenshot_batch(
    tasks: list[dict[str, Any]],
    *,
    capture_fn: Callable[..., dict[str, Any]],
    browser_factory: Callable[[], Any],
    output_format: str = "png",
    square_size: int = DEFAULT_SQUARE_SIZE,
    max_size_mb: float = 10.0,
    concurrency: int = 1,
    restart_every: int = 25,
    max_retries: int = 2,
    delay_s: float = 0.3,
    skip_existing: bool = False,
    recheck_partial: bool = True,
    stop_on_captcha: bool = True,
    initial_reserved_by_dir: dict[Path, set[Path]] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Execute player screenshot tasks with browser rotation, retries, resume skip and CAPTCHA guard."""
    if not tasks:
        return [], False

    fmt = normalize_output_format(output_format)
    max_bytes = max(64 * 1024, min(int(float(max_size_mb) * 1024 * 1024), MAX_SCREENSHOT_BYTES))
    workers = max(1, min(int(concurrency), 4))
    rotate_limit = max(1, int(restart_every))
    retries = max(0, int(max_retries))
    throttle_s = max(0.0, float(delay_s))

    reserved_lock = threading.Lock()
    reserved_by_dir: dict[Path, set[Path]] = {}
    if initial_reserved_by_dir:
        for dir_path, paths in initial_reserved_by_dir.items():
            reserved_by_dir[Path(dir_path).resolve()] = {Path(p).resolve() for p in paths}

    results: list[dict[str, Any] | None] = [None] * len(tasks)
    pending: deque[tuple[int, dict[str, Any]]] = deque()
    skipped_paths: set[Path] = set()

    for idx, task in enumerate(tasks):
        out_dir = Path(task["output_dir"]).resolve()
        reserved_set = reserved_by_dir.setdefault(out_dir, set())
        if skip_existing:
            stem_hint = task.get("filename_stem") or task.get("title_hint")
            if stem_hint is not None and str(stem_hint).strip():
                fallback_id = str(task.get("platform_id") or task.get("url_or_id") or "track")
                stem = safe_song_stem(str(stem_hint), fallback_id)
                candidate = (out_dir / f"{stem}.{fmt}").resolve()
                if candidate not in skipped_paths:
                    existing_meta = validate_existing_screenshot(
                        candidate,
                        output_format=fmt,
                        square_size=square_size,
                        max_size_bytes=max_bytes,
                    )
                    if existing_meta is not None:
                        skipped_paths.add(candidate)
                        reserved_set.add(candidate)
                        results[idx] = {
                            "status": "SKIPPED_EXISTING",
                            "skipped": True,
                            "platform": task.get("platform"),
                            "platform_id": task.get("platform_id"),
                            "title_raw": task.get("title_hint"),
                            "artists_raw": task.get("artist_hint"),
                            **existing_meta,
                        }
                        continue
        pending.append((idx, task))

    if not pending:
        return [item for item in results if item is not None], False

    queue_lock = threading.Lock()
    captcha_lock = threading.Lock()
    captcha_platforms: set[str] = set()

    def _is_captcha_blocked(platform_key: str) -> bool:
        if not stop_on_captcha:
            return False
        with captcha_lock:
            return platform_key in captcha_platforms

    def _mark_captcha(task_key: str, result_platform: Any) -> None:
        res_key = _platform_key(result_platform)
        with captcha_lock:
            if res_key != "_default":
                captcha_platforms.add(res_key)
            if task_key != "_default":
                captcha_platforms.add(task_key)
            if res_key == "_default" and task_key == "_default":
                captcha_platforms.add("_default")

    def _run_worker() -> None:
        browser: Any = None
        captures_in_browser = 0
        try:
            while True:
                with queue_lock:
                    if not pending:
                        return
                    idx, task = pending.popleft()

                task_platform = _platform_key(task.get("platform"))
                if _is_captcha_blocked(task_platform):
                    results[idx] = {
                        "status": "CAPTCHA_ABORTED",
                        "platform": task.get("platform"),
                        "platform_id": task.get("platform_id"),
                        "error": f"Batch stopped after verification challenge on {task.get('platform') or 'earlier item'}",
                    }
                    continue

                out_dir = Path(task["output_dir"]).resolve()
                with reserved_lock:
                    reserved_set = reserved_by_dir.setdefault(out_dir, set())

                last_res: dict[str, Any] = {
                    "status": "SCREENSHOT_FAILED",
                    "platform": task.get("platform"),
                    "platform_id": task.get("platform_id"),
                    "error": "No capture attempt executed",
                }
                for attempt in range(retries + 1):
                    if _is_captcha_blocked(task_platform):
                        last_res = {
                            "status": "CAPTCHA_ABORTED",
                            "platform": task.get("platform"),
                            "platform_id": task.get("platform_id"),
                            "error": f"Batch stopped after verification challenge on {task.get('platform') or 'earlier item'}",
                        }
                        break

                    if browser is None:
                        try:
                            browser = _open_browser(browser_factory)
                            captures_in_browser = 0
                        except ImportError as exc:
                            last_res = {
                                "status": "SCREENSHOT_FAILED",
                                "platform": task.get("platform"),
                                "platform_id": task.get("platform_id"),
                                "error": safe_error(exc),
                                "retryable": False,
                            }
                            break
                        except Exception as exc:
                            last_res = {
                                "status": "SCREENSHOT_FAILED",
                                "platform": task.get("platform"),
                                "platform_id": task.get("platform_id"),
                                "error": safe_error(exc),
                            }
                            if attempt < retries:
                                if throttle_s > 0:
                                    time.sleep(min(1.5 * (attempt + 1), 3.0))
                                continue
                            break

                    deterministic_error = False
                    try:
                        res = capture_fn(
                            task["url_or_id"],
                            out_dir,
                            platform=task.get("platform"),
                            output_format=fmt,
                            square_size=square_size,
                            max_size_mb=max_size_mb,
                            title_hint=task.get("title_hint"),
                            artist_hint=task.get("artist_hint"),
                            filename_stem=task.get("filename_stem"),
                            skip_existing=False,
                            browser=browser,
                            reserved_paths=reserved_set,
                            reserved_lock=reserved_lock,
                        )
                    except (ValueError, ImportError) as exc:
                        deterministic_error = True
                        res = {
                            "status": "SCREENSHOT_FAILED",
                            "platform": task.get("platform"),
                            "platform_id": task.get("platform_id"),
                            "error": safe_error(exc),
                            "retryable": False,
                        }
                    except Exception as exc:
                        res = {
                            "status": "SCREENSHOT_FAILED",
                            "platform": task.get("platform"),
                            "platform_id": task.get("platform_id"),
                            "error": safe_error(exc),
                        }

                    if not deterministic_error:
                        captures_in_browser += 1
                    last_res = res

                    if str(res.get("status") or "") == "CAPTCHA_OR_LOGIN_REQUIRED" and stop_on_captcha:
                        _mark_captcha(task_platform, res.get("platform"))
                        break

                    if not _should_retry(
                        res,
                        attempt=attempt,
                        max_retries=retries,
                        recheck_partial=recheck_partial,
                    ):
                        break

                    _close_browser(browser)
                    browser = None
                    captures_in_browser = 0
                    if throttle_s > 0:
                        time.sleep(min(1.5 * (attempt + 1), 3.0))

                results[idx] = last_res

                if browser is not None and captures_in_browser >= rotate_limit:
                    _close_browser(browser)
                    browser = None
                    captures_in_browser = 0

                with queue_lock:
                    with captcha_lock:
                        has_more = any(
                            not (stop_on_captcha and _platform_key(t.get("platform")) in captcha_platforms)
                            for _, t in pending
                        )
                if throttle_s > 0 and has_more:
                    time.sleep(throttle_s)
        finally:
            _close_browser(browser)

    if workers == 1 or len(pending) <= 1:
        _run_worker()
    else:
        worker_count = min(workers, len(pending))
        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            futures = [pool.submit(_run_worker) for _ in range(worker_count)]
            for future in futures:
                future.result()

    with captcha_lock:
        triggered = bool(captcha_platforms)
    return [item for item in results if item is not None], triggered
