"""High-speed file operations, smart edit/rebase, atomic multi-file WAL transactions, and streaming IO.

Pure stdlib module complementing `mcp_fs.py` for AllHarness Gateway MCP Engine v2.
All operations strictly enforce `mcp_fs` project permissions, path containment,
secret/artifact denylists, and worktree isolation.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import difflib
import fnmatch
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from typing import Any

from . import mcp_fast_search, mcp_fs_cache, mcp_tool_ergonomics

MAX_STREAM_BYTES = 256 * 1024 * 1024
DEFAULT_STREAM_CHUNK = 256 * 1024
MAX_STREAM_CHUNK = 512 * 1024
MAX_BATCH_READ_BYTES = 84_000
_SEARCH_WORKERS = 8
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _fs():
    from . import mcp_fs
    return mcp_fs


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            blk = fh.read(1024 * 1024)
            if not blk:
                break
            h.update(blk)
    return h.hexdigest()


# ── Fast Directory Listing ───────────────────────────────────────────────────


def fast_fs_list(args: dict[str, Any], ctx) -> dict[str, Any]:
    fs = _fs()
    raw_path, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(
        str(args.get("path") or "."), str(args.get("project") or ""), ctx
    )
    if conflict_err:
        return {"ok": False, "error": conflict_err}
    proj, err = fs._resolve_project(
        ctx,
        eff_proj,
        write=False,
        tool="fs_list",
        rel_path=raw_path,
        workspace_mode=str(args.get("workspace") or "auto"),
        task_id=int(args.get("taskId") or 0),
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    rel_norm = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], raw_path)
    target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], rel_norm, allow_root=True)
    if path_err or target is None:
        return {"ok": False, "error": path_err}
    if not target.exists() or not target.is_dir():
        return {"ok": False, "error": f"目录不存在: {rel_posix or '.'}"}

    max_depth = max(1, min(int(args.get("depth") or 2), 4))
    limit = max(1, min(int(args.get("limit") or 200), 500))
    glob_pat = str(args.get("glob") or "").strip().lower()
    sort_by = str(args.get("sortBy") or "name").strip().lower()
    include_hash = bool(args.get("includeHash", False))
    root = Path(proj["root"]).resolve()

    entries: list[dict[str, Any]] = []
    truncated = False

    def _walk(cur: Path, cur_rel: str, depth: int) -> None:
        nonlocal truncated
        if truncated or depth > max_depth:
            return
        try:
            with os.scandir(cur) as it:
                dirents = list(it)
        except OSError:
            return
        if sort_by == "name":
            dirents.sort(key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
        else:
            def _sk(e):
                try:
                    st = e.stat(follow_symlinks=False)
                    return (not e.is_dir(follow_symlinks=False), -(st.st_mtime if sort_by == "mtime" else st.st_size), e.name.lower())
                except OSError:
                    return (not e.is_dir(follow_symlinks=False), 0, e.name.lower())
            dirents.sort(key=_sk)

        for entry in dirents:
            if len(entries) >= limit:
                truncated = True
                return
            rel = f"{cur_rel}/{entry.name}" if cur_rel else entry.name
            if fs._is_denied_rel(rel):
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                is_link = entry.is_symlink()
            except OSError:
                continue
            if glob_pat:
                matched = fnmatch.fnmatch(entry.name.lower(), glob_pat) or fnmatch.fnmatch(rel.lower(), glob_pat)
            else:
                matched = True
            if matched:
                item: dict[str, Any] = {"path": rel, "type": "dir" if is_dir else "file"}
                if not is_dir:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        item["size"] = st.st_size
                        item["mtimeNs"] = st.st_mtime_ns
                        if include_hash and st.st_size <= mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES:
                            cf = mcp_fs_cache.FILE_CACHE.get_or_load(Path(entry.path))
                            item["sha256"] = cf.sha256
                    except OSError:
                        pass
                entries.append(item)
            if is_dir and depth < max_depth and not is_link:
                _walk(Path(entry.path), rel, depth + 1)

    _walk(target, rel_posix, 1)
    fs._step(ctx, "fs_scan", "列出目录 (scandir)", target=rel_posix or ".", detail=f"entries={len(entries)} truncated={truncated}")
    fs._audit(ctx, "fs_list", proj["key"], rel_posix or ".", "read", True)
    return {
        "ok": True,
        "project": proj["key"],
        "resolvedWorkspace": proj.get("isolationMode", "direct"),
        "path": rel_posix or ".",
        "count": len(entries),
        "truncated": truncated,
        "entries": entries,
    }


# ── Fast Cached File Read ────────────────────────────────────────────────────


def fast_fs_read(args: dict[str, Any], ctx) -> dict[str, Any]:
    fs = _fs()
    rel_arg, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(
        str(args.get("path") or ""), str(args.get("project") or ""), ctx
    )
    if conflict_err:
        return {"ok": False, "error": conflict_err}
    proj, err = fs._resolve_project(
        ctx,
        eff_proj,
        write=False,
        tool="fs_read",
        rel_path=rel_arg,
        workspace_mode=str(args.get("workspace") or "auto"),
        task_id=int(args.get("taskId") or 0),
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    rel_norm = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], rel_arg)
    target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], rel_norm, allow_root=False)
    if path_err or target is None:
        return {"ok": False, "error": path_err}
    if not target.exists() or not target.is_file():
        return {"ok": False, "error": f"文件不存在: {rel_posix}"}

    with_line_numbers = bool(args.get("withLineNumbers", True))
    metadata_only = bool(args.get("metadataOnly", False))
    symbol_query = str(args.get("symbol") or "").strip()
    include_outline = bool(args.get("includeOutline", False))
    resolved_sym: dict[str, Any] | None = None
    outline_syms: list[dict[str, Any]] | None = None
    if symbol_query or include_outline:
        if symbol_query:
            resolved_sym, outline_syms = mcp_fast_search.resolve_symbol_span(target, rel_posix, symbol_query)
            if resolved_sym is None:
                avail = [
                    {"name": s.get("qualifiedName") or s.get("name"), "kind": s.get("kind"), "line": s.get("line"), "endLine": s.get("endLine")}
                    for s in (outline_syms or [])[:40]
                ]
                return {
                    "ok": False,
                    "error": f"未在 {rel_posix} 中找到符号 '{symbol_query}'",
                    "availableSymbols": avail,
                }
        else:
            outline_syms = mcp_fast_search.cached_outline_file(target, rel_posix)

    try:
        st = target.stat()
    except OSError as exc:
        return {"ok": False, "error": f"读取失败: {exc}"}

    if st.st_size > mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES:
        # Stream large text files line-by-line without caching the whole blob in memory.
        try:
            with target.open("rb") as fh:
                head = fh.read(8192)
            if b"\x00" in head:
                return {"ok": False, "error": f"不支持读取二进制文件（大文件请用 fs_stream_read）: {rel_posix}"}
            digest = _sha256_file(target)
            line_ending = "CRLF" if b"\r\n" in head else "LF"
            start_line = max(1, int(args.get("startLine") or 1))
            end_req = int(args.get("endLine") or (start_line + 249))
            max_end = start_line + fs.MAX_READ_LINES - 1
            end_cap = min(end_req, max_end)
            numbered: list[str] = []
            acc_bytes = 0
            clipped = False
            total_lines = 0
            last_line = start_line - 1
            with target.open("r", encoding="utf-8", errors="replace") as fh:
                for idx, raw_ln in enumerate(fh, start=1):
                    total_lines = idx
                    if metadata_only or idx < start_line or idx > end_cap or clipped:
                        continue
                    ln = raw_ln.rstrip("\r\n")
                    formatted = f"{idx}: {ln}" if with_line_numbers else ln
                    acc_bytes += len(formatted.encode("utf-8")) + 1
                    if acc_bytes > fs.MAX_READ_BYTES and numbered:
                        clipped = True
                        continue
                    numbered.append(formatted)
                    last_line = idx
            return {
                "ok": True,
                "project": proj["key"],
                "resolvedWorkspace": proj.get("isolationMode", "direct"),
                "path": rel_posix,
                "sha256": digest,
                "bytes": st.st_size,
                "lineEnding": line_ending,
                "totalLines": total_lines,
                "startLine": start_line,
                "endLine": last_line if numbered else start_line - 1,
                "truncated": last_line < total_lines or clipped,
                "content": "" if metadata_only else "\n".join(numbered),
            }
        except OSError as exc:
            return {"ok": False, "error": f"读取失败: {exc}"}

    try:
        cf = mcp_fs_cache.FILE_CACHE.get_or_load(target)
    except OSError as exc:
        return {"ok": False, "error": f"读取失败: {exc}"}

    if cf.is_binary:
        return {"ok": False, "error": f"不支持读取二进制文件: {rel_posix}"}

    # Record baseline in VersionSnapshotRing so concurrent auto-rebase can diff against it
    lf_text = cf.text.replace("\r\n", "\n")
    mcp_fs_cache.VERSION_RING.record(target, cf.sha256, lf_text)

    total_lines = len(cf.lines)
    if resolved_sym is not None:
        start_line = max(1, int(resolved_sym.get("line") or 1))
        end_req = int(resolved_sym.get("endLine") or start_line)
    else:
        start_line = max(1, int(args.get("startLine") or 1))
        end_req = int(args.get("endLine") or (start_line + 249))
    end_line = min(total_lines, max(start_line, min(end_req, start_line + fs.MAX_READ_LINES - 1)))

    if metadata_only:
        fs._step(ctx, "fs_read", "读取文件元数据", target=rel_posix, detail=f"lines={total_lines} bytes={cf.size}")
        fs._audit(ctx, "fs_read", proj["key"], rel_posix, "read", True)
        return {
            "ok": True,
            "project": proj["key"],
            "resolvedWorkspace": proj.get("isolationMode", "direct"),
            "path": rel_posix,
            "sha256": cf.sha256,
            "bytes": cf.size,
            "lineEnding": cf.line_ending,
            "totalLines": total_lines,
            "startLine": start_line,
            "endLine": 0,
            "truncated": total_lines > 0,
            "content": "",
        }

    slice_lines = cf.lines[start_line - 1:end_line] if total_lines > 0 else ()
    numbered = []
    acc_bytes = 0
    clipped_by_bytes = False
    for idx, ln in enumerate(slice_lines, start=start_line):
        formatted = f"{idx}: {ln}" if with_line_numbers else ln
        acc_bytes += len(formatted.encode("utf-8")) + 1
        if acc_bytes > fs.MAX_READ_BYTES and numbered:
            clipped_by_bytes = True
            end_line = idx - 1
            break
        numbered.append(formatted)

    fs._step(ctx, "fs_read", "读取文件切片", target=rel_posix, detail=f"lines={start_line}-{end_line}/{total_lines} bytes={cf.size}")
    fs._audit(ctx, "fs_read", proj["key"], rel_posix, "read", True)
    res_out: dict[str, Any] = {
        "ok": True,
        "project": proj["key"],
        "resolvedWorkspace": proj.get("isolationMode", "direct"),
        "path": rel_posix,
        "sha256": cf.sha256,
        "bytes": cf.size,
        "lineEnding": cf.line_ending,
        "totalLines": total_lines,
        "startLine": start_line,
        "endLine": end_line if numbered else start_line - 1,
        "truncated": end_line < total_lines or clipped_by_bytes,
        "content": "\n".join(numbered),
    }
    if resolved_sym is not None:
        res_out["resolvedSymbol"] = resolved_sym
    if include_outline and outline_syms is not None:
        res_out["outline"] = [
            {"name": s.get("qualifiedName") or s.get("name"), "kind": s.get("kind"), "line": s.get("line"), "endLine": s.get("endLine")}
            for s in outline_syms[:80]
        ]
    return res_out


# ── Fast Cancellable Parallel Search ─────────────────────────────────────────


def fast_fs_search(args: dict[str, Any], ctx) -> dict[str, Any]:
    return mcp_fast_search.fast_fs_search_v2(args, ctx)


# ── Batch Stat & Batch Parallel Read ─────────────────────────────────────────


def exec_fs_stat(args: dict[str, Any], ctx) -> dict[str, Any]:
    fs = _fs()
    paths = args.get("paths")
    if not isinstance(paths, list) or not paths or len(paths) > 64:
        return {"ok": False, "error": "paths 必须为 1..64 项数组"}
    include_hash = bool(args.get("includeHash", False))
    include_lines = bool(args.get("includeLineCount", False))
    task_id = int(args.get("taskId") or 0)
    ws_mode = str(args.get("workspace") or "auto")
    raw_first = next((str(p).strip() for p in paths if str(p or "").strip() and str(p).strip() != "."), "")
    first_rel, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(
        raw_first, str(args.get("project") or ""), ctx
    )
    if conflict_err:
        return {"ok": False, "error": conflict_err}
    proj, err = fs._resolve_project(
        ctx,
        eff_proj,
        write=False,
        tool="fs_stat",
        rel_path=first_rel,
        workspace_mode=ws_mode,
        task_id=task_id,
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    results: list[dict[str, Any]] = []
    for raw_p in paths:
        rel_arg = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], str(raw_p or "").strip())
        target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], rel_arg, allow_root=False)
        if path_err or target is None:
            results.append({"ok": False, "path": rel_arg, "error": path_err})
            continue
        if not target.exists():
            results.append({"ok": True, "path": rel_posix, "exists": False})
            continue
        if target.is_dir():
            results.append({"ok": True, "path": rel_posix, "exists": True, "type": "dir"})
            continue
        try:
            st = target.stat()
            item: dict[str, Any] = {
                "ok": True,
                "path": rel_posix,
                "exists": True,
                "type": "file",
                "size": st.st_size,
                "mtimeNs": st.st_mtime_ns,
            }
            if (include_hash or include_lines) and st.st_size <= mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES:
                cf = mcp_fs_cache.FILE_CACHE.get_or_load(target)
                item["isBinary"] = cf.is_binary
                if include_hash:
                    item["sha256"] = cf.sha256
                if include_lines and not cf.is_binary:
                    item["lineCount"] = len(cf.lines)
                    item["lineEnding"] = cf.line_ending
            elif include_hash:
                item["sha256"] = _sha256_file(target)
            results.append(item)
        except OSError as exc:
            results.append({"ok": False, "path": rel_posix, "error": str(exc)})

    fs._step(ctx, "fs_scan", "批量文件状态", target=proj["key"], detail=f"count={len(results)}")
    fs._audit(ctx, "fs_stat", proj["key"], f"{len(results)} paths", "read", True)
    return {
        "ok": True,
        "project": proj["key"],
        "resolvedWorkspace": proj.get("isolationMode", "direct"),
        "count": len(results),
        "items": results,
    }


def exec_fs_read_batch(args: dict[str, Any], ctx) -> dict[str, Any]:
    fs = _fs()
    items = args.get("items")
    if not isinstance(items, list) or not items or len(items) > 32:
        return {"ok": False, "error": "items 必须为 1..32 项数组"}
    task_id = int(args.get("taskId") or 0)
    ws_mode = str(args.get("workspace") or "auto")
    proj_arg = args.get("project", "")
    first_rel = ""
    eff_proj = str(proj_arg or "")
    for it in items:
        if isinstance(it, dict):
            cand = str(it.get("path") or "").strip()
            if cand and cand != ".":
                first_rel, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(cand, str(proj_arg or ""), ctx)
                if conflict_err:
                    return {"ok": False, "error": conflict_err}
                break
    proj, err = fs._resolve_project(
        ctx,
        eff_proj,
        write=False,
        tool="fs_read_batch",
        rel_path=first_rel,
        workspace_mode=ws_mode,
        task_id=task_id,
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    default_num = bool(args.get("withLineNumbers", True))

    def _read_one(spec: Any) -> dict[str, Any]:
        if not isinstance(spec, dict):
            return {"ok": False, "error": "item 必须是对象"}
        rel_arg = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], str(spec.get("path") or ""))
        target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], rel_arg, allow_root=False)
        if path_err or target is None:
            return {"ok": False, "path": rel_arg, "error": path_err}
        if not target.exists() or not target.is_file():
            return {"ok": False, "path": rel_posix, "error": f"文件不存在: {rel_posix}"}
        try:
            st = target.stat()
            if st.st_size > mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES:
                return {"ok": False, "path": rel_posix, "error": "单文件超过 2MB，请使用 fs_read 或 fs_stream_read"}
            cf = mcp_fs_cache.FILE_CACHE.get_or_load(target)
        except OSError as exc:
            return {"ok": False, "path": rel_posix, "error": str(exc)}
        if cf.is_binary:
            return {"ok": False, "path": rel_posix, "error": f"不支持读取二进制文件: {rel_posix}"}
        mcp_fs_cache.VERSION_RING.record(target, cf.sha256, cf.text.replace("\r\n", "\n"))
        total_lines = len(cf.lines)
        start_line = max(1, int(spec.get("startLine") or 1))
        end_req = int(spec.get("endLine") or (start_line + 249))
        end_line = min(total_lines, max(start_line, min(end_req, start_line + fs.MAX_READ_LINES - 1)))
        with_num = bool(spec.get("withLineNumbers", default_num))
        slice_lines = cf.lines[start_line - 1:end_line] if total_lines > 0 else ()
        out_lines = [
            f"{idx}: {ln}" if with_num else ln
            for idx, ln in enumerate(slice_lines, start=start_line)
        ]
        content = "\n".join(out_lines)
        return {
            "ok": True,
            "path": rel_posix,
            "sha256": cf.sha256,
            "bytes": cf.size,
            "lineEnding": cf.line_ending,
            "totalLines": total_lines,
            "startLine": start_line,
            "endLine": end_line if out_lines else start_line - 1,
            "truncated": end_line < total_lines,
            "content": content,
        }

    with ThreadPoolExecutor(max_workers=min(_SEARCH_WORKERS, len(items))) as pool:
        raw_results = list(pool.map(_read_one, items))

    # Enforce combined response budget so result fits comfortably inside MAX_RESULT_CHARS
    acc_chars = 0
    final_results: list[dict[str, Any]] = []
    budget_truncated = False
    for r in raw_results:
        if r.get("ok"):
            c = str(r.get("content") or "")
            if acc_chars + len(c) > MAX_BATCH_READ_BYTES and final_results:
                r = {**r, "content": "", "truncated": True, "budgetSkipped": True}
                budget_truncated = True
            else:
                acc_chars += len(c)
        final_results.append(r)

    fs._step(ctx, "fs_read", "并行批量读取", target=proj["key"], detail=f"files={len(final_results)} chars={acc_chars}")
    fs._audit(ctx, "fs_read_batch", proj["key"], f"{len(final_results)} files", "read", True)
    return {
        "ok": True,
        "project": proj["key"],
        "resolvedWorkspace": proj.get("isolationMode", "direct"),
        "count": len(final_results),
        "budgetTruncated": budget_truncated,
        "items": final_results,
    }


# ── Smart Edit Matching & Non-Overlapping 3-Way Auto-Rebase ──────────────────


def apply_smart_edits(
    lf_before: str,
    edits: list[dict[str, Any]],
    *,
    match_mode: str = "exact",
) -> tuple[str, int, str]:
    """Apply edits with `exact`, `whitespace`, `smart`, or `line_range` matching."""
    cur, total_replaced, err, _ = mcp_tool_ergonomics.apply_smart_edits_v2(
        lf_before, edits, match_mode=match_mode
    )
    return cur, total_replaced, err


def _changed_line_spans(base_lines: list[str], mod_lines: list[str]) -> list[tuple[int, int, list[str]]]:
    """Return list of (i1, i2, replacement_lines) in base_lines coordinates."""
    sm = difflib.SequenceMatcher(None, base_lines, mod_lines, autojunk=False)
    hunks: list[tuple[int, int, list[str]]] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "equal":
            hunks.append((i1, i2, mod_lines[j1:j2]))
    return hunks


def try_auto_rebase_edit(
    target_path: Path,
    expected_sha: str,
    current_lf: str,
    current_sha: str,
    edits: list[dict[str, Any]],
    match_mode: str,
    rel_posix: str,
) -> tuple[bool, str, int, dict[str, Any]]:
    """Attempt conflict-free 3-way rebase when CAS fails but edits touch disjoint lines.

    Returns (ok, merged_lf, replaced_count, meta_or_error).
    """
    fs = _fs()
    base_lf = mcp_fs_cache.VERSION_RING.get(target_path, expected_sha)
    if base_lf is None:
        return False, "", 0, {
            "conflict": True,
            "reason": "no_base_snapshot",
            "currentSha256": current_sha,
        }

    edited_base_lf, replaced, apply_err = apply_smart_edits(base_lf, edits, match_mode=match_mode)
    if apply_err:
        return False, "", 0, {
            "conflict": True,
            "reason": apply_err,
            "currentSha256": current_sha,
            "conflictDiff": fs._compact_diff(base_lf, current_lf, rel_posix),
        }

    base_lines = base_lf.split("\n")
    cur_lines = current_lf.split("\n")
    ed_lines = edited_base_lf.split("\n")

    cur_hunks = _changed_line_spans(base_lines, cur_lines)
    ed_hunks = _changed_line_spans(base_lines, ed_lines)

    # Strict non-overlap check with 1-line safety margin
    for ci1, ci2, _ in cur_hunks:
        for ei1, ei2, _ in ed_hunks:
            c_lo, c_hi = ci1 - 1, ci2 + 1
            e_lo, e_hi = ei1, ei2
            if c_lo < e_hi and e_lo < c_hi:
                return False, "", 0, {
                    "conflict": True,
                    "reason": f"并发修改与目标行区间 [{ei1 + 1}, {ei2}] 存在重叠冲突",
                    "currentSha256": current_sha,
                    "conflictDiff": fs._compact_diff(base_lf, current_lf, rel_posix),
                }

    # Merge disjoint hunks in reverse base-line order
    merged = list(base_lines)
    combined = [(i1, i2, rep, "cur") for i1, i2, rep in cur_hunks] + [
        (i1, i2, rep, "ed") for i1, i2, rep in ed_hunks
    ]
    combined.sort(key=lambda x: (x[0], x[1]), reverse=True)
    for i1, i2, rep, _ in combined:
        merged[i1:i2] = rep

    return True, "\n".join(merged), replaced, {
        "rebased": True,
        "baseSha256": expected_sha,
        "preRebaseSha256": current_sha,
        "rebaseNotice": "并发修改位于互不重叠行区间，已安全执行 3-way 自动 Rebase（传 autoRebase=false 可强制严格冲突拦截）",
    }


# ── Unified Diff & Codex Patch Parser + Atomic Application ───────────────────


_UNIFIED_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _parse_codex_patch(patch_text: str) -> list[dict[str, Any]]:
    lines = patch_text.replace("\r\n", "\n").splitlines()
    ops: list[dict[str, Any]] = []
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        if ln.startswith("*** Begin Patch") or ln.startswith("*** End Patch"):
            i += 1
            continue
        if ln.startswith("*** Add File: "):
            path = ln[len("*** Add File: "):].strip()
            i += 1
            buf: list[str] = []
            while i < n and not lines[i].startswith("*** "):
                raw = lines[i]
                buf.append(raw[1:] if raw.startswith("+") else raw)
                i += 1
            ops.append({"op": "write", "path": path, "content": "\n".join(buf) + ("\n" if buf else ""), "createOnly": True})
            continue
        if ln.startswith("*** Delete File: "):
            path = ln[len("*** Delete File: "):].strip()
            ops.append({"op": "delete", "path": path})
            i += 1
            continue
        if ln.startswith("*** Update File: "):
            path = ln[len("*** Update File: "):].strip()
            i += 1
            move_to = ""
            if i < n and lines[i].startswith("*** Move to: "):
                move_to = lines[i][len("*** Move to: "):].strip()
                i += 1
            hunk_edits: list[dict[str, Any]] = []
            while i < n and not lines[i].startswith("*** "):
                if lines[i].startswith("@@"):
                    i += 1
                    old_blk: list[str] = []
                    new_blk: list[str] = []
                    while i < n and not lines[i].startswith("@@") and not lines[i].startswith("*** "):
                        hl = lines[i]
                        if hl == "\\ No newline at end of file":
                            i += 1
                            continue
                        if hl.startswith("-"):
                            old_blk.append(hl[1:])
                        elif hl.startswith("+"):
                            new_blk.append(hl[1:])
                        elif hl.startswith(" "):
                            old_blk.append(hl[1:])
                            new_blk.append(hl[1:])
                        else:
                            old_blk.append(hl)
                            new_blk.append(hl)
                        i += 1
                    if old_blk:
                        hunk_edits.append({"target": "\n".join(old_blk), "replacement": "\n".join(new_blk)})
                else:
                    i += 1
            if hunk_edits:
                ops.append({"op": "multi_edit", "path": path, "edits": hunk_edits})
            if move_to:
                ops.append({"op": "move", "fromPath": path, "toPath": move_to, "overwrite": True})
            continue
        i += 1
    return ops


def _parse_unified_diff(patch_text: str) -> list[dict[str, Any]]:
    lines = patch_text.replace("\r\n", "\n").splitlines()
    ops: list[dict[str, Any]] = []
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        if ln.startswith("--- "):
            old_p = ln[4:].split("\t", 1)[0].strip()
            if i + 1 < n and lines[i + 1].startswith("+++ "):
                new_p = lines[i + 1][4:].split("\t", 1)[0].strip()
                i += 2
                old_clean = old_p[2:] if old_p.startswith("a/") else old_p
                new_clean = new_p[2:] if new_p.startswith("b/") else new_p
                hunk_edits: list[dict[str, Any]] = []
                add_lines: list[str] = []
                while i < n and not lines[i].startswith("--- ") and not lines[i].startswith("diff --git "):
                    m = _UNIFIED_HUNK_RE.match(lines[i])
                    if not m:
                        i += 1
                        continue
                    hunk_start = int(m.group(1))
                    i += 1
                    old_blk: list[str] = []
                    new_blk: list[str] = []
                    while i < n and not lines[i].startswith("@@") and not lines[i].startswith("--- ") and not lines[i].startswith("diff --git "):
                        hl = lines[i]
                        if hl == "\\ No newline at end of file":
                            i += 1
                            continue
                        if hl.startswith("-"):
                            old_blk.append(hl[1:])
                        elif hl.startswith("+"):
                            new_blk.append(hl[1:])
                            add_lines.append(hl[1:])
                        elif hl.startswith(" "):
                            old_blk.append(hl[1:])
                            new_blk.append(hl[1:])
                        i += 1
                    if old_blk:
                        hunk_edits.append({"target": "\n".join(old_blk), "replacement": "\n".join(new_blk), "nearLine": hunk_start})
                if old_clean == "/dev/null" and new_clean != "/dev/null":
                    ops.append({"op": "write", "path": new_clean, "content": "\n".join(add_lines) + ("\n" if add_lines else ""), "createOnly": True})
                elif new_clean == "/dev/null" and old_clean != "/dev/null":
                    ops.append({"op": "delete", "path": old_clean})
                elif hunk_edits:
                    ops.append({"op": "multi_edit", "path": new_clean, "edits": hunk_edits})
                continue
        i += 1
    return ops


def exec_fs_patch(args: dict[str, Any], ctx) -> dict[str, Any]:
    patch_text = str(args.get("patch") or "")
    if not patch_text.strip():
        return {"ok": False, "error": "patch 不能为空"}
    if "*** Begin Patch" in patch_text or "*** Update File:" in patch_text or "*** Add File:" in patch_text:
        ops = _parse_codex_patch(patch_text)
    else:
        ops = _parse_unified_diff(patch_text)
    if not ops:
        return {"ok": False, "error": "未能从 patch 中解析出任何有效文件修改"}

    expected_map = args.get("expectedSha256Map") if isinstance(args.get("expectedSha256Map"), dict) else {}
    default_sha = str(args.get("expectedSha256") or "").strip().lower()
    fuzz = max(0, min(int(args.get("fuzz") or 0), 2))
    match_mode = {0: "exact", 1: "whitespace", 2: "smart"}.get(fuzz, "exact")

    for op in ops:
        p = str(op.get("path") or op.get("fromPath") or "")
        if op["op"] == "write" and op.get("createOnly"):
            op["expectedSha256"] = expected_map.get(p, "absent")
        elif p in expected_map:
            op["expectedSha256"] = expected_map[p]
        elif default_sha and len(ops) == 1:
            op["expectedSha256"] = default_sha
        elif op["op"] in ("edit", "multi_edit"):
            op["skipCas"] = True
        if op["op"] in ("edit", "multi_edit"):
            op["matchMode"] = match_mode

    tx_args = {
        "project": args.get("project", ""),
        "taskId": args.get("taskId"),
        "dryRun": bool(args.get("dryRun", False)),
        "autoRebase": bool(args.get("autoRebase", True)),
        "verifySyntax": args.get("verifySyntax"),
        "idempotencyKey": args.get("idempotencyKey"),
        "ops": ops,
    }
    res = exec_fs_tx_apply(tx_args, ctx)
    if res.get("ok"):
        res["patchOps"] = len(ops)
    return res


# ── Atomic Multi-File Transaction Engine + Crash-Safe WAL Journal ────────────


def _tx_journal_dir(board: Any) -> Path | None:
    if board is None or not getattr(board, "dir", None):
        return None
    d = Path(board.dir) / "mcp-tx-journal"
    d.mkdir(parents=True, exist_ok=True)
    return d


def exec_fs_tx_apply(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Execute 1..32 cross-file mutations atomically with WAL crash recovery."""
    fs = _fs()
    ops = args.get("ops")
    if not isinstance(ops, list) or not ops or len(ops) > 32:
        return {"ok": False, "error": "ops 必须为 1..32 项数组"}

    dry_run = bool(args.get("dryRun", False))
    auto_rebase = bool(args.get("autoRebase", True))
    verify_syntax = args.get("verifySyntax")
    task_id = int(args.get("taskId") or 0)
    proj_arg = args.get("project", "")
    has_tree_mutation = False

    # Phase 1: Validate permissions, path safety, and single worktree root
    resolved_ops: list[dict[str, Any]] = []
    lock_paths: list[Path] = []
    root_norm = ""
    proj_key = ""
    isolation_mode = "direct"

    for idx, raw_op in enumerate(ops, start=1):
        if not isinstance(raw_op, dict):
            return {"ok": False, "error": f"第 {idx} 项 op 必须是对象"}
        kind = str(raw_op.get("op") or "").strip().lower()
        if kind not in ("edit", "multi_edit", "write", "delete", "move", "mkdir"):
            return {"ok": False, "error": f"第 {idx} 项 op 类型不支持: {kind}"}

        if kind == "move":
            has_tree_mutation = True
            from_arg, ep1, ce1 = mcp_tool_ergonomics.resolve_project_path_arg(str(raw_op.get("fromPath") or ""), str(proj_arg or ""), ctx)
            if ce1:
                return {"ok": False, "error": ce1}
            to_arg, ep2, ce2 = mcp_tool_ergonomics.resolve_project_path_arg(str(raw_op.get("toPath") or ""), str(ep1 or proj_arg or ""), ctx)
            if ce2:
                return {"ok": False, "error": ce2}
            p1, e1 = fs._resolve_project(ctx, ep1 or proj_arg, write=True, tool="fs_tx_apply", rel_path=from_arg, task_id=task_id)
            if e1 or p1 is None:
                return {"ok": False, "error": e1}
            p2, e2 = fs._resolve_project(ctx, ep2 or proj_arg, write=True, tool="fs_tx_apply", rel_path=to_arg, task_id=task_id)
            if e2 or p2 is None:
                return {"ok": False, "error": e2}
            if os.path.normcase(str(Path(p1["root"]).resolve())) != os.path.normcase(str(Path(p2["root"]).resolve())):
                return {"ok": False, "error": f"第 {idx} 项 move 跨工作树，拒绝执行"}
            src, src_rel, se = fs._resolve_safe_path(p1["root"], mcp_tool_ergonomics.normalize_rel_path_for_root(p1["root"], from_arg), allow_root=False)
            dst, dst_rel, de = fs._resolve_safe_path(p1["root"], mcp_tool_ergonomics.normalize_rel_path_for_root(p1["root"], to_arg), allow_root=False)
            if se or src is None:
                return {"ok": False, "error": se}
            if de or dst is None:
                return {"ok": False, "error": de}
            r_cur = os.path.normcase(str(Path(p1["root"]).resolve()))
            if root_norm and root_norm != r_cur:
                return {"ok": False, "error": "事务中所有操作必须属于同一个项目工作树"}
            root_norm = r_cur
            proj_key = p1["key"]
            isolation_mode = p1.get("isolationMode", "direct")
            lock_paths.extend([src, dst])
            resolved_ops.append({**raw_op, "op": kind, "src": src, "srcRel": src_rel, "dst": dst, "dstRel": dst_rel})
            continue

        if kind in ("write", "delete", "mkdir"):
            has_tree_mutation = True
        rel_arg, eff_op_proj, ce_op = mcp_tool_ergonomics.resolve_project_path_arg(str(raw_op.get("path") or ""), str(proj_arg or ""), ctx)
        if ce_op:
            return {"ok": False, "error": ce_op}
        proj, err = fs._resolve_project(ctx, eff_op_proj or proj_arg, write=True, tool="fs_tx_apply", rel_path=rel_arg, task_id=task_id)
        if err or proj is None:
            return {"ok": False, "error": err}
        target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], rel_arg), allow_root=False)
        if path_err or target is None:
            return {"ok": False, "error": path_err}
        r_cur = os.path.normcase(str(Path(proj["root"]).resolve()))
        if root_norm and root_norm != r_cur:
            return {"ok": False, "error": "事务中所有操作必须属于同一个项目工作树"}
        root_norm = r_cur
        proj_key = proj["key"]
        isolation_mode = proj.get("isolationMode", "direct")
        lock_paths.append(target)
        resolved_ops.append({**raw_op, "op": kind, "target": target, "rel": rel_posix})

    tx_id = f"tx_{int(time.time() * 1000)}_{secrets.token_hex(4)}"
    jdir = _tx_journal_dir(getattr(ctx, "board", None))
    jpath = (jdir / f"{tx_id}.json") if jdir is not None else None

    # Phase 2: Acquire all file locks deterministically and stage in memory
    staged: list[dict[str, Any]] = []
    results_meta: list[dict[str, Any]] = []

    with mcp_fs_cache.serialize_file_mutation(*lock_paths):
        # Track virtual in-tx file bytes for sequential operations on same path
        virtual_state: dict[str, bytes | None] = {}

        def _read_cur(p: Path) -> tuple[bool, bytes]:
            pk = mcp_fs_cache._norm_path_key(p)
            if pk in virtual_state:
                v = virtual_state[pk]
                return (v is not None), (v or b"")
            if p.exists() and p.is_file():
                return True, p.read_bytes()
            return False, b""

        for idx, op in enumerate(resolved_ops, start=1):
            kind = op["op"]
            if kind == "mkdir":
                t: Path = op["target"]
                if t.exists() and t.is_file():
                    return {"ok": False, "error": f"第 {idx} 项 mkdir 同名文件已存在: {op['rel']}"}
                staged.append({"op": "mkdir", "target": str(t), "rel": op["rel"], "existed": t.is_dir()})
                results_meta.append({"op": "mkdir", "path": op["rel"], "created": not t.is_dir()})
                continue

            if kind == "move":
                src: Path = op["src"]
                dst: Path = op["dst"]
                s_ex, s_bytes = _read_cur(src)
                if not s_ex:
                    return {"ok": False, "error": f"第 {idx} 项 move 源文件不存在: {op['srcRel']}"}
                d_ex, d_bytes = _read_cur(dst)
                if d_ex and not bool(op.get("overwrite", False)):
                    return {"ok": False, "error": f"第 {idx} 项 move 目标已存在: {op['dstRel']}"}
                virtual_state[mcp_fs_cache._norm_path_key(src)] = None
                virtual_state[mcp_fs_cache._norm_path_key(dst)] = s_bytes
                staged.append({
                    "op": "move",
                    "src": str(src),
                    "dst": str(dst),
                    "srcRel": op["srcRel"],
                    "dstRel": op["dstRel"],
                    "srcBackupB64": base64.b64encode(s_bytes).decode("ascii"),
                    "dstExisted": d_ex,
                    "dstBackupB64": base64.b64encode(d_bytes).decode("ascii") if d_ex else "",
                })
                results_meta.append({"op": "move", "fromPath": op["srcRel"], "toPath": op["dstRel"]})
                continue

            t = op["target"]
            rel = op["rel"]
            existed, cur_bytes = _read_cur(t)
            cur_sha = _sha256_bytes(cur_bytes) if existed else ""
            exp_sha = str(op.get("expectedSha256") or "").strip().lower()
            skip_cas = bool(op.get("skipCas", False))

            if kind == "delete":
                if not existed:
                    return {"ok": False, "error": f"第 {idx} 项 delete 文件不存在: {rel}"}
                if exp_sha and exp_sha != cur_sha:
                    return {"ok": False, "error": f"第 {idx} 项 delete sha256 不匹配", "currentSha256": cur_sha}
                virtual_state[mcp_fs_cache._norm_path_key(t)] = None
                staged.append({
                    "op": "delete",
                    "target": str(t),
                    "rel": rel,
                    "existed": True,
                    "backupB64": base64.b64encode(cur_bytes).decode("ascii"),
                })
                results_meta.append({"op": "delete", "path": rel, "deleted": True})
                continue

            if kind == "write":
                content = op.get("content")
                if not isinstance(content, str):
                    return {"ok": False, "error": f"第 {idx} 项 write content 必须是字符串"}
                new_bytes = content.encode("utf-8")
                if len(new_bytes) > fs.MAX_WRITE_BYTES:
                    return {"ok": False, "error": f"第 {idx} 项 write 超过 512KB 上限"}
                if bool(op.get("createOnly", False)) and existed:
                    return {"ok": False, "error": f"第 {idx} 项 write 文件已存在且 createOnly=true: {rel}"}
                if not skip_cas:
                    if not exp_sha:
                        return {"ok": False, "error": f"第 {idx} 项 write 缺少 expectedSha256"}
                    if exp_sha == "absent" and existed:
                        return {"ok": False, "error": f"第 {idx} 项 write 文件已存在: {rel}", "currentSha256": cur_sha}
                    if exp_sha != "absent" and (not existed or exp_sha != cur_sha):
                        return {"ok": False, "error": f"第 {idx} 项 write sha256 冲突: {rel}", "currentSha256": cur_sha}
                new_sha = _sha256_bytes(new_bytes)
                lf_before_w = cur_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n") if existed else None
                lf_after_w = content.replace("\r\n", "\n")
                syn_ok, syn_err, _ = mcp_tool_ergonomics.check_write_syntax_gate(
                    rel, lf_before_w, lf_after_w, op.get("verifySyntax", verify_syntax)
                )
                if not syn_ok:
                    return {"ok": False, "error": f"第 {idx} 项 write 语法校验未通过: {syn_err.get('message')}", "syntaxError": syn_err}
                virtual_state[mcp_fs_cache._norm_path_key(t)] = new_bytes
                staged.append({
                    "op": "write",
                    "target": str(t),
                    "rel": rel,
                    "existed": existed,
                    "backupB64": base64.b64encode(cur_bytes).decode("ascii") if existed else "",
                    "newBytes": new_bytes,
                    "newSha": new_sha,
                    "lfText": lf_after_w,
                })
                results_meta.append({"op": "write", "path": rel, "sha256": new_sha, "bytes": len(new_bytes), "created": not existed})
                continue

            # edit or multi_edit
            if not existed:
                return {"ok": False, "error": f"第 {idx} 项 {kind} 文件不存在: {rel}"}
            try:
                cur_text = cur_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                return {"ok": False, "error": f"第 {idx} 项读取 UTF-8 失败: {exc}"}
            edits_list = op.get("edits") if kind == "multi_edit" else [
                {
                    "target": op.get("target"),
                    "replacement": op.get("replacement"),
                    "replaceAll": bool(op.get("replaceAll", False)),
                    **({"nearLine": op["nearLine"]} if "nearLine" in op else {}),
                    **({"occurrence": op["occurrence"]} if "occurrence" in op else {}),
                }
            ]
            if not isinstance(edits_list, list) or not edits_list:
                return {"ok": False, "error": f"第 {idx} 项 edits 不能为空"}
            match_mode = str(op.get("matchMode") or "exact")
            use_crlf = "\r\n" in cur_text
            lf_before = cur_text.replace("\r\n", "\n")

            rebased_meta: dict[str, Any] = {}
            if not skip_cas:
                if not exp_sha:
                    return {"ok": False, "error": f"第 {idx} 项 {kind} 缺少 expectedSha256"}
                if exp_sha != cur_sha:
                    if auto_rebase:
                        rb_ok, rb_lf, replaced, rb_info = try_auto_rebase_edit(
                            t, exp_sha, lf_before, cur_sha, edits_list, match_mode, rel
                        )
                        if not rb_ok:
                            return {"ok": False, "error": f"第 {idx} 项 {kind} CAS 冲突且无法自动 Rebase: {rb_info.get('reason')}", **rb_info}
                        lf_after = rb_lf
                        rebased_meta = rb_info
                    else:
                        return {"ok": False, "error": f"第 {idx} 项 {kind} sha256 冲突: {rel}", "currentSha256": cur_sha}
                else:
                    lf_after, replaced, apply_err, diag = mcp_tool_ergonomics.apply_smart_edits_v2(
                        lf_before, edits_list, match_mode=match_mode
                    )
                    if apply_err:
                        return {"ok": False, "error": f"第 {idx} 项 {kind} 失败: {apply_err}", **diag}
            else:
                lf_after, replaced, apply_err, diag = mcp_tool_ergonomics.apply_smart_edits_v2(
                    lf_before, edits_list, match_mode=match_mode
                )
                if apply_err:
                    return {"ok": False, "error": f"第 {idx} 项 {kind} 失败: {apply_err}", **diag}

            syn_ok, syn_err, _ = mcp_tool_ergonomics.check_write_syntax_gate(
                rel, lf_before, lf_after, op.get("verifySyntax", verify_syntax)
            )
            if not syn_ok:
                return {"ok": False, "error": f"第 {idx} 项 {kind} 语法校验未通过: {syn_err.get('message')}", "syntaxError": syn_err}

            final_text = lf_after.replace("\n", "\r\n") if use_crlf else lf_after
            final_bytes = final_text.encode("utf-8")
            if len(final_bytes) > fs.MAX_WRITE_BYTES:
                return {"ok": False, "error": f"第 {idx} 项修改后超过 512KB 上限"}
            new_sha = _sha256_bytes(final_bytes)
            virtual_state[mcp_fs_cache._norm_path_key(t)] = final_bytes
            staged.append({
                "op": kind,
                "target": str(t),
                "rel": rel,
                "existed": True,
                "backupB64": base64.b64encode(cur_bytes).decode("ascii"),
                "newBytes": final_bytes,
                "newSha": new_sha,
                "lfText": lf_after,
                "lfBefore": lf_before,
            })
            item_res: dict[str, Any] = {
                "op": kind,
                "path": rel,
                "replacements": replaced,
                "bytes": len(final_bytes),
                "sha256": new_sha,
                **rebased_meta,
            }
            if dry_run:
                item_res["diff"] = fs._compact_diff(lf_before, lf_after, rel, max_chars=2000)
            results_meta.append(item_res)

        if dry_run:
            fs._step(ctx, "tx_dry_run", "多文件事务预演", target=proj_key, detail=f"ops={len(staged)}")
            return {
                "ok": True,
                "dryRun": True,
                "project": proj_key,
                "isolationMode": isolation_mode,
                "opsApplied": len(staged),
                "results": results_meta,
            }

        # Phase 3: Write WAL journal (preparing)
        wal_records = [
            {k: v for k, v in st.items() if k not in ("newBytes", "lfText", "lfBefore")}
            for st in staged
        ]
        if jpath is not None:
            wal_payload = json.dumps({
                "txId": tx_id,
                "project": proj_key,
                "status": "preparing",
                "createdAt": time.time(),
                "records": wal_records,
            }, ensure_ascii=False).encode("utf-8")
            fs._atomic_write_bytes(jpath, wal_payload)

        # Phase 4: Apply atomically; rollback on any failure
        applied_count = 0
        try:
            for st in staged:
                kind = st["op"]
                if kind == "mkdir":
                    Path(st["target"]).mkdir(parents=True, exist_ok=True)
                elif kind == "move":
                    src_p = Path(st["src"])
                    dst_p = Path(st["dst"])
                    dst_p.parent.mkdir(parents=True, exist_ok=True)
                    src_p.replace(dst_p)
                    mcp_fs_cache.FILE_CACHE.invalidate(src_p)
                    mcp_fs_cache.FILE_CACHE.invalidate(dst_p)
                elif kind == "delete":
                    tp = Path(st["target"])
                    if tp.exists():
                        tp.unlink()
                    mcp_fs_cache.FILE_CACHE.invalidate(tp)
                else:
                    tp = Path(st["target"])
                    tp.parent.mkdir(parents=True, exist_ok=True)
                    fs._atomic_write_bytes(tp, st["newBytes"])
                    mcp_fs_cache.FILE_CACHE.invalidate(tp)
                    mcp_fs_cache.VERSION_RING.record(tp, st["newSha"], st["lfText"])
                applied_count += 1
        except Exception as exc:
            _rollback_wal_records(wal_records[:applied_count])
            if jpath is not None:
                try:
                    fs._atomic_write_bytes(
                        jpath,
                        json.dumps({"txId": tx_id, "status": "rolled_back", "error": str(exc)}, ensure_ascii=False).encode("utf-8"),
                    )
                except Exception:
                    pass
            fs._audit(ctx, "fs_tx_apply", proj_key, f"{len(staged)} ops", "write", False, f"rolled_back: {exc}")
            return {"ok": False, "error": f"事务写入失败并已自动回滚: {exc}", "txId": tx_id, "rolledBack": True}

        # Phase 5: Mark WAL committed (remove heavy backup payloads)
        if jpath is not None:
            try:
                fs._atomic_write_bytes(
                    jpath,
                    json.dumps({
                        "txId": tx_id,
                        "project": proj_key,
                        "status": "committed",
                        "committedAt": time.time(),
                        "ops": len(staged),
                    }, ensure_ascii=False).encode("utf-8"),
                )
            except Exception:
                pass

    if has_tree_mutation and root_norm:
        mcp_fast_search.DIR_TREE_CACHE.invalidate(root_norm)
    fs._step(ctx, "tx_commit", "多文件原子事务提交", target=proj_key, detail=f"txId={tx_id} ops={len(staged)}")
    fs._audit(ctx, "fs_tx_apply", proj_key, f"{len(staged)} ops", "write", True, tx_id)
    return {
        "ok": True,
        "txId": tx_id,
        "project": proj_key,
        "isolationMode": isolation_mode,
        "opsApplied": len(staged),
        "results": results_meta,
    }


def _rollback_wal_records(records: list[dict[str, Any]]) -> None:
    fs = _fs()
    for rec in reversed(records):
        kind = rec.get("op")
        try:
            if kind == "mkdir":
                if not rec.get("existed"):
                    p = Path(rec["target"])
                    if p.is_dir() and not any(p.iterdir()):
                        p.rmdir()
            elif kind == "move":
                src_p = Path(rec["src"])
                dst_p = Path(rec["dst"])
                src_p.parent.mkdir(parents=True, exist_ok=True)
                if rec.get("srcBackupB64"):
                    fs._atomic_write_bytes(src_p, base64.b64decode(rec["srcBackupB64"]))
                if rec.get("dstExisted") and rec.get("dstBackupB64"):
                    fs._atomic_write_bytes(dst_p, base64.b64decode(rec["dstBackupB64"]))
                elif dst_p.exists():
                    dst_p.unlink()
                mcp_fs_cache.FILE_CACHE.invalidate(src_p)
                mcp_fs_cache.FILE_CACHE.invalidate(dst_p)
            else:
                tp = Path(rec["target"])
                if rec.get("existed") and rec.get("backupB64"):
                    tp.parent.mkdir(parents=True, exist_ok=True)
                    fs._atomic_write_bytes(tp, base64.b64decode(rec["backupB64"]))
                elif not rec.get("existed") and tp.exists():
                    tp.unlink()
                mcp_fs_cache.FILE_CACHE.invalidate(tp)
        except Exception:
            pass


def recover_incomplete_transactions(board: Any) -> dict[str, Any]:
    """Scan WAL journal on boot and safely roll back any `preparing` transactions."""
    jdir = _tx_journal_dir(board)
    if jdir is None or not jdir.is_dir():
        return {"rolledBack": 0, "txIds": []}
    fs = _fs()
    rolled: list[str] = []
    now = time.time()
    for jp in sorted(jdir.glob("tx_*.json")):
        try:
            data = json.loads(jp.read_text(encoding="utf-8"))
        except Exception:
            continue
        status = str(data.get("status") or "")
        if status == "preparing":
            recs = data.get("records") if isinstance(data.get("records"), list) else []
            _rollback_wal_records(recs)
            tx_id = str(data.get("txId") or jp.stem)
            rolled.append(tx_id)
            try:
                fs._atomic_write_bytes(
                    jp,
                    json.dumps({
                        "txId": tx_id,
                        "status": "rolled_back_on_boot",
                        "recoveredAt": now,
                    }, ensure_ascii=False).encode("utf-8"),
                )
            except Exception:
                pass
        elif status in ("committed", "rolled_back", "rolled_back_on_boot"):
            ts = float(data.get("committedAt") or data.get("recoveredAt") or 0.0)
            if ts and now - ts > 86400.0:
                try:
                    jp.unlink()
                except OSError:
                    pass
    return {"rolledBack": len(rolled), "txIds": rolled}


# ── Resumable Large-File & Binary Streaming IO ───────────────────────────────


def _streams_dir(board: Any) -> Path | None:
    if board is None or not getattr(board, "dir", None):
        return None
    d = Path(board.dir) / "mcp-streams"
    d.mkdir(parents=True, exist_ok=True)
    return d


def exec_fs_stream_read(args: dict[str, Any], ctx) -> dict[str, Any]:
    fs = _fs()
    rel_arg, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(
        str(args.get("path") or ""), str(args.get("project") or ""), ctx
    )
    if conflict_err:
        return {"ok": False, "error": conflict_err}
    proj, err = fs._resolve_project(
        ctx, eff_proj, write=False, tool="fs_stream_read",
        rel_path=rel_arg, task_id=int(args.get("taskId") or 0),
    )
    if err or proj is None:
        return {"ok": False, "error": err}
    rel_norm = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], rel_arg)
    target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], rel_norm, allow_root=False)
    if path_err or target is None:
        return {"ok": False, "error": path_err}
    if not target.exists() or not target.is_file():
        return {"ok": False, "error": f"文件不存在: {rel_posix}"}

    byte_offset = max(0, int(args.get("byteOffset") or 0))
    chunk_bytes = max(1024, min(int(args.get("chunkBytes") or DEFAULT_STREAM_CHUNK), MAX_STREAM_CHUNK))
    encoding = str(args.get("encoding") or "base64").strip().lower()
    if encoding not in ("base64", "gzip_base64", "zstd_base64", "utf-8"):
        return {"ok": False, "error": f"不支持的流式编码: {encoding}"}
    include_file_hash = bool(args.get("includeFileHash", False))

    try:
        st = target.stat()
        total_bytes = st.st_size
        if total_bytes > MAX_STREAM_BYTES:
            return {"ok": False, "error": f"文件超过流式读取上限 ({MAX_STREAM_BYTES // (1024 * 1024)} MiB)"}
        if byte_offset > total_bytes:
            return {"ok": False, "error": f"byteOffset ({byte_offset}) 超出文件大小 ({total_bytes})"}
        with target.open("rb") as fh:
            fh.seek(byte_offset)
            chunk = fh.read(chunk_bytes)
    except OSError as exc:
        return {"ok": False, "error": f"流式读取失败: {exc}"}

    next_offset = byte_offset + len(chunk)
    eof = next_offset >= total_bytes
    chunk_sha = _sha256_bytes(chunk)

    if encoding == "gzip_base64":
        encoded = base64.b64encode(gzip.compress(chunk, compresslevel=1)).decode("ascii")
    elif encoding == "zstd_base64":
        try:
            import zstandard as _zstd  # type: ignore
            encoded = base64.b64encode(_zstd.ZstdCompressor(level=3).compress(chunk)).decode("ascii")
        except Exception:
            encoded = base64.b64encode(gzip.compress(chunk, compresslevel=1)).decode("ascii")
            encoding = "gzip_base64"
    elif encoding == "utf-8":
        encoded = chunk.decode("utf-8", errors="replace")
    else:
        encoded = base64.b64encode(chunk).decode("ascii")

    res: dict[str, Any] = {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix,
        "byteOffset": byte_offset,
        "bytesRead": len(chunk),
        "nextOffset": next_offset,
        "totalBytes": total_bytes,
        "mtimeNs": st.st_mtime_ns,
        "eof": eof,
        "encoding": encoding,
        "chunkSha256": chunk_sha,
        "data": encoded,
    }
    if include_file_hash:
        res["fileSha256"] = _sha256_file(target)
    fs._step(ctx, "fs_stream", "流式读取分片", target=rel_posix, detail=f"offset={byte_offset} len={len(chunk)} eof={eof}")
    fs._audit(ctx, "fs_stream_read", proj["key"], rel_posix, "read", True)
    return res


def _decode_stream_chunk(data: str, encoding: str) -> bytes:
    enc = str(encoding or "base64").strip().lower()
    if enc == "base64":
        return base64.b64decode(data.encode("ascii"))
    if enc == "gzip_base64":
        return gzip.decompress(base64.b64decode(data.encode("ascii")))
    if enc == "zstd_base64":
        import zstandard as _zstd  # type: ignore
        return _zstd.ZstdDecompressor().decompress(base64.b64decode(data.encode("ascii")), max_output_size=MAX_STREAM_CHUNK * 2)
    if enc == "utf-8":
        return data.encode("utf-8")
    raise ValueError(f"不支持的流式编码: {encoding}")


def _stream_meta_paths(sdir: Path, upload_id: str) -> tuple[Path, Path]:
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", upload_id)[:64]
    return sdir / f"{safe_id}.meta.json", sdir / f"{safe_id}.part"


def _merge_ranges(ranges: list[list[int]]) -> list[list[int]]:
    if not ranges:
        return []
    sr = sorted((int(a), int(b)) for a, b in ranges if b > a)
    merged: list[list[int]] = [[sr[0][0], sr[0][1]]]
    for a, b in sr[1:]:
        if a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def _contiguous_end(ranges: list[list[int]]) -> int:
    if not ranges or ranges[0][0] != 0:
        return 0
    return ranges[0][1]


def exec_fs_stream_write(args: dict[str, Any], ctx) -> dict[str, Any]:
    fs = _fs()
    sdir = _streams_dir(getattr(ctx, "board", None))
    if sdir is None:
        return {"ok": False, "error": "流式写入需要活跃的 Gateway Board 状态目录"}

    action = str(args.get("action") or "").strip().lower()
    if action not in ("begin", "chunk", "commit", "status", "abort", "put"):
        return {"ok": False, "error": f"不支持的流式动作: {action}"}

    task_id = int(args.get("taskId") or 0)

    if action == "put":
        rel_arg, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(
            str(args.get("path") or ""), str(args.get("project") or ""), ctx
        )
        if conflict_err:
            return {"ok": False, "error": conflict_err}
        proj, err = fs._resolve_project(ctx, eff_proj, write=True, tool="fs_stream_write", rel_path=rel_arg, task_id=task_id)
        if err or proj is None:
            return {"ok": False, "error": err}
        rel_norm = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], rel_arg)
        target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], rel_norm, allow_root=False)
        if path_err or target is None:
            return {"ok": False, "error": path_err}
        raw_data = args.get("data")
        if not isinstance(raw_data, str):
            return {"ok": False, "error": "put 需要字符串 data"}
        encoding = str(args.get("encoding") or "base64").strip().lower()
        try:
            payload = _decode_stream_chunk(raw_data, encoding)
        except Exception as exc:
            return {"ok": False, "error": f"解码数据失败: {exc}"}
        if len(payload) > 2 * 1024 * 1024:
            return {"ok": False, "error": "单次 put 上限为 2 MiB（大文件请用 begin/chunk/commit 或 fs_transfer）"}
        final_sha = _sha256_bytes(payload)
        exp_final = str(args.get("expectedFinalSha256") or "").strip().lower()
        if exp_final and exp_final != final_sha:
            return {"ok": False, "error": f"expectedFinalSha256 不匹配: 期望 {exp_final}, 实际 {final_sha}"}
        exp_cas = str(args.get("expectedSha256") or "").strip().lower()
        with mcp_fs_cache.serialize_file_mutation(target):
            if exp_cas:
                if exp_cas == "absent" and target.exists():
                    return {"ok": False, "error": "目标文件已存在（期望 absent）"}
                if exp_cas != "absent":
                    if not target.exists():
                        return {"ok": False, "error": "目标文件不存在"}
                    cur_sha = _sha256_file(target)
                    if cur_sha != exp_cas:
                        return {"ok": False, "error": f"目标文件 CAS 冲突: 当前 {cur_sha}", "currentSha256": cur_sha}
            target.parent.mkdir(parents=True, exist_ok=True)
            fs._atomic_write_bytes(target, payload)
            mcp_fs_cache.FILE_CACHE.invalidate(target)
        mcp_fast_search.DIR_TREE_CACHE.invalidate(proj["root"])
        fs._step(ctx, "fs_stream", "单次流式写入 (put)", target=rel_posix, detail=f"bytes={len(payload)} sha={final_sha[:12]}")
        fs._audit(ctx, "fs_stream_write", proj["key"], rel_posix, "write", True, f"put bytes={len(payload)}")
        return {
            "ok": True,
            "project": proj["key"],
            "path": rel_posix,
            "bytes": len(payload),
            "sha256": final_sha,
            "isolationMode": proj.get("isolationMode", "direct"),
        }

    if action == "begin":
        rel_arg, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(
            str(args.get("path") or ""), str(args.get("project") or ""), ctx
        )
        if conflict_err:
            return {"ok": False, "error": conflict_err}
        proj, err = fs._resolve_project(ctx, eff_proj, write=True, tool="fs_stream_write", rel_path=rel_arg, task_id=task_id)
        if err or proj is None:
            return {"ok": False, "error": err}
        rel_norm = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], rel_arg)
        target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], rel_norm, allow_root=False)
        if path_err or target is None:
            return {"ok": False, "error": path_err}
        total_bytes = int(args.get("totalBytes") or 0)
        if total_bytes < 0 or total_bytes > MAX_STREAM_BYTES:
            return {"ok": False, "error": f"totalBytes 必须在 0..{MAX_STREAM_BYTES} 之间"}
        exp_sha = str(args.get("expectedSha256") or "").strip().lower()
        if exp_sha:
            with mcp_fs_cache.serialize_file_mutation(target):
                ok_v, ver_err, cur_sha, _ = mcp_fs_cache.read_and_verify_cas(target, exp_sha) if target.exists() and target.stat().st_size <= mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES else (True, "", "", b"")
                if exp_sha == "absent" and target.exists():
                    return {"ok": False, "error": "文件已存在且 expectedSha256='absent'"}
                if exp_sha != "absent" and target.exists() and target.stat().st_size > mcp_fs_cache.MAX_CACHE_SINGLE_FILE_BYTES:
                    cur_sha = _sha256_file(target)
                    ok_v = cur_sha == exp_sha
                    ver_err = f"文件 sha256 不匹配 (当前={cur_sha})" if not ok_v else ""
                if not ok_v:
                    return {"ok": False, "error": ver_err, "currentSha256": cur_sha}

        upload_id = f"up_{int(time.time() * 1000)}_{secrets.token_hex(6)}"
        mpath, ppath = _stream_meta_paths(sdir, upload_id)
        ppath.write_bytes(b"")
        meta = {
            "uploadId": upload_id,
            "project": proj["key"],
            "root": proj["root"],
            "path": rel_posix,
            "target": str(target),
            "expectedSha256": exp_sha,
            "expectedFinalSha256": str(args.get("expectedFinalSha256") or "").strip().lower(),
            "totalBytes": total_bytes,
            "ranges": [],
            "actor": str(getattr(ctx, "agent", "") or ""),
            "createdAt": time.time(),
            "updatedAt": time.time(),
        }
        fs._atomic_write_bytes(mpath, json.dumps(meta, ensure_ascii=False).encode("utf-8"))
        fs._step(ctx, "fs_stream", "初始化流式写入", target=rel_posix, detail=f"uploadId={upload_id}")
        return {
            "ok": True,
            "uploadId": upload_id,
            "project": proj["key"],
            "path": rel_posix,
            "recommendedChunkBytes": DEFAULT_STREAM_CHUNK,
            "maxChunkBytes": MAX_STREAM_CHUNK,
        }

    upload_id = str(args.get("uploadId") or "").strip()
    if not upload_id:
        return {"ok": False, "error": "uploadId 不能为空"}
    mpath, ppath = _stream_meta_paths(sdir, upload_id)
    if not mpath.is_file():
        return {"ok": False, "error": f"流式上传会话不存在或已过期: {upload_id}"}
    try:
        meta = json.loads(mpath.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "error": "流式上传元数据损坏"}

    if action == "status":
        ranges = _merge_ranges(meta.get("ranges") or [])
        return {
            "ok": True,
            "uploadId": upload_id,
            "project": meta["project"],
            "path": meta["path"],
            "totalBytes": meta.get("totalBytes", 0),
            "receivedRanges": ranges,
            "resumeOffset": _contiguous_end(ranges),
        }

    if action == "abort":
        for p in (ppath, mpath):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass
        return {"ok": True, "uploadId": upload_id, "aborted": True}

    if action == "chunk":
        offset = max(0, int(args.get("offset") or 0))
        raw_data = args.get("data")
        if not isinstance(raw_data, str):
            return {"ok": False, "error": "chunk 需要字符串 data"}
        encoding = str(args.get("encoding") or "base64")
        try:
            chunk = _decode_stream_chunk(raw_data, encoding)
        except Exception as exc:
            return {"ok": False, "error": f"解码分片失败: {exc}"}
        if len(chunk) > MAX_STREAM_CHUNK:
            return {"ok": False, "error": f"单分片超过上限 ({MAX_STREAM_CHUNK} bytes)"}
        if offset + len(chunk) > MAX_STREAM_BYTES:
            return {"ok": False, "error": "写入偏移超出 256 MiB 上限"}
        exp_chunk_sha = str(args.get("chunkSha256") or "").strip().lower()
        actual_chunk_sha = _sha256_bytes(chunk)
        if exp_chunk_sha and exp_chunk_sha != actual_chunk_sha:
            return {"ok": False, "error": f"chunkSha256 校验失败: 期望 {exp_chunk_sha}, 实际 {actual_chunk_sha}"}

        with mcp_fs_cache.serialize_file_mutation(ppath):
            with ppath.open("r+b" if ppath.exists() else "w+b") as fh:
                fh.seek(offset)
                fh.write(chunk)
                fh.flush()
            ranges = _merge_ranges((meta.get("ranges") or []) + [[offset, offset + len(chunk)]])
            meta["ranges"] = ranges
            meta["updatedAt"] = time.time()
            fs._atomic_write_bytes(mpath, json.dumps(meta, ensure_ascii=False).encode("utf-8"))

        return {
            "ok": True,
            "uploadId": upload_id,
            "offset": offset,
            "bytesWritten": len(chunk),
            "chunkSha256": actual_chunk_sha,
            "resumeOffset": _contiguous_end(ranges),
            "receivedRanges": ranges,
        }

    # action == "commit"
    target = Path(meta["target"])
    rel_posix = meta["path"]
    proj_key = meta["project"]
    # Re-verify write permission & claim
    proj, err = fs._resolve_project(ctx, proj_key, write=True, tool="fs_stream_write", rel_path=rel_posix, task_id=task_id)
    if err or proj is None:
        return {"ok": False, "error": err}

    if not ppath.is_file():
        return {"ok": False, "error": "流式临时分片文件缺失"}
    part_size = ppath.stat().st_size
    declared_total = int(meta.get("totalBytes") or 0)
    if declared_total > 0 and part_size != declared_total:
        return {"ok": False, "error": f"分片总大小不匹配: 期望 {declared_total}, 实际 {part_size}"}
    final_sha = _sha256_file(ppath)
    exp_final_sha = str(args.get("expectedFinalSha256") or meta.get("expectedFinalSha256") or "").strip().lower()
    if exp_final_sha and exp_final_sha != final_sha:
        return {"ok": False, "error": f"最终文件 sha256 校验失败: 期望 {exp_final_sha}, 实际 {final_sha}"}

    with mcp_fs_cache.serialize_file_mutation(target):
        exp_cas = str(args.get("expectedSha256") or meta.get("expectedSha256") or "").strip().lower()
        if exp_cas:
            if exp_cas == "absent" and target.exists():
                return {"ok": False, "error": "目标文件已存在（期望 absent）"}
            if exp_cas != "absent":
                if not target.exists():
                    return {"ok": False, "error": "目标文件不存在"}
                cur_sha = _sha256_file(target)
                if cur_sha != exp_cas:
                    return {"ok": False, "error": f"目标文件 CAS 冲突: 当前 {cur_sha}", "currentSha256": cur_sha}

        target.parent.mkdir(parents=True, exist_ok=True)
        # Always stage into target.parent before os.replace so cross-volume moves remain atomic on Windows
        fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".streamtmp", dir=str(target.parent))
        try:
            with os.fdopen(fd, "wb") as dst_fh, ppath.open("rb") as src_fh:
                shutil.copyfileobj(src_fh, dst_fh, 1024 * 1024)
                dst_fh.flush()
                os.fsync(dst_fh.fileno())
            os.replace(tmp_name, target)
            tmp_name = ""
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
        mcp_fs_cache.FILE_CACHE.invalidate(target)
        mcp_fast_search.DIR_TREE_CACHE.invalidate(meta.get("root") or "")

    for p in (ppath, mpath):
        try:
            if p.exists():
                p.unlink()
        except OSError:
            pass

    fs._step(ctx, "fs_stream", "提交流式写入", target=rel_posix, detail=f"bytes={part_size} sha={final_sha[:12]}")
    fs._audit(ctx, "fs_stream_write", proj_key, rel_posix, "write", True, f"bytes={part_size}")
    return {
        "ok": True,
        "project": proj_key,
        "path": rel_posix,
        "bytes": part_size,
        "sha256": final_sha,
        "isolationMode": proj.get("isolationMode", "direct"),
    }


def reconcile_stale_streams(board: Any, *, max_age_sec: float = 7200.0) -> dict[str, Any]:
    sdir = _streams_dir(board)
    if sdir is None or not sdir.is_dir():
        return {"cleaned": 0}
    now = time.time()
    cleaned = 0
    for mp in sdir.glob("up_*.meta.json"):
        try:
            data = json.loads(mp.read_text(encoding="utf-8"))
            upd = float(data.get("updatedAt") or data.get("createdAt") or 0.0)
            if now - upd > max_age_sec:
                uid = str(data.get("uploadId") or mp.stem.replace(".meta", ""))
                _, pp = _stream_meta_paths(sdir, uid)
                if pp.exists():
                    pp.unlink()
                mp.unlink()
                cleaned += 1
        except Exception:
            pass
    return {"cleaned": cleaned}


# ── Ergonomic v2 Edit, Write & Tree-Invalidating Mutation Wrappers ───────────


def _exec_edit_common(args: dict[str, Any], ctx, *, tool_name: str, edits: list[dict[str, Any]], is_multi: bool) -> dict[str, Any]:
    fs = _fs()
    rel_arg, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(
        str(args.get("path") or ""), str(args.get("project") or ""), ctx
    )
    if conflict_err:
        return {"ok": False, "error": conflict_err}
    task_id = int(args.get("taskId") or 0)
    proj, err = fs._resolve_project(ctx, eff_proj, write=True, tool=tool_name, rel_path=rel_arg, task_id=task_id)
    if err or proj is None:
        return {"ok": False, "error": err}

    rel_norm = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], rel_arg)
    target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], rel_norm, allow_root=False)
    if path_err or target is None:
        fs._audit(ctx, tool_name, proj["key"], rel_arg, "write", False, path_err)
        return {"ok": False, "error": path_err}
    if not target.exists() or not target.is_file():
        msg = f"文件不存在: {rel_posix}"
        fs._audit(ctx, tool_name, proj["key"], rel_posix, "write", False, msg)
        out_nf: dict[str, Any] = {"ok": False, "error": msg}
        if proj.get("isolationMode") == "worktree" and proj.get("mainRoot"):
            main_cand = Path(str(proj["mainRoot"])) / rel_posix
            if main_cand.is_file():
                out_nf["existsInMain"] = True
                out_nf["hint"] = "该文件存在于主仓但当前任务 worktree 中尚未包含，可传 workspace='main' 或先同步工作树。"
        return out_nf

    expected_sha = str(args.get("expectedSha256") or "").strip().lower()
    match_mode = str(args.get("matchMode") or "exact")
    dry_run = bool(args.get("dryRun", False))
    auto_rebase = bool(args.get("autoRebase", True))
    verify_syntax = args.get("verifySyntax")

    t_write = time.perf_counter()
    rebased_meta: dict[str, Any] = {}
    with fs._serialize_file_mutation(target):
        ok_ver, ver_err, cur_sha, raw_bytes = mcp_fs_cache.read_and_verify_cas(target, expected_sha)
        if not ok_ver:
            if auto_rebase and cur_sha and raw_bytes:
                try:
                    cur_text = raw_bytes.decode("utf-8")
                except Exception as exc:
                    return {"ok": False, "error": f"读取 UTF-8 文本失败: {exc}", "currentSha256": cur_sha}
                use_crlf = "\r\n" in cur_text
                lf_before = cur_text.replace("\r\n", "\n")
                rb_ok, lf_after, replaced, rb_info = try_auto_rebase_edit(
                    target, expected_sha, lf_before, cur_sha, edits, match_mode, rel_posix
                )
                if not rb_ok:
                    fs._step(ctx, "cas_verify", "自动 Rebase 冲突", target=rel_posix, status="err", detail=str(rb_info.get("reason") or ver_err))
                    fs._audit(ctx, tool_name, proj["key"], rel_posix, "write", False, ver_err)
                    return {"ok": False, "error": ver_err, **rb_info}
                rebased_meta = rb_info
            else:
                fs._step(ctx, "cas_verify", "乐观锁 sha256 校验失败", target=rel_posix, status="err", detail=ver_err)
                fs._audit(ctx, tool_name, proj["key"], rel_posix, "write", False, ver_err)
                res_err: dict[str, Any] = {"ok": False, "error": ver_err}
                if cur_sha:
                    res_err["currentSha256"] = cur_sha
                return res_err
        else:
            fs._step(ctx, "cas_verify", "乐观锁 sha256 校验通过", target=rel_posix, status="ok", detail=expected_sha[:12])
            try:
                raw_text = raw_bytes.decode("utf-8")
            except Exception as exc:
                msg = f"读取 UTF-8 文本失败: {exc}"
                fs._audit(ctx, tool_name, proj["key"], rel_posix, "write", False, msg)
                return {"ok": False, "error": msg}

            use_crlf = "\r\n" in raw_text
            lf_before = raw_text.replace("\r\n", "\n")
            lf_after, replaced, apply_err, diag = mcp_tool_ergonomics.apply_smart_edits_v2(
                lf_before, edits, match_mode=match_mode
            )
            if apply_err:
                fs._step(ctx, "apply_write", "局部替换失败", target=rel_posix, status="err", detail=apply_err)
                fs._audit(ctx, tool_name, proj["key"], rel_posix, "write", False, apply_err)
                err_out: dict[str, Any] = {"ok": False, "error": apply_err}
                if cur_sha:
                    err_out["currentSha256"] = cur_sha
                if diag:
                    err_out.update(diag)
                return err_out

        syn_ok, syn_err, syn_warn = mcp_tool_ergonomics.check_write_syntax_gate(
            rel_posix, lf_before, lf_after, verify_syntax
        )
        if not syn_ok and syn_err is not None:
            msg = f"语法校验未通过（已阻止落盘，请修复后重试或传 verifySyntax=false）: {syn_err.get('message')} (line {syn_err.get('line')})"
            fs._step(ctx, "syntax_gate", "落盘前语法拦截", target=rel_posix, status="err", detail=msg)
            fs._audit(ctx, tool_name, proj["key"], rel_posix, "write", False, msg)
            return {"ok": False, "error": msg, "syntaxError": syn_err, "currentSha256": cur_sha}

        final_text = lf_after.replace("\n", "\r\n") if use_crlf else lf_after
        final_bytes = final_text.encode("utf-8")
        if len(final_bytes) > fs.MAX_WRITE_BYTES:
            return {"ok": False, "error": "修改后文件超过 512KB 上限"}

        new_sha = _sha256_bytes(final_bytes)
        if not dry_run:
            fs._atomic_write_bytes(target, final_bytes)
            mcp_fs_cache.FILE_CACHE.invalidate(target)
            mcp_fs_cache.VERSION_RING.record(target, cur_sha or expected_sha, lf_before)
            mcp_fs_cache.VERSION_RING.record(target, new_sha, lf_after)

    diff_preview = fs._build_diff_preview(lf_before, lf_after)
    res_payload: dict[str, Any] = {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix,
        "replacements": replaced,
        "bytes": len(final_bytes),
        "sha256": new_sha,
        "isolationMode": proj.get("isolationMode", "direct"),
        "impactLevel": proj.get("impactLevel", "low"),
        "diff": fs._compact_diff(lf_before, lf_after, rel_posix),
        "diffPreview": diff_preview,
        **rebased_meta,
    }
    if is_multi:
        res_payload["editsApplied"] = len(edits)
    if syn_warn is not None:
        res_payload["syntaxWarning"] = syn_warn
    elif verify_syntax is True and mcp_tool_ergonomics.validate_syntax_text(rel_posix, lf_after).get("skipped"):
        res_payload["syntaxCheck"] = "skipped"
    if dry_run:
        res_payload["dryRun"] = True
        fs._step(ctx, "apply_write", "预演编辑 (dryRun)", target=rel_posix, detail=f"replaced={replaced}")
        return res_payload

    fs._step(
        ctx, "apply_write", "原子落盘编辑", target=rel_posix,
        duration_ms=(time.perf_counter() - t_write) * 1000.0,
        detail=f"replaced={replaced} bytes={len(final_bytes)} sha={new_sha[:12]}",
    )
    fs._audit(ctx, tool_name, proj["key"], rel_posix, "write", True, f"replaced {replaced} block(s)")
    return res_payload


def exec_fs_edit_v2(args: dict[str, Any], ctx) -> dict[str, Any]:
    old_str = args.get("target")
    new_str = args.get("replacement")
    match_mode = str(args.get("matchMode") or "exact")
    if match_mode != "line_range" and (not isinstance(old_str, str) or not old_str):
        return {"ok": False, "error": "target 必须是非空字符串"}
    if not isinstance(new_str, str):
        return {"ok": False, "error": "replacement 必须是字符串"}
    edit_item: dict[str, Any] = {
        "target": old_str,
        "replacement": new_str,
        "replaceAll": bool(args.get("replaceAll", False)),
    }
    for opt_k in ("startLine", "endLine", "nearLine", "occurrence"):
        if opt_k in args:
            edit_item[opt_k] = args.get(opt_k)
    return _exec_edit_common(args, ctx, tool_name="fs_edit", edits=[edit_item], is_multi=False)


def exec_fs_multi_edit_v2(args: dict[str, Any], ctx) -> dict[str, Any]:
    edits = args.get("edits")
    if not isinstance(edits, list) or not edits or len(edits) > 30:
        return {"ok": False, "error": "edits 必须为 1..30 项数组"}
    return _exec_edit_common(args, ctx, tool_name="fs_multi_edit", edits=edits, is_multi=True)


def exec_fs_write_v2(args: dict[str, Any], ctx) -> dict[str, Any]:
    fs = _fs()
    rel_arg, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(
        str(args.get("path") or ""), str(args.get("project") or ""), ctx
    )
    if conflict_err:
        return {"ok": False, "error": conflict_err}
    task_id = int(args.get("taskId") or 0)
    proj, err = fs._resolve_project(ctx, eff_proj, write=True, tool="fs_write", rel_path=rel_arg, task_id=task_id)
    if err or proj is None:
        return {"ok": False, "error": err}

    rel_norm = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], rel_arg)
    target, rel_posix, path_err = fs._resolve_safe_path(proj["root"], rel_norm, allow_root=False)
    if path_err or target is None:
        fs._audit(ctx, "fs_write", proj["key"], rel_arg, "write", False, path_err)
        return {"ok": False, "error": path_err}

    content = args.get("content")
    if not isinstance(content, str):
        return {"ok": False, "error": "content 必须是字符串"}
    raw = content.encode("utf-8")
    if len(raw) > fs.MAX_WRITE_BYTES:
        return {"ok": False, "error": "写入内容超过 512KB 上限"}

    create_only = bool(args.get("createOnly", False))
    dry_run = bool(args.get("dryRun", False))
    expected_sha = str(args.get("expectedSha256") or "").strip().lower()
    verify_syntax = args.get("verifySyntax")
    t_write = time.perf_counter()
    with fs._serialize_file_mutation(target):
        existed = target.exists()
        if create_only and existed:
            msg = f"文件已存在且 createOnly=true: {rel_posix}"
            fs._audit(ctx, "fs_write", proj["key"], rel_posix, "write", False, msg)
            return {"ok": False, "error": msg}

        ok_ver, ver_err, cur_sha, old_bytes = mcp_fs_cache.read_and_verify_cas(target, expected_sha)
        if not ok_ver:
            fs._step(ctx, "cas_verify", "乐观锁 sha256 校验失败", target=rel_posix, status="err", detail=ver_err)
            fs._audit(ctx, "fs_write", proj["key"], rel_posix, "write", False, ver_err)
            res_err: dict[str, Any] = {"ok": False, "error": ver_err}
            if cur_sha:
                res_err["currentSha256"] = cur_sha
            return res_err
        fs._step(ctx, "cas_verify", "前置条件校验通过", target=rel_posix, status="ok", detail=expected_sha[:12])

        lf_before = old_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n") if (existed and old_bytes) else None
        lf_after = content.replace("\r\n", "\n")
        syn_ok, syn_err, syn_warn = mcp_tool_ergonomics.check_write_syntax_gate(
            rel_posix, lf_before, lf_after, verify_syntax
        )
        if not syn_ok and syn_err is not None:
            msg = f"语法校验未通过（已阻止落盘）: {syn_err.get('message')} (line {syn_err.get('line')})"
            fs._step(ctx, "syntax_gate", "落盘前语法拦截", target=rel_posix, status="err", detail=msg)
            fs._audit(ctx, "fs_write", proj["key"], rel_posix, "write", False, msg)
            err_res: dict[str, Any] = {"ok": False, "error": msg, "syntaxError": syn_err}
            if cur_sha:
                err_res["currentSha256"] = cur_sha
            return err_res

        new_sha = _sha256_bytes(raw)
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            fs._atomic_write_bytes(target, raw)
            mcp_fs_cache.FILE_CACHE.invalidate(target)
            mcp_fs_cache.VERSION_RING.record(target, new_sha, lf_after)
            if not existed:
                mcp_fast_search.DIR_TREE_CACHE.invalidate(proj["root"])
            elif hasattr(mcp_fast_search.DIR_TREE_CACHE, "notify_write"):
                mcp_fast_search.DIR_TREE_CACHE.notify_write(proj["root"])

    out: dict[str, Any] = {
        "ok": True,
        "project": proj["key"],
        "path": rel_posix,
        "created": not existed,
        "bytes": len(raw),
        "sha256": new_sha,
        "isolationMode": proj.get("isolationMode", "direct"),
        "impactLevel": proj.get("impactLevel", "low"),
    }
    if syn_warn is not None:
        out["syntaxWarning"] = syn_warn
    elif verify_syntax is True and mcp_tool_ergonomics.validate_syntax_text(rel_posix, lf_after).get("skipped"):
        out["syntaxCheck"] = "skipped"
    if dry_run:
        out["dryRun"] = True
        return out
    action_detail = "overwritten" if existed else "created"
    fs._step(ctx, "apply_write", f"原子写入文件 ({action_detail})", target=rel_posix, duration_ms=(time.perf_counter() - t_write) * 1000.0, detail=f"bytes={len(raw)} sha={new_sha[:12]}")
    fs._audit(ctx, "fs_write", proj["key"], rel_posix, "write", True, action_detail)
    return out


def _invalidate_tree_for_ctx(args: dict[str, Any], ctx, rel_hint: str = "") -> None:
    try:
        fs = _fs()
        proj, _ = fs._resolve_project(ctx, args.get("project", ""), write=False, tool="fs_tree", rel_path=rel_hint, task_id=int(args.get("taskId") or 0))
        if proj and proj.get("root"):
            mcp_fast_search.DIR_TREE_CACHE.invalidate(proj["root"])
    except Exception:
        pass


def exec_fs_move_v2(args: dict[str, Any], ctx) -> dict[str, Any]:
    norm_args = dict(args)
    proj_arg = str(args.get("project") or "")
    fp, ep1, ce1 = mcp_tool_ergonomics.resolve_project_path_arg(str(args.get("fromPath") or ""), proj_arg, ctx)
    if ce1:
        return {"ok": False, "error": ce1}
    tp, ep2, ce2 = mcp_tool_ergonomics.resolve_project_path_arg(str(args.get("toPath") or ""), ep1 or proj_arg, ctx)
    if ce2:
        return {"ok": False, "error": ce2}
    norm_args["fromPath"] = fp
    norm_args["toPath"] = tp
    if ep2 or ep1:
        norm_args["project"] = ep2 or ep1
    res = _fs().exec_fs_move(norm_args, ctx)
    if res.get("ok"):
        _invalidate_tree_for_ctx(norm_args, ctx, str(norm_args.get("toPath") or ""))
    return res


def exec_fs_mkdir_v2(args: dict[str, Any], ctx) -> dict[str, Any]:
    norm_args = dict(args)
    p, ep, ce = mcp_tool_ergonomics.resolve_project_path_arg(str(args.get("path") or ""), str(args.get("project") or ""), ctx)
    if ce:
        return {"ok": False, "error": ce}
    norm_args["path"] = p
    if ep:
        norm_args["project"] = ep
    res = _fs().exec_fs_mkdir(norm_args, ctx)
    if res.get("ok"):
        _invalidate_tree_for_ctx(norm_args, ctx, str(norm_args.get("path") or ""))
    return res


def exec_fs_delete_v2(args: dict[str, Any], ctx) -> dict[str, Any]:
    norm_args = dict(args)
    p, ep, ce = mcp_tool_ergonomics.resolve_project_path_arg(str(args.get("path") or ""), str(args.get("project") or ""), ctx)
    if ce:
        return {"ok": False, "error": ce}
    norm_args["path"] = p
    if ep:
        norm_args["project"] = ep
    res = _fs().exec_fs_delete(norm_args, ctx)
    if res.get("ok"):
        _invalidate_tree_for_ctx(norm_args, ctx, str(norm_args.get("path") or ""))
    return res
