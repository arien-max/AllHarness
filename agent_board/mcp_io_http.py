"""High-speed native binary HTTP streaming endpoints for AllHarness Gateway MCP.

Endpoints:
- GET /_board/mcp/io/read?project=...&path=...(&taskId=...)
  Supports HTTP Range (206 Partial Content), ETag / If-None-Match (304),
  64 KiB chunked streaming, and fast gzip for non-range text payloads.
- PUT /_board/mcp/io/write?project=...&path=...(&taskId=...)
  Supports single-shot atomic CAS writes (with optional Content-Encoding: gzip
  and X-Content-Sha256) and resumable chunked uploads via X-Upload-Id / X-Upload-Offset / X-Upload-Final.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import mimetypes
import os
from pathlib import Path
import tempfile
from typing import Any

from . import http_fast, mcp_fs, mcp_fs_cache, mcp_fs_io

STREAM_CHUNK_BYTES = 65536


def _parse_range(range_hdr: str, total_size: int) -> tuple[int, int] | None:
    raw = str(range_hdr or "").strip()
    if not raw.lower().startswith("bytes=") or total_size <= 0:
        return None
    spec = raw[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    try:
        if not start_s:
            suffix = int(end_s)
            if suffix <= 0:
                return None
            start = max(0, total_size - suffix)
            end = total_size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else total_size - 1
    except ValueError:
        return None
    if start < 0 or start >= total_size or end < start:
        return None
    return start, min(end, total_size - 1)


def _build_ctx(auth, headers, *, task_id: int = 0):
    from . import mcp_http
    return mcp_http.ExecContext(
        board=None,
        queue=None,
        deploy_dispatch=None,
        internal_headers=auth.internal_headers,
        is_local=auth.is_local,
        role=auth.role,
        agent=mcp_http._derive_agent(headers, "http-io"),
        client_name="http-io",
        version=mcp_http.DEFAULT_STATELESS_PROTOCOL,
        toolsets=set(),
        readonly=(auth.role != "operator"),
        session=None,
        project=auth.project,
        token_meta=dict(auth.token_meta or {}),
        client_ip=auth.client_ip,
        client_origin=auth.client_origin,
        client_host=auth.client_host,
        task_id=task_id,
        parent_agent=mcp_http._header(headers, "X-Parent-Agent").strip(),
        subagent_id=mcp_http._header(headers, "X-Subagent-Id").strip(),
    )


def handle_route(
    handler,
    *,
    method: str,
    route: str,
    query: dict[str, list[str]],
    body: bytes,
    is_local: bool,
    board,
    cors_headers: dict[str, str],
    peer_ip: str = "",
) -> bool:
    """Handle `/_board/mcp/io/read` and `/_board/mcp/io/write`. Returns True if handled."""
    if route.startswith("/_board/mcp/io/t/"):
        from . import mcp_transfer
        if mcp_transfer.handle_transfer_ticket_route(
            handler, method=method, route=route, body=body, board=board, cors_headers=cors_headers
        ):
            return True

    if route not in ("/_board/mcp/io/read", "/_board/mcp/io/write"):
        return False

    from . import mcp_http

    settings = mcp_http._load_settings(board)
    origin_ok, _ = mcp_http._origin_allowed(handler.headers, settings)
    if not settings.get("enabled", True):
        st, hdrs, pl = mcp_http._json_response(503, {"ok": False, "error": "MCP server is disabled"}, extra_headers=cors_headers)
        mcp_http._send_tuple(handler, st, hdrs, pl)
        return True
    if not origin_ok:
        st, hdrs, pl = mcp_http._json_response(403, {"ok": False, "error": "Forbidden Origin"}, extra_headers=cors_headers)
        mcp_http._send_tuple(handler, st, hdrs, pl)
        return True

    auth, auth_status, auth_msg = mcp_http.resolve_auth(handler.headers, is_local, board, query=query, peer_ip=peer_ip)
    if auth is None:
        st, hdrs, pl = mcp_http._json_response(auth_status, {"ok": False, "error": auth_msg}, extra_headers=cors_headers)
        mcp_http._send_tuple(handler, st, hdrs, pl)
        return True

    raw_tid = (query.get("taskId") or [mcp_http._header(handler.headers, "X-Task-Id") or "0"])[0]
    try:
        task_id = max(0, int(raw_tid or 0))
    except ValueError:
        task_id = 0

    ctx = _build_ctx(auth, handler.headers, task_id=task_id)
    ctx.board = board

    project_arg = (query.get("project") or [""])[0].strip()
    rel_arg = (query.get("path") or [""])[0].strip()

    if route == "/_board/mcp/io/read":
        if method not in ("GET", "HEAD"):
            st, hdrs, pl = mcp_http._json_response(405, {"ok": False, "error": "Method not allowed"}, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True
        proj, err = mcp_fs._resolve_project(ctx, project_arg, write=False, tool="io_read", rel_path=rel_arg, task_id=task_id)
        if err or proj is None:
            st, hdrs, pl = mcp_http._json_response(403, {"ok": False, "error": err}, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True
        target, rel_posix, path_err = mcp_fs._resolve_safe_path(proj["root"], rel_arg, allow_root=False)
        if path_err or target is None:
            st, hdrs, pl = mcp_http._json_response(400, {"ok": False, "error": path_err}, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True
        if not target.exists() or not target.is_file():
            st, hdrs, pl = mcp_http._json_response(404, {"ok": False, "error": f"文件不存在: {rel_posix}"}, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True

        st_stat = target.stat()
        total_size = st_stat.st_size
        if total_size > mcp_fs_io.MAX_STREAM_BYTES:
            st, hdrs, pl = mcp_http._json_response(413, {"ok": False, "error": "文件超过 256 MiB 上限"}, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True

        range_hdr = mcp_http._header(handler.headers, "Range")
        if total_size <= mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES:
            file_sha = mcp_fs_cache.FILE_CACHE.get_or_load(target).sha256
            etag = f'"{file_sha}"'
        elif range_hdr:
            file_sha = ""
            etag = f'W/"{total_size}-{st_stat.st_mtime_ns}"'
        else:
            file_sha = mcp_fs_io._sha256_file(target)
            etag = f'"{file_sha}"'
        inm = mcp_http._header(handler.headers, "If-None-Match")
        if http_fast.etag_matches(inm, etag):
            hdrs_304 = {
                **cors_headers,
                "ETag": etag,
                **({"X-File-Sha256": file_sha} if file_sha else {}),
                "X-File-Size": str(total_size),
                "Content-Length": "0",
            }
            mcp_http._send_tuple(handler, 304, hdrs_304, b"", head_only=True)
            return True

        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        byte_range = _parse_range(range_hdr, total_size) if range_hdr else None
        if range_hdr and byte_range is None:
            hdrs_416 = {**cors_headers, "Content-Range": f"bytes */{total_size}", "Content-Length": "0"}
            mcp_http._send_tuple(handler, 416, hdrs_416, b"")
            return True

        if byte_range is not None:
            start, end = byte_range
            length = end - start + 1
            handler.send_response(206)
            for k, v in cors_headers.items():
                handler.send_header(k, v)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
            handler.send_header("Content-Length", str(length))
            handler.send_header("ETag", etag)
            handler.send_header("X-File-Sha256", file_sha)
            handler.send_header("X-File-Size", str(total_size))
            handler.end_headers()
            if method != "HEAD":
                with target.open("rb") as fh:
                    fh.seek(start)
                    rem = length
                    while rem > 0:
                        blk = fh.read(min(STREAM_CHUNK_BYTES, rem))
                        if not blk:
                            break
                        handler.wfile.write(blk)
                        rem -= len(blk)
                handler.wfile.flush()
            return True

        # Full response (streamed in 64 KiB chunks, or fast-zstd/gzipped if small text)
        accept_enc = mcp_http._header(handler.headers, "Accept-Encoding")
        if (
            method != "HEAD"
            and 1024 < total_size <= 2 * 1024 * 1024
            and ("zstd" in accept_enc.lower() or "gzip" in accept_enc.lower())
            and (ctype.startswith("text/") or ctype in ("application/json", "application/javascript", "application/xml"))
        ):
            raw_bytes = target.read_bytes()
            comp_bytes, comp_enc = http_fast.compress_body_negotiated(raw_bytes, accept_enc, min_bytes=1024)
            if comp_enc:
                hdrs_200 = {
                    **cors_headers,
                    "Content-Type": ctype,
                    "Content-Encoding": comp_enc,
                    "Vary": "Accept-Encoding",
                    "Accept-Ranges": "bytes",
                    "ETag": etag,
                    **({"X-File-Sha256": file_sha} if file_sha else {}),
                    "X-File-Size": str(total_size),
                    "Content-Length": str(len(comp_bytes)),
                }
                mcp_http._send_tuple(handler, 200, hdrs_200, comp_bytes)
                return True

        handler.send_response(200)
        for k, v in cors_headers.items():
            handler.send_header(k, v)
        handler.send_header("Content-Type", ctype)
        handler.send_header("Accept-Ranges", "bytes")
        handler.send_header("Content-Length", str(total_size))
        handler.send_header("ETag", etag)
        handler.send_header("X-File-Sha256", file_sha)
        handler.send_header("X-File-Size", str(total_size))
        handler.end_headers()
        if method != "HEAD":
            with target.open("rb") as fh:
                while True:
                    blk = fh.read(STREAM_CHUNK_BYTES)
                    if not blk:
                        break
                    handler.wfile.write(blk)
            handler.wfile.flush()
        return True

    # PUT /_board/mcp/io/write
    if method != "PUT":
        st, hdrs, pl = mcp_http._json_response(405, {"ok": False, "error": "Method not allowed"}, extra_headers=cors_headers)
        mcp_http._send_tuple(handler, st, hdrs, pl)
        return True

    payload = body
    in_enc = mcp_http._header(handler.headers, "Content-Encoding").strip().lower()
    if in_enc and in_enc != "identity" and payload:
        payload, dec_err = http_fast.decompress_body_bounded(payload, in_enc, mcp_fs_io.MAX_STREAM_BYTES)
        if dec_err:
            st, hdrs, pl = mcp_http._json_response(413 if "LARGE" in dec_err else 400, {"ok": False, "error": f"解压失败: {dec_err}"}, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True

    exp_chunk_sha = mcp_http._header(handler.headers, "X-Content-Sha256").strip().lower()
    if exp_chunk_sha:
        actual_sha = hashlib.sha256(payload).hexdigest()
        if actual_sha != exp_chunk_sha:
            st, hdrs, pl = mcp_http._json_response(400, {"ok": False, "error": f"X-Content-Sha256 不匹配: 期望 {exp_chunk_sha}, 实际 {actual_sha}"}, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True

    upload_id = mcp_http._header(handler.headers, "X-Upload-Id").strip()
    if upload_id:
        offset_raw = mcp_http._header(handler.headers, "X-Upload-Offset").strip() or "0"
        try:
            offset = max(0, int(offset_raw))
        except ValueError:
            st, hdrs, pl = mcp_http._json_response(400, {"ok": False, "error": "Invalid X-Upload-Offset"}, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True
        if payload:
            res_c = mcp_fs_io.exec_fs_stream_write({
                "action": "chunk",
                "uploadId": upload_id,
                "offset": offset,
                "encoding": "base64",
                "data": base64.b64encode(payload).decode("ascii"),
                "taskId": task_id,
            }, ctx)
            if not res_c.get("ok"):
                st, hdrs, pl = mcp_http._json_response(400, res_c, extra_headers=cors_headers)
                mcp_http._send_tuple(handler, st, hdrs, pl)
                return True
        else:
            res_c = {"ok": True, "uploadId": upload_id}

        is_final = mcp_http._header(handler.headers, "X-Upload-Final").strip().lower() in ("1", "true", "yes")
        if not is_final:
            st, hdrs, pl = mcp_http._json_response(200, res_c, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True

        res_commit = mcp_fs_io.exec_fs_stream_write({
            "action": "commit",
            "uploadId": upload_id,
            "expectedSha256": mcp_http._header(handler.headers, "X-Expected-Sha256").strip().lower(),
            "expectedFinalSha256": mcp_http._header(handler.headers, "X-Expected-Final-Sha256").strip().lower(),
            "taskId": task_id,
        }, ctx)
        code = 200 if res_commit.get("ok") else 409
        extra = dict(cors_headers)
        if res_commit.get("ok"):
            extra["X-File-Sha256"] = str(res_commit.get("sha256") or "")
            extra["X-File-Bytes"] = str(res_commit.get("bytes") or 0)
            extra["X-Isolation-Mode"] = str(res_commit.get("isolationMode") or "direct")
        st, hdrs, pl = mcp_http._json_response(code, res_commit, extra_headers=extra)
        mcp_http._send_tuple(handler, st, hdrs, pl)
        return True

    # Single-shot atomic binary/text write
    proj, err = mcp_fs._resolve_project(ctx, project_arg, write=True, tool="io_write", rel_path=rel_arg, task_id=task_id)
    if err or proj is None:
        st, hdrs, pl = mcp_http._json_response(403, {"ok": False, "error": err}, extra_headers=cors_headers)
        mcp_http._send_tuple(handler, st, hdrs, pl)
        return True
    target, rel_posix, path_err = mcp_fs._resolve_safe_path(proj["root"], rel_arg, allow_root=False)
    if path_err or target is None:
        st, hdrs, pl = mcp_http._json_response(400, {"ok": False, "error": path_err}, extra_headers=cors_headers)
        mcp_http._send_tuple(handler, st, hdrs, pl)
        return True

    exp_sha = mcp_http._header(handler.headers, "X-Expected-Sha256").strip().lower()
    with mcp_fs_cache.serialize_file_mutation(target):
        if exp_sha:
            if exp_sha == "absent" and target.exists():
                st, hdrs, pl = mcp_http._json_response(409, {"ok": False, "error": "文件已存在（期望 absent）"}, extra_headers=cors_headers)
                mcp_http._send_tuple(handler, st, hdrs, pl)
                return True
            if exp_sha != "absent":
                if not target.exists():
                    st, hdrs, pl = mcp_http._json_response(409, {"ok": False, "error": "文件不存在"}, extra_headers=cors_headers)
                    mcp_http._send_tuple(handler, st, hdrs, pl)
                    return True
                cur_sha = mcp_fs_io._sha256_file(target)
                if cur_sha != exp_sha:
                    st, hdrs, pl = mcp_http._json_response(409, {"ok": False, "error": "CAS sha256 冲突", "currentSha256": cur_sha}, extra_headers=cors_headers)
                    mcp_http._send_tuple(handler, st, hdrs, pl)
                    return True
        target.parent.mkdir(parents=True, exist_ok=True)
        mcp_fs._atomic_write_bytes(target, payload)
        mcp_fs_cache.FILE_CACHE.invalidate(target)
        new_sha = hashlib.sha256(payload).hexdigest()

    mcp_fs._audit(ctx, "io_write", proj["key"], rel_posix, "write", True, f"bytes={len(payload)}")
    extra = {
        **cors_headers,
        "X-File-Sha256": new_sha,
        "X-File-Bytes": str(len(payload)),
        "X-Isolation-Mode": str(proj.get("isolationMode") or "direct"),
    }
    st, hdrs, pl = mcp_http._json_response(200, {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix,
        "bytes": len(payload),
        "sha256": new_sha,
        "isolationMode": proj.get("isolationMode", "direct"),
    }, extra_headers=extra)
    mcp_http._send_tuple(handler, st, hdrs, pl)
    return True
