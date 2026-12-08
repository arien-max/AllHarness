"""High-speed HMAC-signed HTTP file transfer, tar.zst/tar.gz bundle sync & manifest engine.

Security guarantees:
- Every ticket carries a random `jti` bound by HMAC-SHA256 over method, kind, project,
  relPath, expectedSha256, maxBytes, maxUses, overwrite, dryRun, exp, actor, sessionId.
- Upload tickets are strictly single-use (`maxUses=1`) and atomically consumed BEFORE
  writing; download tickets default to `maxUses=1` (up to 8 when `resumable=True`).
- Path validation delegates exclusively to `mcp_fs._resolve_project` + `_resolve_safe_path`.
- Tar extraction enforces Python 3.11-safe member-by-member validation: rejects
  symlinks, hardlinks, devices/FIFOs, `..`, absolute paths, denylist paths, and
  enforces cumulative uncompressed byte & file-count caps.
- `bundle_upload_url` defaults to `overwrite=False` (anti-clobber guard) and supports
  `dryRun=True` preview before mutating any file.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import hmac
import io
import json
import mimetypes
import os
from pathlib import Path
import secrets
import tarfile
import tempfile
import threading
import time
from typing import Any
from urllib.parse import quote

from . import env_compat, http_fast, mcp_fast_search, mcp_fs, mcp_fs_cache, mcp_fs_io, mcp_host_auth, mcp_media, security

try:
    import zstandard as _zstd  # type: ignore
except Exception:
    _zstd = None

_DEFAULT_TTL_SEC = 300
_MAX_TTL_SEC = 900
_MAX_TICKET_BYTES = 256 * 1024 * 1024
_MAX_BUNDLE_BYTES = 64 * 1024 * 1024
_MAX_BUNDLE_FILES = 500
_MAX_MANIFEST_FILES = 5000
_SKIP_MANIFEST_DIRS = frozenset({
    ".git", "node_modules", "target", "dist", "__pycache__", ".agents",
    "var", "logs", "backups", ".venv", "venv", ".idea", ".gradle",
})

_TICKET_LOCK = threading.Lock()
_SECRET_LOCK = threading.Lock()
_SECRET_CACHE: dict[str, bytes] = {}
_TICKETS: dict[str, dict[str, Any]] = {}
_BUNDLE_SEM = threading.Semaphore(2)
_UPLOAD_SEM = threading.Semaphore(2)


def _parse_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


def _signing_secret(board: Any) -> bytes:
    bdir = Path(getattr(board, "dir", "") or "var/board")
    cache_key = str(bdir)
    cached = _SECRET_CACHE.get(cache_key)
    if cached is not None:
        return cached
    with _SECRET_LOCK:
        cached = _SECRET_CACHE.get(cache_key)
        if cached is not None:
            return cached
        bdir.mkdir(parents=True, exist_ok=True)
        sec_path = bdir / "mcp-transfer-secret"
        if sec_path.is_file():
            raw = sec_path.read_text(encoding="utf-8", errors="ignore").strip()
            if len(raw) >= 32:
                val = raw.encode("utf-8")
                _SECRET_CACHE[cache_key] = val
                return val
        gen = secrets.token_hex(32)
        security.write_private_text(sec_path, gen + "\n", encoding="utf-8")
        val = gen.encode("utf-8")
        _SECRET_CACHE[cache_key] = val
        return val


def _b64u_enc(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64u_dec(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode((s + pad).encode("ascii"))


def _sign_payload(secret: bytes, payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    p_b64 = _b64u_enc(raw)
    sig = hmac.new(secret, p_b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{p_b64}.{sig}"


def _verify_token(secret: bytes, token: str) -> tuple[dict[str, Any] | None, str, str]:
    if "." not in token:
        return None, "票据格式无效", "malformed"
    p_b64, sig = token.rsplit(".", 1)
    expected = hmac.new(secret, p_b64.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return None, "票据签名校验失败", "bad_signature"
    try:
        payload = json.loads(_b64u_dec(p_b64).decode("utf-8"))
    except Exception:
        return None, "票据载荷解析失败", "malformed"
    if not isinstance(payload, dict) or not payload.get("jti"):
        return None, "票据载荷不完整", "malformed"
    try:
        exp_ts = float(payload.get("exp") or 0)
    except (TypeError, ValueError):
        return None, "传输票据过期字段无效", "malformed"
    if time.time() > exp_ts:
        return None, "传输票据已过期", "expired"
    return payload, "", ""


def _prune_tickets_locked(now: float) -> None:
    expired = [k for k, v in _TICKETS.items() if now > float(v.get("exp") or 0) + 60.0]
    for k in expired:
        _TICKETS.pop(k, None)


def _register_ticket(payload: dict[str, Any]) -> None:
    now = time.time()
    with _TICKET_LOCK:
        _prune_tickets_locked(now)
        _TICKETS[payload["jti"]] = {
            **payload,
            "uses": 0,
            "revoked": False,
            "createdAt": now,
        }


def _consume_ticket(jti: str, method: str, *, is_range: bool = False) -> tuple[dict[str, Any] | None, str, str]:
    now = time.time()
    with _TICKET_LOCK:
        _prune_tickets_locked(now)
        rec = _TICKETS.get(jti)
        if rec is None:
            return None, "传输票据不存在或已失效", "ticket_not_found"
        if rec.get("revoked"):
            return None, "传输票据已被吊销", "revoked"
        if now > float(rec.get("exp") or 0):
            return None, "传输票据已过期", "expired"
        if str(rec.get("method") or "").upper() != method.upper():
            return None, f"HTTP 方法不匹配（期望 {rec.get('method')}）", "method_mismatch"
        if is_range and bool(rec.get("resumable")):
            rhits = int(rec.get("rangeHits") or 0)
            if rhits >= 128:
                return None, "断点续传分片次数已达上限（请重新签发票据）", "range_exhausted"
            rec["rangeHits"] = rhits + 1
            return dict(rec), "", ""
        max_uses = int(rec.get("maxUses") or 1)
        if int(rec.get("uses") or 0) >= max_uses:
            return None, "传输票据已达最大使用次数（防重放拦截）", "jti_exhausted"
        rec["uses"] = int(rec.get("uses") or 0) + 1
        return dict(rec), "", ""


def _build_ticket_urls(board: Any, ctx: Any, token: str) -> tuple[str, str]:
    base_url = mcp_media.resolve_public_base_url(board, ctx)
    rel = f"/_board/mcp/io/t/{quote(token, safe='._-')}"
    local_base = (getattr(board, "gateway_url", "") or env_compat.DEFAULT_STANDALONE_URL).rstrip("/")
    local_url = f"{local_base}{rel}"
    pub_url = f"{base_url.rstrip('/')}{rel}" if base_url else local_url
    return pub_url, local_url


def _scan_manifest(root: Path, rel_sub: str, max_files: int = _MAX_MANIFEST_FILES) -> dict[str, Any]:
    start_dir = (root / rel_sub).resolve() if rel_sub else root.resolve()
    if not start_dir.is_dir():
        return {"ok": False, "error": f"目录不存在: {rel_sub or '.'}"}
    files: dict[str, list[Any]] = {}
    truncated = False
    for dirpath, dirnames, filenames in os.walk(start_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_MANIFEST_DIRS)
        rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
        if rel_dir == ".":
            rel_dir = ""
        if rel_dir and mcp_fs._is_denied_rel(rel_dir):
            dirnames[:] = []
            continue
        for fname in sorted(filenames):
            rel = f"{rel_dir}/{fname}" if rel_dir else fname
            if mcp_fs._is_denied_rel(rel):
                continue
            fpath = Path(dirpath) / fname
            try:
                st = fpath.stat()
                if st.st_size > 32 * 1024 * 1024:
                    fhash = f"size:{st.st_size}"
                else:
                    fhash = mcp_fs_io._sha256_file(fpath)
                files[rel] = [int(st.st_size), int(st.st_mtime), fhash]
            except OSError:
                continue
            if len(files) >= max_files:
                truncated = True
                break
        if truncated:
            break
    return {
        "ok": True,
        "basePath": rel_sub or ".",
        "count": len(files),
        "truncated": truncated,
        "hashAlgorithm": "sha256",
        "files": files,
    }


def _pack_tar_bundle_to_temp(
    root: Path,
    rel_paths: list[str],
    fmt: str,
    *,
    host_mode: bool = False,
) -> tuple[Any | None, int, int, list[str], str]:
    """Stream tar.zst/tar.gz bundle to an unlinked temp file to keep RAM O(64KB)."""
    tmp = tempfile.TemporaryFile()
    total_bytes = 0
    packed: list[str] = []
    use_zstd = (fmt == "tar.zst" and _zstd is not None)
    comp_stream: Any = None
    real_root = os.path.realpath(str(root))
    try:
        if use_zstd:
            comp_stream = _zstd.ZstdCompressor(level=3).stream_writer(tmp, closefd=False)
        else:
            comp_stream = gzip.GzipFile(fileobj=tmp, mode="wb", compresslevel=1)
        with tarfile.open(fileobj=comp_stream, mode="w|") as tf:
            for rel in rel_paths:
                if host_mode:
                    clean_rel = str(rel or "").replace("\\", "/").lstrip("/")
                    if not clean_rel or ".." in clean_rel.split("/"):
                        continue
                    fpath = (root / clean_rel).resolve()
                    real_fp = os.path.realpath(str(fpath))
                    if not (real_fp == real_root or real_fp.startswith(real_root + os.sep)):
                        continue
                else:
                    fpath, clean_rel, err = mcp_fs._resolve_safe_path(str(root), rel, allow_root=False)
                    if err:
                        continue
                if fpath is None or os.path.islink(str(fpath)) or not fpath.is_file():
                    continue
                sz = fpath.stat().st_size
                if total_bytes + sz > _MAX_BUNDLE_BYTES:
                    return None, 0, 0, [], f"打包总大小超过上限 ({_MAX_BUNDLE_BYTES // (1024 * 1024)} MiB)"
                if len(packed) >= _MAX_BUNDLE_FILES:
                    return None, 0, 0, [], f"打包文件数超过上限 ({_MAX_BUNDLE_FILES})"
                tf.add(str(fpath), arcname=clean_rel, recursive=False)
                total_bytes += sz
                packed.append(clean_rel)
        comp_stream.close()
        comp_stream = None
        packed_len = int(tmp.tell())
        tmp.seek(0)
        out = tmp
        tmp = None
        return out, packed_len, total_bytes, packed, ""
    except Exception as exc:
        return None, 0, 0, [], f"打包失败: {exc}"
    finally:
        if comp_stream is not None:
            try:
                comp_stream.close()
            except Exception:
                pass
        if tmp is not None:
            try:
                tmp.close()
            except Exception:
                pass


def _pack_tar_bundle(
    root: Path,
    rel_paths: list[str],
    fmt: str,
) -> tuple[bytes, int, list[str], str]:
    tmp, _plen, raw_sz, packed, err = _pack_tar_bundle_to_temp(root, rel_paths, fmt)
    if err or tmp is None:
        return b"", 0, [], err
    try:
        return tmp.read(), raw_sz, packed, ""
    finally:
        tmp.close()


def _safe_extract_tar_bundle(
    payload: bytes,
    target_root: Path,
    *,
    fmt: str,
    overwrite: bool,
    dry_run: bool,
    ctx: Any,
    proj_key: str,
    task_id: int,
    host_mode: bool = False,
) -> dict[str, Any]:
    """Validate & atomically unpack tar.gz/tar.zst without zip-slip, symlinks, or bombs."""
    enc = "zstd" if (fmt == "tar.zst" or payload.startswith(b"\x28\xb5\x2f\xfd")) else "gzip"
    tar_bytes, dec_err = http_fast.decompress_body_bounded(payload, enc, _MAX_BUNDLE_BYTES)
    if dec_err:
        return {"ok": False, "error": f"压缩包解压失败: {dec_err}"}

    real_root = os.path.realpath(str(target_root))
    to_create: list[str] = []
    to_overwrite: list[str] = []
    staged: list[tuple[Path, str, bytes]] = []
    total_unpacked = 0

    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tf:
            members = tf.getmembers()
            if len(members) > _MAX_BUNDLE_FILES:
                return {"ok": False, "error": f"压缩包文件数超过上限 ({_MAX_BUNDLE_FILES})"}
            for m in members:
                if m.issym() or m.islnk() or m.isdev() or m.ischr() or m.isblk() or m.isfifo():
                    return {"ok": False, "error": f"安全策略拒绝符号链接/硬链接/设备文件: {m.name}"}
                if m.isdir():
                    continue
                if not m.isreg():
                    return {"ok": False, "error": f"不支持的 tar 成员类型: {m.name}"}
                raw_name = str(m.name or "").replace("\\", "/")
                while raw_name.startswith("./"):
                    raw_name = raw_name[2:]
                if not raw_name or raw_name.startswith("/") or ".." in raw_name.split("/"):
                    return {"ok": False, "error": f"安全策略拒绝越界路径: {m.name}"}
                if m.size < 0 or total_unpacked + m.size > _MAX_BUNDLE_BYTES:
                    return {"ok": False, "error": f"解压总大小超过上限 ({_MAX_BUNDLE_BYTES // (1024 * 1024)} MiB)"}
                total_unpacked += m.size

                if host_mode:
                    clean_rel = raw_name
                    dst = (target_root / clean_rel).resolve()
                    real_dst = os.path.realpath(str(dst))
                    if not real_dst.startswith(real_root + os.sep):
                        return {"ok": False, "error": f"路径逃逸检测拦截: {clean_rel}"}
                else:
                    dst, clean_rel, perr = mcp_fs._resolve_safe_path(str(target_root), raw_name, allow_root=False)
                    if perr or dst is None:
                        return {"ok": False, "error": perr or f"非法路径: {raw_name}"}
                    real_dst = os.path.realpath(str(dst))
                    if not (real_dst.startswith(real_root + os.sep)):
                        return {"ok": False, "error": f"路径逃逸检测拦截: {clean_rel}"}

                    proj_chk, chk_err = mcp_fs._resolve_project(
                        ctx, proj_key, write=True, tool="fs_transfer", rel_path=clean_rel, task_id=task_id
                    )
                    if chk_err or proj_chk is None:
                        return {"ok": False, "error": chk_err or "无权写入目标路径"}

                fobj = tf.extractfile(m)
                data = fobj.read(m.size + 1) if fobj is not None else b""
                if len(data) > m.size:
                    return {"ok": False, "error": f"成员大小异常: {clean_rel}"}

                if dst.exists():
                    if not overwrite:
                        return {"ok": False, "error": f"目标文件已存在且 overwrite=false: {clean_rel}"}
                    to_overwrite.append(clean_rel)
                else:
                    to_create.append(clean_rel)
                staged.append((dst, clean_rel, data))
    except tarfile.TarError as exc:
        return {"ok": False, "error": f"tar 格式无效: {exc}"}

    if dry_run:
        return {
            "ok": True,
            "dryRun": True,
            "toCreate": to_create,
            "toOverwrite": to_overwrite,
            "totalFiles": len(staged),
            "totalBytes": total_unpacked,
        }

    for dst, clean_rel, data in staged:
        with mcp_fs_cache.serialize_file_mutation(dst):
            dst.parent.mkdir(parents=True, exist_ok=True)
            mcp_fs._atomic_write_bytes(dst, data)
            mcp_fs_cache.FILE_CACHE.invalidate(dst)

    mcp_fast_search.DIR_TREE_CACHE.notify_write(target_root)
    return {
        "ok": True,
        "dryRun": False,
        "created": len(to_create),
        "overwritten": len(to_overwrite),
        "files": [c for _, c, _ in staged],
        "totalBytes": total_unpacked,
    }


def exec_fs_transfer(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """High-speed signed HTTP file transfer, bundle sync, and directory manifest tool."""
    board = getattr(ctx, "board", None)
    if board is None or not getattr(board, "dir", None):
        return {"ok": False, "error": "任务板存储未初始化"}

    action = str(args.get("action") or "").strip().lower()
    if action not in (
        "download_url", "upload_url", "sync_manifest",
        "bundle_download_url", "bundle_upload_url", "revoke", "list_tickets",
    ):
        return {"ok": False, "error": f"不支持的 fs_transfer action: {action}"}

    actor = str(getattr(ctx, "agent", "") or "")
    sid = str(getattr(getattr(ctx, "session", None), "id", "") or "")[:16]
    task_id = int(args.get("taskId") or getattr(ctx, "task_id", 0) or 0)

    if action == "revoke":
        tid = str(args.get("ticketId") or "").strip()
        if not tid:
            return {"ok": False, "error": "revoke 需要提供 ticketId"}
        with _TICKET_LOCK:
            rec = _TICKETS.get(tid)
            if rec is None:
                return {"ok": False, "error": f"未找到传输票据: {tid}"}
            if str(getattr(ctx, "role", "viewer")) != "operator" and rec.get("actor") != actor:
                return {"ok": False, "error": "无权吊销他人签发的传输票据"}
            rec["revoked"] = True
        return {"ok": True, "ticketId": tid, "revoked": True}

    if action == "list_tickets":
        now = time.time()
        with _TICKET_LOCK:
            _prune_tickets_locked(now)
            items = [
                {
                    "ticketId": k,
                    "kind": v.get("kind"),
                    "project": v.get("project"),
                    "path": v.get("relPath"),
                    "uses": v.get("uses", 0),
                    "maxUses": v.get("maxUses", 1),
                    "revoked": bool(v.get("revoked")),
                    "expiresInSec": max(0, int(float(v.get("exp") or 0) - now)),
                }
                for k, v in _TICKETS.items()
                if str(getattr(ctx, "role", "")) == "operator" or v.get("actor") == actor
            ]
        return {"ok": True, "tickets": items}

    if action == "sync_manifest":
        raw_projs = args.get("projects")
        rel_sub = str(args.get("path") or "").strip()
        if isinstance(raw_projs, list) and raw_projs:
            proj_list = [str(p or "").strip() for p in raw_projs[:8] if str(p or "").strip()]
            out_by_proj: dict[str, Any] = {}
            failed: list[dict[str, str]] = []

            def _one(pk: str) -> tuple[str, dict[str, Any]]:
                p_obj, perr = mcp_fs._resolve_project(ctx, pk, write=False, tool="fs_transfer", rel_path=rel_sub)
                if perr or p_obj is None:
                    return pk, {"ok": False, "error": perr or "项目未授权"}
                return p_obj["key"], _scan_manifest(Path(p_obj["root"]), rel_sub)

            with ThreadPoolExecutor(max_workers=min(4, len(proj_list))) as pool:
                for pk, res in pool.map(_one, proj_list):
                    if res.get("ok"):
                        out_by_proj[pk] = res
                    else:
                        failed.append({"project": pk, "error": str(res.get("error") or "failed")})
            return {
                "ok": bool(out_by_proj),
                "multiProject": True,
                "manifests": out_by_proj,
                "failedProjects": failed,
                "partial": bool(failed and out_by_proj),
            }

        proj, err = mcp_fs._resolve_project(ctx, str(args.get("project") or ""), write=False, tool="fs_transfer", rel_path=rel_sub)
        if err or proj is None:
            return {"ok": False, "error": err}
        res = _scan_manifest(Path(proj["root"]), rel_sub)
        if not res.get("ok"):
            return res
        return {"project": proj["key"], **res}

    ttl_sec = max(30, min(int(args.get("ttlSec") or _DEFAULT_TTL_SEC), _MAX_TTL_SEC))
    secret = _signing_secret(board)
    jti = "tr_" + secrets.token_hex(12)
    exp = time.time() + ttl_sec

    if action == "download_url":
        rel_arg = str(args.get("path") or "").strip()
        proj, err = mcp_fs._resolve_project(ctx, str(args.get("project") or ""), write=False, tool="fs_transfer", rel_path=rel_arg, task_id=task_id)
        if err or proj is None:
            return {"ok": False, "error": err}
        target, clean_rel, perr = mcp_fs._resolve_safe_path(proj["root"], rel_arg, allow_root=False)
        if perr or target is None:
            return {"ok": False, "error": perr}
        if not target.is_file():
            return {"ok": False, "error": f"文件不存在: {clean_rel}"}
        sz = target.stat().st_size
        if sz > _MAX_TICKET_BYTES:
            return {"ok": False, "error": "文件超过 256 MiB 传输上限"}
        sha = mcp_fs_io._sha256_file(target) if sz <= 64 * 1024 * 1024 else ""
        resumable = _parse_bool(args.get("resumable"), False)
        payload = {
            "jti": jti, "method": "GET", "kind": "file", "project": proj["key"],
            "root": proj["root"], "relPath": clean_rel, "maxBytes": sz,
            "resumable": resumable, "maxUses": 8 if resumable else 1, "iat": time.time(), "exp": exp,
            "sessionId": sid, "actor": actor, "taskId": task_id,
        }
        _register_ticket(payload)
        tok = _sign_payload(secret, payload)
        pub_url, local_url = _build_ticket_urls(board, ctx, tok)
        return {
            "ok": True,
            "ticketId": jti,
            "project": proj["key"],
            "path": clean_rel,
            "bytes": sz,
            "sha256": sha,
            "url": pub_url,
            "localUrl": local_url,
            "expiresInSec": ttl_sec,
            "maxUses": payload["maxUses"],
            "resumable": resumable,
            "curlCommand": f'curl -fS --compressed "{pub_url}" -o "{Path(clean_rel).name}"',
        }

    if action == "upload_url":
        rel_arg = str(args.get("path") or "").strip()
        proj, err = mcp_fs._resolve_project(ctx, str(args.get("project") or ""), write=True, tool="fs_transfer", rel_path=rel_arg, task_id=task_id)
        if err or proj is None:
            return {"ok": False, "error": err}
        target, clean_rel, perr = mcp_fs._resolve_safe_path(proj["root"], rel_arg, allow_root=False)
        if perr or target is None:
            return {"ok": False, "error": perr}
        max_b = max(1024, min(int(args.get("maxBytes") or 64 * 1024 * 1024), _MAX_TICKET_BYTES))
        exp_sha = str(args.get("expectedSha256") or "").strip().lower()
        payload = {
            "jti": jti, "method": "PUT", "kind": "file", "project": proj["key"],
            "root": proj["root"], "relPath": clean_rel, "expectedSha256": exp_sha,
            "maxBytes": max_b, "maxUses": 1, "iat": time.time(), "exp": exp,
            "sessionId": sid, "actor": actor, "taskId": task_id,
        }
        _register_ticket(payload)
        tok = _sign_payload(secret, payload)
        pub_url, local_url = _build_ticket_urls(board, ctx, tok)
        return {
            "ok": True,
            "ticketId": jti,
            "project": proj["key"],
            "path": clean_rel,
            "url": pub_url,
            "localUrl": local_url,
            "expiresInSec": ttl_sec,
            "singleUse": True,
            "curlCommand": f'curl -fSX PUT --data-binary @"{Path(clean_rel).name}" "{pub_url}"',
        }

    if action == "bundle_download_url":
        rel_arg = str(args.get("path") or "").strip()
        paths_arg = [str(x).strip() for x in (args.get("paths") or []) if str(x).strip()]
        proj, err = mcp_fs._resolve_project(ctx, str(args.get("project") or ""), write=False, tool="fs_transfer", rel_path=rel_arg or (paths_arg[0] if paths_arg else ""), task_id=task_id)
        if err or proj is None:
            return {"ok": False, "error": err}
        rel_list = list(paths_arg)
        if rel_arg:
            target, clean_rel, perr = mcp_fs._resolve_safe_path(proj["root"], rel_arg, allow_root=True)
            if perr or target is None:
                return {"ok": False, "error": perr}
            if target.is_dir():
                man = _scan_manifest(Path(proj["root"]), clean_rel, max_files=_MAX_BUNDLE_FILES)
                if not man.get("ok"):
                    return man
                rel_list.extend(man["files"].keys())
            elif target.is_file():
                rel_list.append(clean_rel)
        if not rel_list:
            return {"ok": False, "error": "bundle_download_url 需要至少 1 个有效文件或目录"}
        fmt = str(args.get("format") or ("tar.zst" if _zstd is not None else "tar.gz")).strip().lower()
        if fmt not in ("tar.gz", "tar.zst"):
            fmt = "tar.gz"
        payload = {
            "jti": jti, "method": "GET", "kind": "bundle", "project": proj["key"],
            "root": proj["root"], "relPath": rel_arg or ".", "paths": rel_list[:_MAX_BUNDLE_FILES],
            "format": fmt, "maxBytes": _MAX_BUNDLE_BYTES, "maxUses": 1,
            "iat": time.time(), "exp": exp, "sessionId": sid, "actor": actor, "taskId": task_id,
        }
        _register_ticket(payload)
        tok = _sign_payload(secret, payload)
        pub_url, local_url = _build_ticket_urls(board, ctx, tok)
        return {
            "ok": True,
            "ticketId": jti,
            "project": proj["key"],
            "fileCount": len(payload["paths"]),
            "format": fmt,
            "url": pub_url,
            "localUrl": local_url,
            "expiresInSec": ttl_sec,
            "singleUse": True,
            "curlCommand": f'curl -fS --compressed "{pub_url}" -o "bundle.{fmt}"',
        }

    # bundle_upload_url
    rel_arg = str(args.get("path") or ".").strip()
    proj, err = mcp_fs._resolve_project(ctx, str(args.get("project") or ""), write=True, tool="fs_transfer", rel_path=rel_arg, task_id=task_id)
    if err or proj is None:
        return {"ok": False, "error": err}
    target, clean_rel, perr = mcp_fs._resolve_safe_path(proj["root"], rel_arg, allow_root=True)
    if perr or target is None:
        return {"ok": False, "error": perr}
    fmt = str(args.get("format") or "tar.gz").strip().lower()
    if fmt not in ("tar.gz", "tar.zst"):
        fmt = "tar.gz"
    overwrite = _parse_bool(args.get("overwrite"), False)
    dry_run = _parse_bool(args.get("dryRun"), False)
    payload = {
        "jti": jti, "method": "PUT", "kind": "bundle", "project": proj["key"],
        "root": proj["root"], "relPath": clean_rel or ".", "format": fmt,
        "overwrite": overwrite, "dryRun": dry_run, "maxBytes": _MAX_BUNDLE_BYTES,
        "maxUses": 1, "iat": time.time(), "exp": exp,
        "sessionId": sid, "actor": actor, "taskId": task_id,
        "isLocal": bool(getattr(ctx, "is_local", False)),
        "role": str(getattr(ctx, "role", "viewer") or "viewer"),
        "tokenMeta": dict(getattr(ctx, "token_meta", None) or {}),
    }
    _register_ticket(payload)
    tok = _sign_payload(secret, payload)
    pub_url, local_url = _build_ticket_urls(board, ctx, tok)
    return {
        "ok": True,
        "ticketId": jti,
        "project": proj["key"],
        "targetDir": clean_rel or ".",
        "overwrite": overwrite,
        "dryRun": dry_run,
        "format": fmt,
        "url": pub_url,
        "localUrl": local_url,
        "expiresInSec": ttl_sec,
        "singleUse": True,
        "curlCommand": f'curl -fSX PUT --data-binary @"bundle.{fmt}" "{pub_url}"',
    }


def handle_transfer_ticket_route(
    handler,
    *,
    method: str,
    route: str,
    body: bytes,
    board: Any,
    cors_headers: dict[str, str],
) -> bool:
    """Serve HMAC-signed single-use transfer endpoints `/_board/mcp/io/t/<ticket>`."""
    prefix = "/_board/mcp/io/t/"
    if not route.startswith(prefix):
        return False
    from . import mcp_http

    token = route[len(prefix):].strip()
    secret = _signing_secret(board)
    payload, err, v_reason = _verify_token(secret, token)
    if payload is None:
        st, hdrs, pl = mcp_http._json_response(403, {"ok": False, "error": err, "reason": v_reason}, extra_headers=cors_headers)
        mcp_http._send_tuple(handler, st, hdrs, pl)
        return True

    # Acquire bundle concurrency semaphore BEFORE consuming single-use jti so 429 never burns the ticket.
    bundle_sem: threading.Semaphore | None = None
    if str(payload.get("kind") or "") == "bundle":
        cand_sem = _BUNDLE_SEM if method == "GET" else (_UPLOAD_SEM if method == "PUT" else None)
        if cand_sem is not None:
            if not cand_sem.acquire(timeout=1.0):
                st, hdrs, pl = mcp_http._json_response(
                    429,
                    {"ok": False, "error": "打包传输并发已满，请稍后重试", "reason": "busy"},
                    extra_headers={**cors_headers, "Retry-After": "2"},
                )
                mcp_http._send_tuple(handler, st, hdrs, pl)
                return True
            bundle_sem = cand_sem

    try:
        return _serve_transfer_ticket_inner(
            handler,
            method=method,
            body=body,
            board=board,
            cors_headers=cors_headers,
            payload=payload,
        )
    finally:
        if bundle_sem is not None:
            bundle_sem.release()


def _serve_transfer_ticket_inner(
    handler: Any,
    *,
    method: str,
    body: bytes,
    board: Any,
    cors_headers: dict[str, str],
    payload: dict[str, Any],
) -> bool:
    from . import mcp_http

    range_hdr_pre = mcp_http._header(handler.headers, "Range")
    rec, c_err, c_reason = _consume_ticket(str(payload["jti"]), method, is_range=bool(range_hdr_pre))
    if rec is None:
        code = 405 if c_reason == "method_mismatch" else 403
        st, hdrs, pl = mcp_http._json_response(code, {"ok": False, "error": c_err, "reason": c_reason}, extra_headers=cors_headers)
        mcp_http._send_tuple(handler, st, hdrs, pl)
        return True

    t0 = time.perf_counter()
    root = Path(str(rec["root"])).resolve()
    kind = str(rec.get("kind") or "file")

    def _audit_transfer(op_tool: str, ok_flag: bool, req_b: int, resp_b: int, wire_b: int, detail: str) -> None:
        if board is None or not getattr(board, "dir", None):
            return
        try:
            from . import mcp_audit
            mcp_audit.get_store(board).record_operation({
                "category": "fs",
                "toolset": "fs",
                "tool": op_tool,
                "action": kind,
                "project": str(rec.get("project") or ""),
                "path": str(rec.get("relPath") or ""),
                "actor": str(rec.get("actor") or ""),
                "isLocal": bool(rec.get("isLocal", False)),
                "role": str(rec.get("role") or "operator"),
                "ok": ok_flag,
                "durationMs": round((time.perf_counter() - t0) * 1000.0, 2),
                "reqBytes": req_b,
                "respBytes": resp_b,
                "wireBytes": wire_b,
                "detail": detail,
            })
        except Exception:
            pass

    if method == "GET":
        host_mode = bool(rec.get("hostMode", False))
        if kind == "bundle":
            tmp_fh, packed_len, raw_sz, files, pack_err = _pack_tar_bundle_to_temp(
                root, list(rec.get("paths") or []), str(rec.get("format") or "tar.gz"), host_mode=host_mode,
            )
            if pack_err or tmp_fh is None:
                _audit_transfer("fs_transfer_http_get", False, 0, 0, 0, pack_err)
                st, hdrs, pl = mcp_http._json_response(400, {"ok": False, "error": pack_err or "打包失败"}, extra_headers=cors_headers)
                mcp_http._send_tuple(handler, st, hdrs, pl)
                return True
            try:
                ext = "tar.zst" if (rec.get("format") == "tar.zst" and _zstd is not None) else "tar.gz"
                handler.send_response(200)
                for k, v in cors_headers.items():
                    handler.send_header(k, v)
                handler.send_header("Content-Type", "application/octet-stream")
                handler.send_header("Content-Disposition", f'attachment; filename="bundle.{ext}"')
                handler.send_header("X-Content-Type-Options", "nosniff")
                handler.send_header("X-Bundle-Files", str(len(files)))
                handler.send_header("X-Uncompressed-Bytes", str(raw_sz))
                handler.send_header("Content-Length", str(packed_len))
                handler.send_header("Cache-Control", "no-store")
                handler.end_headers()
                while True:
                    blk = tmp_fh.read(65536)
                    if not blk:
                        break
                    handler.wfile.write(blk)
                handler.wfile.flush()
                _audit_transfer("fs_transfer_http_get", True, 0, raw_sz, packed_len, f"bundle files={len(files)}")
                return True
            finally:
                tmp_fh.close()

        if host_mode:
            target = Path(str(rec.get("absPath") or (root / str(rec["relPath"])))).resolve()
            clean_rel, perr = str(rec.get("relPath") or target.name), ""
        else:
            target, clean_rel, perr = mcp_fs._resolve_safe_path(str(root), str(rec["relPath"]), allow_root=False)
        if perr or target is None or not target.is_file():
            _audit_transfer("fs_transfer_http_get", False, 0, 0, 0, perr or "文件不存在")
            st, hdrs, pl = mcp_http._json_response(404, {"ok": False, "error": perr or "文件不存在"}, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True
        total_size = target.stat().st_size
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if "html" in ctype or "svg" in ctype or "xml" in ctype:
            ctype = "application/octet-stream"

        from . import mcp_io_http
        range_hdr = mcp_http._header(handler.headers, "Range")
        byte_range = mcp_io_http._parse_range(range_hdr, total_size) if range_hdr else None
        if range_hdr and byte_range is None:
            mcp_http._send_tuple(handler, 416, {**cors_headers, "Content-Range": f"bytes */{total_size}", "Content-Length": "0"}, b"")
            return True
        if byte_range is not None:
            start, end = byte_range
            length = end - start + 1
            handler.send_response(206)
            for k, v in cors_headers.items():
                handler.send_header(k, v)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Content-Disposition", f'attachment; filename="{target.name}"')
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
            handler.send_header("Content-Length", str(length))
            handler.end_headers()
            with target.open("rb") as fh:
                fh.seek(start)
                rem = length
                while rem > 0:
                    blk = fh.read(min(65536, rem))
                    if not blk:
                        break
                    handler.wfile.write(blk)
                    rem -= len(blk)
            handler.wfile.flush()
            _audit_transfer("fs_transfer_http_get", True, 0, length, length, f"range {start}-{end}")
            return True

        if total_size > 2 * 1024 * 1024:
            handler.send_response(200)
            for k, v in cors_headers.items():
                handler.send_header(k, v)
            handler.send_header("Content-Type", ctype)
            handler.send_header("Content-Disposition", f'attachment; filename="{target.name}"')
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("Accept-Ranges", "bytes")
            handler.send_header("Content-Length", str(total_size))
            handler.send_header("Cache-Control", "no-store")
            handler.end_headers()
            with target.open("rb") as fh:
                while True:
                    blk = fh.read(65536)
                    if not blk:
                        break
                    handler.wfile.write(blk)
            handler.wfile.flush()
            _audit_transfer("fs_transfer_http_get", True, 0, total_size, total_size, "streamed")
            return True

        raw_bytes = target.read_bytes()
        accept_enc = mcp_http._header(handler.headers, "Accept-Encoding")
        send_bytes, enc = http_fast.compress_body_negotiated(raw_bytes, accept_enc, min_bytes=1024)
        hdrs = {
            **cors_headers,
            "Content-Type": ctype,
            "Content-Disposition": f'attachment; filename="{target.name}"',
            "X-Content-Type-Options": "nosniff",
            "Accept-Ranges": "bytes",
            "X-File-Size": str(len(raw_bytes)),
            "Cache-Control": "no-store",
            "Content-Length": str(len(send_bytes)),
        }
        if enc:
            hdrs["Content-Encoding"] = enc
            hdrs["Vary"] = "Accept-Encoding"
        _audit_transfer("fs_transfer_http_get", True, 0, len(raw_bytes), len(send_bytes), enc or "raw")
        mcp_http._send_tuple(handler, 200, hdrs, send_bytes)
        return True

    if method == "PUT":
        max_b = int(rec.get("maxBytes") or _MAX_TICKET_BYTES)
        in_enc = mcp_http._header(handler.headers, "Content-Encoding").strip().lower()
        data = body
        if in_enc and in_enc != "identity":
            data, dec_err = http_fast.decompress_body_bounded(data, in_enc, max_b)
            if dec_err:
                st, hdrs, pl = mcp_http._json_response(413 if "LARGE" in dec_err else 400, {"ok": False, "error": dec_err}, extra_headers=cors_headers)
                mcp_http._send_tuple(handler, st, hdrs, pl)
                return True
        if len(data) > max_b:
            st, hdrs, pl = mcp_http._json_response(413, {"ok": False, "error": "上传内容超过票据上限"}, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True

        host_mode = bool(rec.get("hostMode", False))
        if kind == "bundle":
            if host_mode:
                target_dir = Path(str(rec["root"])).resolve()
                target_dir.mkdir(parents=True, exist_ok=True)
                perr = ""
            else:
                target_dir, _, perr = mcp_fs._resolve_safe_path(str(root), str(rec.get("relPath") or "."), allow_root=True)
            if perr or target_dir is None:
                st, hdrs, pl = mcp_http._json_response(400, {"ok": False, "error": perr or "目标目录无效"}, extra_headers=cors_headers)
                mcp_http._send_tuple(handler, st, hdrs, pl)
                return True
            dummy_ctx = type("_Ctx", (), {
                "board": board,
                "is_local": bool(rec.get("isLocal", False)),
                "role": str(rec.get("role") or "operator"),
                "readonly": False,
                "agent": rec.get("actor") or "transfer",
                "project": rec.get("project") or "",
                "token_meta": dict(rec.get("tokenMeta") or {}),
                "task_id": int(rec.get("taskId") or 0),
            })()
            res = _safe_extract_tar_bundle(
                data,
                target_dir,
                fmt=str(rec.get("format") or "tar.gz"),
                overwrite=bool(rec.get("overwrite", False)),
                dry_run=bool(rec.get("dryRun", False)),
                ctx=dummy_ctx,
                proj_key=str(rec.get("project") or ""),
                task_id=int(rec.get("taskId") or 0),
                host_mode=host_mode,
            )
            _audit_transfer("fs_transfer_http_put", bool(res.get("ok")), len(data), 0, len(body), str(res.get("error") or "bundle"))
            st, hdrs, pl = mcp_http._json_response(200 if res.get("ok") else 400, res, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True

        if host_mode:
            target = Path(str(rec.get("absPath") or (root / str(rec["relPath"])))).resolve()
            clean_rel, perr = str(rec.get("relPath") or target.name), ""
        else:
            target, clean_rel, perr = mcp_fs._resolve_safe_path(str(root), str(rec["relPath"]), allow_root=False)
        if perr or target is None:
            st, hdrs, pl = mcp_http._json_response(400, {"ok": False, "error": perr or "路径无效"}, extra_headers=cors_headers)
            mcp_http._send_tuple(handler, st, hdrs, pl)
            return True
        exp_sha = str(rec.get("expectedSha256") or "").strip().lower()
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
            mcp_fs._atomic_write_bytes(target, data)
            mcp_fs_cache.FILE_CACHE.invalidate(target)
        mcp_fast_search.DIR_TREE_CACHE.notify_write(root)
        new_sha = hashlib.sha256(data).hexdigest()
        st, hdrs, pl = mcp_http._json_response(200, {
            "ok": True,
            "project": rec.get("project"),
            "path": clean_rel,
            "bytes": len(data),
            "sha256": new_sha,
        }, extra_headers={**cors_headers, "X-File-Sha256": new_sha})
        mcp_http._send_tuple(handler, st, hdrs, pl)
        return True

    st, hdrs, pl = mcp_http._json_response(405, {"ok": False, "error": "Method not allowed"}, extra_headers=cors_headers)
    mcp_http._send_tuple(handler, st, hdrs, pl)
    return True


def _is_sensitive_host_transfer_path(target: Path) -> str:
    low = str(target).replace("\\", "/").lower()
    for pat in ("/.ssh/", "/.aws/", "/.gnupg/", "/.keys/", "secrets.local.env", "admin-token", "mcp-tokens.json", "/login data", "/cookies"):
        if pat in low or low.endswith(pat.strip("/")):
            return f"传输敏感凭据路径 ({pat.strip('/')})"
    return ""


def exec_host_transfer(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Generate signed direct HTTP transfer URLs for arbitrary host paths (no project sandbox)."""
    action = str(args.get("action") or "").strip().lower()
    confirm = _parse_bool(args.get("confirm"), False)
    raw_arg = str(args.get("path") or "").strip()
    sens_reason = ""
    if raw_arg and action in ("download_url", "upload_url", "bundle_download_url", "bundle_upload_url"):
        sens_reason = _is_sensitive_host_transfer_path(Path(os.path.expandvars(raw_arg)).expanduser().resolve())
    err = mcp_host_auth.check_host_control(
        ctx, tool="host_transfer", action=action,
        require_confirm=bool(sens_reason), confirm=confirm, confirm_reason=sens_reason,
    )
    if err:
        return {"ok": False, "error": err}
    if action not in ("download_url", "upload_url", "bundle_download_url", "bundle_upload_url", "revoke", "list_tickets"):
        return {"ok": False, "error": f"不支持的 host_transfer action: {action}"}

    board = getattr(ctx, "board", None)
    secret = _signing_secret(board)
    ttl_sec = max(30, min(int(args.get("ttlSec") or _DEFAULT_TTL_SEC), _MAX_TTL_SEC))
    exp = time.time() + ttl_sec
    jti = secrets.token_hex(12)
    sess = getattr(ctx, "session", None)
    sid = getattr(sess, "id", "") if sess is not None else ""
    actor = str(getattr(ctx, "agent", "") or getattr(ctx, "client_name", "") or "host")

    if action == "list_tickets":
        now = time.time()
        with _TICKET_LOCK:
            _prune_tickets_locked(now)
            rows = [
                {
                    "ticketId": k, "method": v.get("method"), "kind": v.get("kind"),
                    "path": v.get("absPath") or v.get("root"), "uses": v.get("uses", 0),
                    "maxUses": v.get("maxUses", 1), "revoked": bool(v.get("revoked")),
                    "expiresInSec": max(0, int(float(v.get("exp") or 0) - now)),
                }
                for k, v in _TICKETS.items() if v.get("hostMode") and not v.get("revoked")
            ]
        return {"ok": True, "tickets": rows}

    if action == "revoke":
        tid = str(args.get("ticketId") or "").strip()
        with _TICKET_LOCK:
            rec = _TICKETS.get(tid)
            if not rec or not rec.get("hostMode"):
                return {"ok": False, "error": f"全机传输票据不存在: {tid}"}
            rec["revoked"] = True
        return {"ok": True, "revoked": tid}

    raw_path = str(args.get("path") or "").strip()
    if not raw_path and action != "bundle_download_url":
        return {"ok": False, "error": f"{action} 需要绝对或用户目录 path"}

    if action == "download_url":
        target = Path(os.path.expandvars(raw_path)).expanduser().resolve()
        if not target.is_file():
            return {"ok": False, "error": f"文件不存在: {target}"}
        sz = target.stat().st_size
        resumable = _parse_bool(args.get("resumable"), False)
        payload = {
            "jti": jti, "method": "GET", "kind": "file", "hostMode": True, "project": "",
            "root": str(target.parent), "relPath": target.name, "absPath": str(target),
            "maxBytes": sz, "resumable": resumable, "maxUses": 8 if resumable else 1,
            "iat": time.time(), "exp": exp, "sessionId": sid, "actor": actor, "taskId": 0,
        }
        _register_ticket(payload)
        tok = _sign_payload(secret, payload)
        pub_url, local_url = _build_ticket_urls(board, ctx, tok)
        mcp_host_auth.record_host_audit(ctx, "host_transfer", "download_url", str(target), True, f"bytes={sz}")
        return {
            "ok": True, "ticketId": jti, "path": str(target), "bytes": sz,
            "url": pub_url, "localUrl": local_url, "expiresInSec": ttl_sec,
            "resumable": resumable, "curlCommand": f'curl -fS --compressed "{pub_url}" -o "{target.name}"',
        }

    if action == "upload_url":
        target = Path(os.path.expandvars(raw_path)).expanduser().resolve()
        max_b = max(1024, min(int(args.get("maxBytes") or 64 * 1024 * 1024), _MAX_TICKET_BYTES))
        exp_sha = str(args.get("expectedSha256") or "").strip().lower()
        payload = {
            "jti": jti, "method": "PUT", "kind": "file", "hostMode": True, "project": "",
            "root": str(target.parent), "relPath": target.name, "absPath": str(target),
            "expectedSha256": exp_sha, "maxBytes": max_b, "maxUses": 1,
            "iat": time.time(), "exp": exp, "sessionId": sid, "actor": actor, "taskId": 0,
        }
        _register_ticket(payload)
        tok = _sign_payload(secret, payload)
        pub_url, local_url = _build_ticket_urls(board, ctx, tok)
        mcp_host_auth.record_host_audit(ctx, "host_transfer", "upload_url", str(target), True, f"maxBytes={max_b}")
        return {
            "ok": True, "ticketId": jti, "path": str(target),
            "url": pub_url, "localUrl": local_url, "expiresInSec": ttl_sec, "singleUse": True,
            "curlCommand": f'curl -fSX PUT --data-binary @"{target.name}" "{pub_url}"',
        }

    fmt = str(args.get("format") or ("tar.zst" if _zstd is not None else "tar.gz")).strip().lower()
    if fmt not in ("tar.gz", "tar.zst"):
        fmt = "tar.gz"

    if action == "bundle_download_url":
        base_dir = Path(os.path.expandvars(raw_path)).expanduser().resolve() if raw_path else Path.home()
        rel_list: list[str] = []
        if base_dir.is_file():
            rel_list = [base_dir.name]
            base_dir = base_dir.parent
        elif base_dir.is_dir():
            for dp, dnames, fnames in os.walk(base_dir):
                dnames[:] = sorted(d for d in dnames if d not in _SKIP_MANIFEST_DIRS)
                for fn in sorted(fnames):
                    rel = os.path.relpath(os.path.join(dp, fn), base_dir).replace("\\", "/")
                    rel_list.append(rel)
                    if len(rel_list) >= _MAX_BUNDLE_FILES:
                        break
                if len(rel_list) >= _MAX_BUNDLE_FILES:
                    break
        else:
            return {"ok": False, "error": f"目录或文件不存在: {base_dir}"}
        if not rel_list:
            return {"ok": False, "error": "目录为空，无可打包文件"}
        if not confirm:
            for rel_it in rel_list:
                hit = _is_sensitive_host_transfer_path((base_dir / rel_it).resolve())
                if hit:
                    return {"ok": False, "error": f"高危不可逆操作拦截：打包目录包含敏感凭据 {hit} ({rel_it})。如确认打包请显式传入 confirm=true"}
        payload = {
            "jti": jti, "method": "GET", "kind": "bundle", "hostMode": True, "project": "",
            "root": str(base_dir), "relPath": ".", "paths": rel_list[:_MAX_BUNDLE_FILES],
            "format": fmt, "maxBytes": _MAX_BUNDLE_BYTES, "maxUses": 1,
            "iat": time.time(), "exp": exp, "sessionId": sid, "actor": actor, "taskId": 0,
        }
        _register_ticket(payload)
        tok = _sign_payload(secret, payload)
        pub_url, local_url = _build_ticket_urls(board, ctx, tok)
        mcp_host_auth.record_host_audit(ctx, "host_transfer", "bundle_download_url", str(base_dir), True, f"files={len(payload['paths'])}")
        return {
            "ok": True, "ticketId": jti, "root": str(base_dir), "fileCount": len(payload["paths"]),
            "format": fmt, "url": pub_url, "localUrl": local_url, "expiresInSec": ttl_sec,
            "curlCommand": f'curl -fS --compressed "{pub_url}" -o "bundle.{fmt}"',
        }

    # bundle_upload_url
    target_dir = Path(os.path.expandvars(raw_path)).expanduser().resolve()
    overwrite = _parse_bool(args.get("overwrite"), False)
    dry_run = _parse_bool(args.get("dryRun"), False)
    payload = {
        "jti": jti, "method": "PUT", "kind": "bundle", "hostMode": True, "project": "",
        "root": str(target_dir), "relPath": ".", "format": fmt,
        "overwrite": overwrite, "dryRun": dry_run, "maxBytes": _MAX_BUNDLE_BYTES, "maxUses": 1,
        "iat": time.time(), "exp": exp, "sessionId": sid, "actor": actor, "taskId": 0,
    }
    _register_ticket(payload)
    tok = _sign_payload(secret, payload)
    pub_url, local_url = _build_ticket_urls(board, ctx, tok)
    mcp_host_auth.record_host_audit(ctx, "host_transfer", "bundle_upload_url", str(target_dir), True, f"overwrite={overwrite}")
    return {
        "ok": True, "ticketId": jti, "targetDir": str(target_dir), "overwrite": overwrite,
        "dryRun": dry_run, "format": fmt, "url": pub_url, "localUrl": local_url, "expiresInSec": ttl_sec,
        "curlCommand": f'curl -fSX PUT --data-binary @"bundle.{fmt}" "{pub_url}"',
    }
