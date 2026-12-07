"""Delegated context API routes, single-RTT bootstrap endpoint, and cached brand assets."""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from . import context_index_store, harness_indexer, http_fast, repo_context, session_discovery

_ASSET_LOCK = threading.Lock()
_ASSET_CACHE: dict[str, tuple[int, bytes, str]] = {}


def serve_brand_asset(
    route: str,
    headers_in: Any,
    brand_dir: Path,
    brand_assets: dict[str, tuple[str, str]],
    json_fn,
) -> tuple[int, dict[str, str], bytes]:
    filename, content_type = brand_assets[route]
    fpath = brand_dir / filename
    try:
        mtime_ns = fpath.stat().st_mtime_ns
    except OSError:
        return json_fn(404, {"ok": False, "error": "unknown board asset"})
    with _ASSET_LOCK:
        hit = _ASSET_CACHE.get(route)
    if hit and hit[0] == mtime_ns:
        asset, etag = hit[1], hit[2]
    else:
        try:
            asset = fpath.read_bytes()
        except OSError:
            return json_fn(404, {"ok": False, "error": "unknown board asset"})
        etag = http_fast.make_weak_etag(asset)
        with _ASSET_LOCK:
            _ASSET_CACHE[route] = (mtime_ns, asset, etag)
    accept_enc = headers_in.get("Accept-Encoding") if headers_in is not None else ""
    return http_fast.respond_with_etag(
        headers_in,
        200,
        {
            "Content-Type": content_type,
            "Content-Length": str(len(asset)),
            "Cache-Control": "public, max-age=3600",
            "ETag": etag,
        },
        asset,
        accept_encoding=str(accept_enc or ""),
    )


def build_bootstrap_payload(
    board: Any,
    auth: dict[str, Any],
    query: dict[str, list[str]],
    *,
    viewer_configured: bool = False,
) -> dict[str, Any]:
    """Single-RTT cockpit bootstrap combining cockpit delta, session, tasksPage, and selectedDetail."""
    since_raw = (query.get("since_rev", [""])[0] or "").strip()
    try:
        since_rev = int(since_raw) if since_raw else 0
    except (TypeError, ValueError):
        since_rev = 0
    light = str(query.get("light", ["0"])[0]).lower() in ("1", "true")

    # 先做微秒级零子进程快速收敛（消费后台 watcher 快照 + 内存到期判定），避免 unchanged 掩盖刚完成的任务
    with board.lock:
        if board._reap_locked(allow_sync_probe=False):
            board._save(event_type="reap", actor="board", payload={"autoHealed": True})
        cur_rev = int(getattr(board, "revision", 0) or 0)

    if light and since_rev > 0 and since_rev == cur_rev:
        return {
            "ok": True,
            "unchanged": True,
            "revision": cur_rev,
            "cockpit": {
                "ok": True,
                "unchanged": True,
                "revision": cur_rev,
                "asOf": time.strftime("%Y-%m-%d %H:%M:%S"),
            },
        }

    role = auth.get("role") if auth.get("role") in ("viewer", "operator") else ""
    session_data = {
        "ok": True,
        "role": role,
        "canWrite": role == "operator",
        "canRead": role in ("viewer", "operator"),
        "viewerConfigured": bool(viewer_configured),
    }

    def _qint(name: str, default: int) -> int:
        try:
            return int(query.get(name, [default])[0])
        except (TypeError, ValueError):
            return default

    project_role = auth.get("role") == "project"
    project_filter = str(auth.get("project") or "") if project_role else query.get("project", [""])[0]
    inc = str(query.get("includeClosed", ["1"])[0]).lower() not in ("0", "false", "no")
    tasks_page = board.query_tasks(
        status=query.get("status", [""])[0],
        project=project_filter,
        harness=query.get("harness", [""])[0],
        client=query.get("client", [""])[0],
        mode=query.get("mode", [""])[0],
        q=query.get("q", [""])[0],
        sort=query.get("sort", ["updated_desc"])[0],
        page=max(1, _qint("page", 1)),
        page_size=max(1, min(100, _qint("pageSize", 20))),
        include_closed=inc,
    )
    if project_role:
        tasks_page = dict(tasks_page)
        tasks_page.pop("facets", None)
        tasks_page.pop("counts", None)

    # query_tasks 内部也可能触发同步 reap（单测/无 watcher 时），统一用最新 revision 决定是否跳过 cockpit
    cur_rev = int(getattr(board, "revision", cur_rev) or cur_rev)
    if since_rev > 0 and since_rev == cur_rev:
        cockpit_data: dict[str, Any] = {
            "ok": True,
            "unchanged": True,
            "revision": cur_rev,
            "asOf": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
    else:
        cockpit_data = board.cockpit()
        cur_rev = int(getattr(board, "revision", cur_rev) or cur_rev)

    tid_raw = str(query.get("taskId", [""])[0] or "").strip()
    if not tid_raw and (tasks_page.get("items") or []):
        tid_raw = str((tasks_page["items"][0] or {}).get("id") or "")
    selected_detail = None
    if tid_raw:
        try:
            res_d = board.task_detail(tid_raw)
            if isinstance(res_d, dict) and res_d.get("ok"):
                selected_detail = res_d
        except Exception:
            selected_detail = None

    return {
        "ok": True,
        "revision": cur_rev,
        "cockpit": cockpit_data,
        "session": session_data,
        "tasksPage": tasks_page,
        "selectedDetail": selected_detail,
    }


def dispatch_context_get(
    route: str,
    query: dict[str, list[str]],
    auth: dict[str, Any],
    is_local: bool,
    board: Any,
    json_fn,
):
    if route == "/_board/api/context/index":
        if not is_local or auth.get("role") != "operator":
            return json_fn(403, {"ok": False, "error": "查看全机 Harness 索引需要本机 operator 权限"})
        refresh = str(query.get("refresh", ["0"])[0]).lower() in ("1", "true")
        repo_root = getattr(board, "repo_root", None) or getattr(getattr(board, "runner", None), "repo_root", "")
        report = harness_indexer.build_index_report(board.storage, repo_root, force_refresh=refresh)
        try:
            stats = context_index_store.discovered_stats(board.storage)
            report["scanRoots"] = context_index_store.list_scan_roots(board.storage)
            report["persistentIndex"] = {
                "engine": "sqlite-wal-fts5",
                "totalSessions": int(stats.get("total") or 0),
                "queryPath": "discovered_sessions updated_ts/harness/fts5 indexes + mtime-size file scan cache",
            }
            by_h = stats.get("byHarness") or {}
            report["totalSessions"] = max(int(report.get("totalSessions") or 0), int(stats.get("total") or 0))
            for client in report.get("clients") or []:
                st = by_h.get(str(client.get("id") or "")) or {}
                if int(st.get("count") or 0) > int(client.get("indexedCount") or 0):
                    client["indexedCount"] = int(st.get("count") or 0)
                    client["withMessagesCount"] = int(st.get("withMessages") or 0)
        except Exception:
            report.setdefault("scanRoots", [])
        return json_fn(200, report)

    if route == "/_board/api/context/full":
        if not is_local or auth.get("role") != "operator":
            return json_fn(403, {"ok": False, "error": "读取全量上下文需要本机 operator 权限"})
        skey = str(query.get("sourceKey", [""])[0] or "").strip()
        if not skey:
            return json_fn(400, {"ok": False, "error": "缺少 sourceKey"})
        full_flag = str(query.get("full", ["1"])[0]).lower() not in ("0", "false")
        res = harness_indexer.read_full_context(board.storage, skey, full=full_flag)
        return json_fn(200 if res.get("ok") else 404, res)

    if route == "/_board/api/context/pack":
        st, res = repo_context.handle_context_pack_request(board, auth, query)
        return json_fn(st, res)

    return None


def dispatch_context_post(
    route: str,
    payload: dict[str, Any],
    auth: dict[str, Any],
    is_local: bool,
    board: Any,
    json_fn,
):
    if route == "/_board/api/context/scan-root":
        if not is_local or auth.get("role") != "operator":
            return json_fn(403, {"ok": False, "error": "管理上下文扫描目录需要本机 operator 权限"})
        action = str(payload.get("action") or "add").strip().lower()
        repo_root = getattr(board, "repo_root", None) or getattr(getattr(board, "runner", None), "repo_root", "")
        if action in ("remove", "delete"):
            removed = context_index_store.delete_scan_root(board.storage, str(payload.get("id") or payload.get("rootPath") or ""))
            if not removed:
                return json_fn(404, {"ok": False, "error": "扫描目录不存在"})
            deleted = context_index_store.delete_discovered_by_scan_root(board.storage, str(removed.get("id") or ""))
            session_discovery.invalidate_sources_cache(board.storage, str(repo_root or ""))
            return json_fn(200, {
                "ok": True, "removed": removed, "deletedIndexRows": deleted,
                "scanRoots": context_index_store.list_scan_roots(board.storage),
            })
        if action not in ("add", "upsert"):
            return json_fn(400, {"ok": False, "error": "action 必须是 add 或 remove"})
        path, error = context_index_store.validate_scan_root_path(str(payload.get("rootPath") or payload.get("path") or ""), repo_root)
        if error or path is None:
            return json_fn(400, {"ok": False, "error": error or "扫描目录无效"})
        harness = str(payload.get("harness") or "auto").strip().lower() or "auto"
        if harness not in ("auto", "codex", "claude", "claude-code", "antigravity", "agy", "custom", "generic", "jsonl"):
            return json_fn(400, {"ok": False, "error": "harness 仅支持 auto/codex/claude/antigravity/agy/custom"})
        row = context_index_store.upsert_scan_root(
            board.storage, path, harness=harness, label=str(payload.get("label") or "")[:120],
            created_by=str(payload.get("actor") or ""),
        )
        scan = session_discovery.scan_custom_root_now(board.storage, row, repo_root=str(repo_root or ""))
        return json_fn(200, {
            "ok": True, "root": row, "scan": scan,
            "scanCount": int(scan.get("count") or 0), "scanError": str(scan.get("error") or ""),
            "scanRoots": context_index_store.list_scan_roots(board.storage),
            "message": "扫描目录已登记并即时写入索引",
        })
    return None
