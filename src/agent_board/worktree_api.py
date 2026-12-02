from __future__ import annotations

import os
import threading
from pathlib import Path

from . import mcp_fs, worktree_mgr
from .api import _json

_INTEGRATE_LOCK = threading.Lock()


def dispatch(method, route, payload, auth, is_local, board):
    if method != "POST" or not is_local or auth.get("role") != "operator":
        return _json(403, {"ok": False, "error": "管理 Worktree 需要本机 operator 权限"})
    actor = str(payload.get("agent") or payload.get("actor") or "operator")
    tid_raw = payload.get("taskId") or payload.get("id")
    tid = int(tid_raw) if str(tid_raw or "").isdigit() else 0

    def resolve_path():
        value = str(payload.get("path") or payload.get("worktree") or "").strip()
        if not value and tid > 0:
            row, _, _ = board.storage.get_task_full(tid)
            value = str((row or {}).get("worktree") or "").strip()
        return value

    if route.endswith("/create"):
        if tid <= 0 and not str(payload.get("name") or "").strip():
            return _json(400, {"ok": False, "error": "缺少 taskId 或 worktree name"})
        res = worktree_mgr.ensure_worktree(
            board.repo_root, tid or str(payload.get("name") or "custom"),
            name=str(payload.get("name") or ""), branch=str(payload.get("branch") or ""),
            base_ref=str(payload.get("baseRef") or "HEAD"), setup_hook=str(payload.get("setupHook") or ""),
        )
        if res.get("ok") and tid > 0:
            board.set_task_worktree(tid, str(res["path"]), actor=actor,
                                    note=f"已分配独立 Worktree: {res.get('name')} ({res.get('branch')})")
        if res.get("ok"):
            mcp_fs.invalidate_worktree_cache(board.repo_root)
        return _json(200 if res.get("ok") else 400, res)

    if route.endswith("/adopt"):
        path = str(payload.get("path") or "").strip()
        if tid <= 0 or not path:
            return _json(400, {"ok": False, "error": "adopt 需要 taskId 与 path"})
        items = worktree_mgr.list_worktrees(board.repo_root, include_stats=False)
        match = next((w for w in items if not w.get("isMain") and os.path.normcase(str(Path(w["path"]).resolve())) == os.path.normcase(str(Path(path).resolve()))), None)
        if not match:
            return _json(400, {"ok": False, "error": f"未找到已注册的 Worktree: {path}"})
        res = board.set_task_worktree(tid, match["path"], actor=actor, note=f"已收编外部 Worktree: {match['name']}")
        return _json(200 if res.get("ok") else 400, {**res, "worktreeItem": match})

    path = resolve_path()
    if not path:
        return _json(400, {"ok": False, "error": "缺少 worktree path 或未绑定 worktree 的 taskId"})
    if route.endswith("/integrate"):
        dry_run = bool(payload.get("dryRun"))
        with _INTEGRATE_LOCK:
            res = worktree_mgr.integrate_worktree(board.repo_root, path,
                mode=str(payload.get("mode") or "auto"), base_ref=str(payload.get("baseRef") or ""),
                cleanup=bool(payload.get("cleanup")), dry_run=dry_run)
            if res.get("ok") and not dry_run and tid > 0:
                note = f"已集成 Worktree 改动 ({res.get('strategy') or res.get('mode') or 'auto'})" + (" 并清理 Worktree" if res.get("cleanedUp") else "")
                if res.get("cleanedUp"):
                    board.set_task_worktree(tid, "", actor=actor, note=note)
                else:
                    board.say(tid, actor, note)
            if res.get("ok"):
                mcp_fs.invalidate_worktree_cache(board.repo_root)
        return _json(200 if res.get("ok") else (409 if res.get("conflict") else 400), res)

    res = worktree_mgr.remove_worktree(board.repo_root, path,
        force=bool(payload.get("force")), delete_branch=bool(payload.get("deleteBranch", True)))
    if res.get("ok"):
        mcp_fs.invalidate_worktree_cache(board.repo_root)
        if tid > 0:
            board.set_task_worktree(tid, "", actor=actor, note=f"已清理 Worktree: {path}")
    return _json(200 if res.get("ok") else 400, res)
