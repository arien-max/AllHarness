"""High-speed HTTP/1.1 transport helpers for AllHarness Gateway (stdlib only).

Provides:
- TCP_NODELAY socket setup (eliminates 40-200ms Nagle + Delayed-ACK stalls)
- Fast gzip level-1 compression (>1024B) with double-compression guard
- Weak ETag generation & If-None-Match 304 Not Modified short-circuit
- Thread-safe LRU pre-compressed HTML/asset cache
"""
from __future__ import annotations

from collections import OrderedDict
import gzip
import hashlib
import queue
import socket
import threading
from typing import Any
import zlib

try:
    import zstandard as _zstd  # type: ignore
except Exception:
    _zstd = None

from . import env_compat


def enable_tcp_nodelay(conn: Any) -> None:
    """Disable Nagle's algorithm on a socket without raising."""
    if conn is None:
        return
    try:
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except (OSError, AttributeError):
        pass


def fast_gzip(
    payload: bytes,
    headers: dict[str, str],
    accept_encoding: str = "",
    *,
    min_bytes: int = 1024,
    level: int = 1,
) -> tuple[bytes, dict[str, str]]:
    """Compress eligible text/JSON payloads with fast gzip (level 1 by default)."""
    if not payload or len(payload) <= min_bytes:
        return payload, headers
    if "gzip" not in (accept_encoding or "").lower():
        return payload, headers
    if any(k.lower() == "content-encoding" for k in headers):
        return payload, headers
    ctype = ""
    for k, v in headers.items():
        if k.lower() == "content-type":
            ctype = str(v or "").lower()
            break
    if not (
        ctype.startswith("application/json")
        or ctype.startswith("text/")
        or ctype.startswith("image/svg+xml")
    ):
        return payload, headers

    body = gzip.compress(payload, compresslevel=max(1, min(9, int(level))))
    out = dict(headers)
    out["Content-Encoding"] = "gzip"
    out["Content-Length"] = str(len(body))
    out.setdefault("Vary", "Accept-Encoding")
    return body, out


def has_zstd() -> bool:
    return _zstd is not None


def decompress_body_bounded(
    raw: bytes,
    content_encoding: str,
    max_inflated_bytes: int,
) -> tuple[bytes, str]:
    """Stream-decompress gzip/zstd payloads with strict inflated-byte zip-bomb protection."""
    enc = str(content_encoding or "").strip().lower()
    if not enc or enc == "identity":
        if len(raw) > max_inflated_bytes:
            return b"", "PAYLOAD_TOO_LARGE"
        return raw, ""
    if enc not in ("gzip", "x-gzip", "zstd"):
        return b"", f"UNSUPPORTED_ENCODING:{enc}"

    cap = max(1024, int(max_inflated_bytes))
    chunk_sz = 65536
    total_out = 0
    chunks: list[bytes] = []

    if enc in ("gzip", "x-gzip"):
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            mv = memoryview(raw)
            for off in range(0, len(mv), chunk_sz):
                part = decomp.decompress(mv[off : off + chunk_sz], max(1, cap - total_out + 1))
                total_out += len(part)
                if total_out > cap or decomp.unconsumed_tail:
                    return b"", "PAYLOAD_TOO_LARGE"
                if part:
                    chunks.append(part)
            tail = decomp.flush()
            total_out += len(tail)
            if total_out > cap:
                return b"", "PAYLOAD_TOO_LARGE"
            if tail:
                chunks.append(tail)
            return b"".join(chunks), ""
        except zlib.error as exc:
            return b"", f"DECOMPRESS_ERROR:{exc}"

    # enc == "zstd"
    if _zstd is None:
        return b"", "UNSUPPORTED_ENCODING:zstd"
    try:
        dctx = _zstd.ZstdDecompressor()
        with dctx.stream_reader(memoryview(raw)) as reader:
            while True:
                blk = reader.read(chunk_sz)
                if not blk:
                    break
                total_out += len(blk)
                if total_out > cap:
                    return b"", "PAYLOAD_TOO_LARGE"
                chunks.append(blk)
        return b"".join(chunks), ""
    except Exception as exc:
        return b"", f"DECOMPRESS_ERROR:{exc}"


def compress_body_negotiated(
    payload: bytes,
    accept_encoding: str = "",
    *,
    min_bytes: int = 1024,
) -> tuple[bytes, str]:
    """Compress payload with zstd (preferred if available) or fast gzip."""
    if not payload or len(payload) <= min_bytes:
        return payload, ""
    ae = (accept_encoding or "").lower()
    if _zstd is not None and "zstd" in ae:
        try:
            cctx = _zstd.ZstdCompressor(level=3)
            return cctx.compress(payload), "zstd"
        except Exception:
            pass
    if "gzip" in ae:
        return gzip.compress(payload, compresslevel=1), "gzip"
    return payload, ""


def make_weak_etag(payload: bytes, prefix: str = "") -> str:
    digest = hashlib.blake2b(payload, digest_size=12).hexdigest()
    return f'W/"{prefix}{digest}"' if prefix else f'W/"{digest}"'


def etag_matches(if_none_match: str, etag: str) -> bool:
    if not if_none_match or not etag:
        return False
    raw = if_none_match.strip()
    if raw == "*":
        return True
    target = etag.strip()
    target_bare = target[2:] if target.startswith("W/") else target
    for part in raw.split(","):
        cand = part.strip()
        cand_bare = cand[2:] if cand.startswith("W/") else cand
        if cand == target or cand_bare == target_bare:
            return True
    return False


def respond_with_etag(
    headers_in: Any,
    status: int,
    headers_out: dict[str, str],
    payload: bytes,
    *,
    accept_encoding: str = "",
    cache_control: str = "",
) -> tuple[int, dict[str, str], bytes]:
    """Attach ETag and short-circuit 304 Not Modified when If-None-Match matches."""
    if status != 200 or not payload:
        return status, headers_out, payload
    etag = headers_out.get("ETag") or make_weak_etag(payload)
    out_hdrs = dict(headers_out)
    out_hdrs["ETag"] = etag
    if cache_control:
        out_hdrs["Cache-Control"] = cache_control
    inm = headers_in.get("If-None-Match") if headers_in is not None else ""
    if etag_matches(str(inm or ""), etag):
        hdrs_304 = {
            k: v for k, v in out_hdrs.items()
            if k.lower() in ("etag", "cache-control", "vary", "pragma")
        }
        hdrs_304["Content-Length"] = "0"
        return 304, hdrs_304, b""
    comp_body, comp_hdrs = fast_gzip(payload, out_hdrs, accept_encoding)
    comp_hdrs.setdefault("Content-Length", str(len(comp_body)))
    return 200, comp_hdrs, comp_body


def _compressible_ctype(headers: dict[str, str]) -> bool:
    ctype = ""
    for k, v in headers.items():
        if k.lower() == "content-type":
            ctype = str(v or "").lower()
            break
    return (
        ctype.startswith("application/json")
        or ctype.startswith("text/")
        or ctype.startswith("application/javascript")
        or ctype.startswith("text/javascript")
        or ctype.startswith("image/svg+xml")
    )


def fast_compress(
    payload: bytes,
    headers: dict[str, str],
    accept_encoding: str = "",
    *,
    min_bytes: int = 512,
    zstd_level: int = 3,
    gzip_level: int = 1,
) -> tuple[bytes, dict[str, str]]:
    """Compress eligible payloads using zstd (preferred if available) or fast gzip."""
    if not payload or len(payload) <= min_bytes:
        return payload, headers
    ae = (accept_encoding or "").lower()
    if "zstd" not in ae and "gzip" not in ae:
        return payload, headers
    if any(k.lower() == "content-encoding" for k in headers):
        return payload, headers
    if not _compressible_ctype(headers):
        return payload, headers

    if _zstd is not None and "zstd" in ae:
        try:
            body = _zstd.ZstdCompressor(level=max(1, min(9, int(zstd_level)))).compress(payload)
            out = dict(headers)
            out["Content-Encoding"] = "zstd"
            out["Content-Length"] = str(len(body))
            out.setdefault("Vary", "Accept-Encoding")
            return body, out
        except Exception:
            pass

    if "gzip" in ae:
        body = gzip.compress(payload, compresslevel=max(1, min(9, int(gzip_level))))
        out = dict(headers)
        out["Content-Encoding"] = "gzip"
        out["Content-Length"] = str(len(body))
        out.setdefault("Vary", "Accept-Encoding")
        return body, out
    return payload, headers


def finalize_http_response(
    method: str,
    status: int,
    headers: dict[str, str],
    payload: bytes,
    req_headers: Any = None,
    *,
    auto_etag: bool = True,
    min_etag_bytes: int = 512,
) -> tuple[int, dict[str, str], bytes]:
    """Ensure Content-Length, ETag/304 Not Modified, and zstd/gzip compression on HTTP/1.1."""
    out_hdrs = dict(headers or {})
    body = payload if isinstance(payload, (bytes, bytearray)) else bytes(payload or b"")
    cmd = str(method or "GET").upper()
    accept_enc = str((req_headers.get("Accept-Encoding") if req_headers is not None else "") or "")
    inm = str((req_headers.get("If-None-Match") if req_headers is not None else "") or "")

    has_ce = any(k.lower() == "content-encoding" for k in out_hdrs)
    if (
        auto_etag
        and status == 200
        and cmd in ("GET", "HEAD")
        and len(body) >= min_etag_bytes
        and not has_ce
        and _compressible_ctype(out_hdrs)
    ):
        etag = ""
        for k, v in out_hdrs.items():
            if k.lower() == "etag":
                etag = str(v or "")
                break
        if not etag:
            etag = make_weak_etag(body)
            out_hdrs["ETag"] = etag
        if etag_matches(inm, etag):
            hdrs_304 = {
                k: v for k, v in out_hdrs.items()
                if k.lower() in ("etag", "cache-control", "vary", "pragma")
            }
            hdrs_304["Content-Length"] = "0"
            return 304, hdrs_304, b""

    if cmd != "HEAD" and body and not has_ce:
        body, out_hdrs = fast_compress(body, out_hdrs, accept_enc)

    if not any(k.lower() == "content-length" for k in out_hdrs):
        out_hdrs["Content-Length"] = str(len(body))
    return status, out_hdrs, body


class PrecompressedAssetStore:
    """Thread-safe LRU store for immutable hashed CSS/JS assets (raw + gzip + zstd)."""

    def __init__(self, maxsize: int = 64) -> None:
        self._maxsize = max(4, int(maxsize))
        self._lock = threading.Lock()
        self._items: OrderedDict[str, tuple[str, str, bytes, bytes, bytes]] = OrderedDict()

    def put(self, route: str, content_type: str, raw_bytes: bytes) -> str:
        etag = make_weak_etag(raw_bytes)
        gz_bytes = gzip.compress(raw_bytes, compresslevel=1)
        zstd_bytes = b""
        if _zstd is not None:
            try:
                zstd_bytes = _zstd.ZstdCompressor(level=3).compress(raw_bytes)
            except Exception:
                zstd_bytes = b""
        with self._lock:
            self._items[route] = (content_type, etag, raw_bytes, gz_bytes, zstd_bytes)
            self._items.move_to_end(route)
            while len(self._items) > self._maxsize:
                self._items.popitem(last=False)
        return etag

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def serve(
        self,
        route: str,
        *,
        accept_encoding: str = "",
        if_none_match: str = "",
    ) -> tuple[int, dict[str, str], bytes] | None:
        with self._lock:
            hit = self._items.get(route)
            if hit is not None:
                self._items.move_to_end(route)
        if hit is None:
            return None
        ctype, etag, raw_bytes, gz_bytes, zstd_bytes = hit
        hdrs: dict[str, str] = {
            "Content-Type": ctype,
            "Cache-Control": "public, max-age=31536000, immutable",
            "Vary": "Accept-Encoding",
            "ETag": etag,
        }
        if etag_matches(if_none_match, etag):
            hdrs_304 = {
                k: v for k, v in hdrs.items()
                if k.lower() in ("etag", "cache-control", "vary")
            }
            hdrs_304["Content-Length"] = "0"
            return 304, hdrs_304, b""
        ae = (accept_encoding or "").lower()
        if zstd_bytes and "zstd" in ae:
            hdrs["Content-Encoding"] = "zstd"
            hdrs["Content-Length"] = str(len(zstd_bytes))
            return 200, hdrs, zstd_bytes
        if "gzip" in ae:
            hdrs["Content-Encoding"] = "gzip"
            hdrs["Content-Length"] = str(len(gz_bytes))
            return 200, hdrs, gz_bytes
        hdrs["Content-Length"] = str(len(raw_bytes))
        return 200, hdrs, raw_bytes


class PrecompressedPageCache:
    """Thread-safe LRU cache holding raw + pre-compressed gzip/zstd bytes + ETag."""

    def __init__(self, maxsize: int = 32) -> None:
        self._maxsize = max(2, int(maxsize))
        self._lock = threading.Lock()
        self._items: OrderedDict[tuple[Any, ...], tuple[str, bytes, bytes, bytes]] = OrderedDict()

    def get_or_build(
        self,
        cache_key: tuple[Any, ...],
        build_fn,
        *,
        accept_encoding: str = "",
        if_none_match: str = "",
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        with self._lock:
            hit = self._items.get(cache_key)
            if hit is not None:
                self._items.move_to_end(cache_key)
        if hit is None:
            raw_bytes = build_fn()
            gz_bytes = gzip.compress(raw_bytes, compresslevel=1)
            zstd_bytes = b""
            if _zstd is not None:
                try:
                    zstd_bytes = _zstd.ZstdCompressor(level=3).compress(raw_bytes)
                except Exception:
                    zstd_bytes = b""
            etag = make_weak_etag(raw_bytes)
            hit = (etag, raw_bytes, gz_bytes, zstd_bytes)
            with self._lock:
                self._items[cache_key] = hit
                self._items.move_to_end(cache_key)
                while len(self._items) > self._maxsize:
                    self._items.popitem(last=False)

        etag, raw_bytes, gz_bytes, zstd_bytes = hit
        hdrs: dict[str, str] = {
            "Content-Type": "text/html; charset=utf-8",
            "Cache-Control": "private, no-cache",
            "Vary": "Accept-Encoding",
            "ETag": etag,
        }
        if extra_headers:
            hdrs.update(extra_headers)
        if etag_matches(if_none_match, etag):
            hdrs_304 = {
                k: v for k, v in hdrs.items()
                if k.lower() in ("etag", "cache-control", "vary", "set-cookie")
            }
            hdrs_304["Content-Length"] = "0"
            return 304, hdrs_304, b""
        ae = (accept_encoding or "").lower()
        if zstd_bytes and "zstd" in ae:
            hdrs["Content-Encoding"] = "zstd"
            hdrs["Content-Length"] = str(len(zstd_bytes))
            return 200, hdrs, zstd_bytes
        if "gzip" in ae:
            hdrs["Content-Encoding"] = "gzip"
            hdrs["Content-Length"] = str(len(gz_bytes))
            return 200, hdrs, gz_bytes
        hdrs["Content-Length"] = str(len(raw_bytes))
        return 200, hdrs, raw_bytes


_OVERLOAD_BODY = b'{"ok":false,"code":"server_busy","error":"Gateway HTTP worker queue saturated; retry shortly."}'
_OVERLOAD_RESPONSE = (
    b"HTTP/1.1 503 Service Unavailable\r\n"
    b"Content-Type: application/json; charset=utf-8\r\n"
    b"Retry-After: 1\r\n"
    b"Connection: close\r\n"
    + f"Content-Length: {len(_OVERLOAD_BODY)}\r\n\r\n".encode("ascii")
    + _OVERLOAD_BODY
)


class BoundedDaemonPoolMixin:
    """Elastic warm daemon worker pool + 503 Retry-After backpressure for HTTPServer.

    Replaces ThreadingMixIn's per-request OS thread creation with reusable daemon
    workers while capping peak memory/FD consumption under burst agent storms.
    """

    daemon_threads = True
    min_pool_workers: int = 4
    max_pool_workers: int = 128
    max_pool_queue: int = 256

    def _ensure_worker_pool(self) -> None:
        if getattr(self, "_pool_ready", False):
            return
        lock = getattr(self, "_pool_init_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._pool_init_lock = lock
        with lock:
            if getattr(self, "_pool_ready", False):
                return
            self._pool_max_workers = env_compat.env_int(
                "ALLHARNESS_HTTP_WORKERS",
                "FLOWOPS_HTTP_WORKERS",
                default=int(getattr(self, "max_pool_workers", 128)),
                minimum=8,
                maximum=1024,
            )
            self._pool_max_queue = env_compat.env_int(
                "ALLHARNESS_HTTP_QUEUE",
                "FLOWOPS_HTTP_QUEUE",
                default=int(getattr(self, "max_pool_queue", 256)),
                minimum=16,
                maximum=4096,
            )
            self._pool_min_workers = min(
                self._pool_max_workers,
                max(2, int(getattr(self, "min_pool_workers", 4))),
            )
            self._pool_queue: queue.Queue[tuple[Any, Any] | None] = queue.Queue(maxsize=self._pool_max_queue)
            self._pool_lock = threading.Lock()
            self._pool_workers = 0
            self._pool_idle = 0
            self._pool_shed = 0
            self._pool_handled = 0
            self._sse_active = 0
            self._max_sse_streams = 64
            self._pool_closed = False
            for _ in range(self._pool_min_workers):
                self._spawn_pool_worker_locked()
            self._pool_ready = True

    def _spawn_pool_worker_locked(self, max_cap: int | None = None) -> None:
        cap = self._pool_max_workers if max_cap is None else int(max_cap)
        if self._pool_closed or self._pool_workers >= cap:
            return
        self._pool_workers += 1
        idx = self._pool_workers
        t = threading.Thread(
            target=self._pool_worker_loop,
            name=f"allharness-http-{idx}",
            daemon=True,
        )
        t.start()

    def _pool_worker_loop(self) -> None:
        while True:
            with self._pool_lock:
                if self._pool_closed and self._pool_queue.empty():
                    self._pool_workers = max(0, self._pool_workers - 1)
                    return
                self._pool_idle += 1
            try:
                item = self._pool_queue.get(timeout=30.0)
            except queue.Empty:
                with self._pool_lock:
                    self._pool_idle = max(0, self._pool_idle - 1)
                    if self._pool_closed or self._pool_workers > self._pool_min_workers:
                        self._pool_workers = max(0, self._pool_workers - 1)
                        return
                continue
            with self._pool_lock:
                self._pool_idle = max(0, self._pool_idle - 1)
            if item is None:
                with self._pool_lock:
                    self._pool_workers = max(0, self._pool_workers - 1)
                self._pool_queue.task_done()
                return
            request, client_address = item
            try:
                self.process_request_thread(request, client_address)  # type: ignore[attr-defined]
                with self._pool_lock:
                    self._pool_handled += 1
            except Exception:
                pass
            finally:
                self._pool_queue.task_done()

    def process_request(self, request: Any, client_address: Any) -> None:
        self._ensure_worker_pool()
        with self._pool_lock:
            if self._pool_closed:
                self.shutdown_request(request)  # type: ignore[attr-defined]
                return
            eff_cap = self._pool_max_workers + min(self._max_sse_streams, self._sse_active)
            if self._pool_idle <= 0 and self._pool_workers < eff_cap:
                self._spawn_pool_worker_locked(eff_cap)
        try:
            self._pool_queue.put_nowait((request, client_address))
        except queue.Full:
            with self._pool_lock:
                self._pool_shed += 1
            try:
                enable_tcp_nodelay(request)
                request.sendall(_OVERLOAD_RESPONSE)
            except OSError:
                pass
            self.shutdown_request(request)  # type: ignore[attr-defined]

    def acquire_sse_stream_slot(self):
        """Context manager isolating long-lived SSE streams from short HTTP worker caps."""
        from contextlib import contextmanager

        @contextmanager
        def _slot():
            entered = False
            if getattr(self, "_pool_ready", False):
                with self._pool_lock:
                    self._sse_active += 1
                    entered = True
            try:
                yield
            finally:
                if entered:
                    with self._pool_lock:
                        self._sse_active = max(0, self._sse_active - 1)

        return _slot()

    def pool_stats(self) -> dict[str, int]:
        if not getattr(self, "_pool_ready", False):
            return {"workers": 0, "idle": 0, "queued": 0, "handled": 0, "shed503": 0, "sseActive": 0}
        with self._pool_lock:
            return {
                "workers": self._pool_workers,
                "idle": self._pool_idle,
                "queued": self._pool_queue.qsize(),
                "maxWorkers": self._pool_max_workers,
                "maxQueue": self._pool_max_queue,
                "handled": self._pool_handled,
                "shed503": self._pool_shed,
                "sseActive": getattr(self, "_sse_active", 0),
            }

    def server_close(self) -> None:
        if getattr(self, "_pool_ready", False):
            with self._pool_lock:
                self._pool_closed = True
                n = self._pool_workers
            for _ in range(n):
                try:
                    self._pool_queue.put_nowait(None)
                except queue.Full:
                    break
        super().server_close()  # type: ignore[misc]
