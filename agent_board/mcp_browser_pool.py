"""Warm persistent Playwright Chromium pool for sub-second browser observation & capture.

Design:
- Single dedicated worker thread owns `sync_playwright()` and a warm headless Chromium
  instance (Playwright sync API has strict thread affinity).
- Bounded queue (`maxsize=4`) rejects excess load immediately with `browser_busy`
  instead of piling up unbounded queues.
- Every request creates and closes its own isolated ephemeral `BrowserContext` in `try/finally`.
- Automatically recycles browser after idle TTL (180s) or max tasks (60), and
  rebuilds worker/browser cleanly on crash or hard timeout.
"""
from __future__ import annotations

import atexit
from concurrent.futures import Future
import queue
import threading
import time
from typing import Any, Callable

_DEFAULT_IDLE_TTL_SEC = 180.0
_DEFAULT_MAX_TASKS = 60
_MAX_QUEUE_DEPTH = 4


class BrowserPoolBusyError(RuntimeError):
    """Raised when the bounded Playwright pool queue is full."""


class WarmBrowserPool:
    def __init__(self, *, idle_ttl_sec: float = _DEFAULT_IDLE_TTL_SEC, max_tasks: int = _DEFAULT_MAX_TASKS) -> None:
        self._idle_ttl = max(30.0, float(idle_ttl_sec))
        self._max_tasks = max(5, int(max_tasks))
        self._lock = threading.Lock()
        self._queue: queue.Queue[tuple[Callable[[Any], Any], dict[str, Any], Future[Any]] | None] = queue.Queue(
            maxsize=_MAX_QUEUE_DEPTH
        )
        self._thread: threading.Thread | None = None
        self._stop_evt: threading.Event | None = None
        self._closed = False
        self._tasks_served = 0
        self._restarts = 0
        self._active = 0

    def _ensure_worker_locked(self) -> None:
        if self._closed:
            raise RuntimeError("Browser pool is shut down")
        if self._thread is not None and self._thread.is_alive():
            return
        q = self._queue
        stop_evt = threading.Event()
        self._stop_evt = stop_evt
        self._thread = threading.Thread(target=self._worker_loop, args=(q, stop_evt), name="ah-playwright-pool", daemon=True)
        self._thread.start()

    def _worker_loop(self, q: queue.Queue[Any], stop_evt: threading.Event) -> None:
        from playwright.sync_api import sync_playwright

        pw_ctx = None
        browser = None
        tasks_in_proc = 0

        def _close_browser() -> None:
            nonlocal browser, pw_ctx, tasks_in_proc
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass
                browser = None
            if pw_ctx is not None:
                try:
                    pw_ctx.__exit__(None, None, None)
                except Exception:
                    pass
                pw_ctx = None
            tasks_in_proc = 0

        try:
            while not self._closed and not stop_evt.is_set():
                try:
                    item = q.get(timeout=min(15.0, self._idle_ttl))
                except queue.Empty:
                    if browser is not None:
                        _close_browser()
                    continue

                if item is None:
                    q.task_done()
                    break

                fn, ctx_kwargs, fut = item
                if fut.cancelled():
                    q.task_done()
                    continue

                with self._lock:
                    self._active += 1
                context = None
                try:
                    if browser is None or not browser.is_connected() or tasks_in_proc >= self._max_tasks:
                        _close_browser()
                        pw_ctx = sync_playwright()
                        pw = pw_ctx.__enter__()
                        browser = pw.chromium.launch(headless=True)
                        tasks_in_proc = 0
                    context = browser.new_context(**ctx_kwargs)
                    res = fn(context)
                    tasks_in_proc += 1
                    with self._lock:
                        self._tasks_served += 1
                    if not fut.done():
                        fut.set_result(res)
                except Exception as exc:
                    if browser is not None and not browser.is_connected():
                        _close_browser()
                        with self._lock:
                            self._restarts += 1
                    if not fut.done():
                        fut.set_exception(exc)
                finally:
                    if context is not None:
                        try:
                            context.close()
                        except Exception:
                            pass
                    with self._lock:
                        self._active = max(0, self._active - 1)
                    q.task_done()
        finally:
            _close_browser()

    def run(
        self,
        fn: Callable[[Any], Any],
        *,
        ctx_kwargs: dict[str, Any] | None = None,
        timeout_sec: float = 20.0,
    ) -> Any:
        fut: Future[Any] = Future()
        with self._lock:
            self._ensure_worker_locked()
            try:
                self._queue.put_nowait((fn, dict(ctx_kwargs or {}), fut))
            except queue.Full as exc:
                raise BrowserPoolBusyError("浏览器渲染队列繁忙，请稍后重试") from exc

        try:
            return fut.result(timeout=max(2.0, min(float(timeout_sec), 45.0)))
        except TimeoutError as exc:
            fut.cancel()
            old_q: queue.Queue[Any] | None = None
            with self._lock:
                self._restarts += 1
                if self._stop_evt is not None:
                    self._stop_evt.set()
                self._stop_evt = None
                self._thread = None
                old_q = self._queue
                self._queue = queue.Queue(maxsize=_MAX_QUEUE_DEPTH)
            if old_q is not None:
                while True:
                    try:
                        pending = old_q.get_nowait()
                    except queue.Empty:
                        break
                    if pending is not None:
                        _, _, p_fut = pending
                        if not p_fut.done():
                            p_fut.set_exception(BrowserPoolBusyError("浏览器渲染队列已重置，请重试"))
                    old_q.task_done()
            raise TimeoutError(f"浏览器渲染超时 (>{timeout_sec}s)") from exc

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "alive": bool(self._thread is not None and self._thread.is_alive()),
                "queueDepth": self._queue.qsize(),
                "active": self._active,
                "tasksServed": self._tasks_served,
                "restarts": self._restarts,
            }

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            if self._stop_evt is not None:
                self._stop_evt.set()
            q = self._queue
            t = self._thread
        try:
            q.put_nowait(None)
        except queue.Full:
            pass
        if t is not None and t.is_alive():
            t.join(timeout=2.0)


_POOL_LOCK = threading.Lock()
_POOL: WarmBrowserPool | None = None


def get_pool() -> WarmBrowserPool:
    global _POOL
    if _POOL is not None:
        return _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = WarmBrowserPool()
        return _POOL


def shutdown_pool() -> None:
    global _POOL
    with _POOL_LOCK:
        p = _POOL
        _POOL = None
    if p is not None:
        p.shutdown()


atexit.register(shutdown_pool)
