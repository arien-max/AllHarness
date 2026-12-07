"""Official MCP auto-configuration, pull-based inbox, and read-only GUI activity bridge.

Design boundary:
- Never touches private IPC pipes, signed extension stores, or credential vaults.
- Only writes to officially documented MCP JSON config files on explicit local
  operator action, creating a `.allharness.bak` backup and merging only the
  `allharness` entry.
- GUI session/activity observation is strictly read-only (`os.stat` + SQLite
  `?mode=ro` with `immutable=1` fallback).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

from . import client_family, client_launcher, security

COMPANION_CLI_MAP: dict[str, str] = {
    "antigravity": "agy",
    "workbuddy": "codebuddy",
    "cursor": "cursor-agent",
    "trae": "traecli",
    "devin": "devin",
}

_ACTIVITY_TTL_SEC = 5.0
_ACTIVITY_LOCK = threading.Lock()
_ACTIVITY_CACHE: dict[tuple[str, frozenset[str]], tuple[float, dict[str, dict[str, Any]]]] = {}


def _home_dir(home_override: Path | str | None = None) -> Path:
    return Path(home_override) if home_override else Path.home()


def _appdata_dir(home_override: Path | str | None = None) -> Path:
    from . import platform_compat
    return platform_compat.user_config_dirs(Path(home_override) if home_override else None)[0]


def _build_entry_http_typed(url: str, token: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"type": "http", "url": url}
    if token:
        entry["headers"] = {"Authorization": f"Bearer {token}"}
    return entry


def _build_entry_url(url: str, token: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"url": url}
    if token:
        entry["headers"] = {"Authorization": f"Bearer {token}"}
    return entry


def _build_entry_server_url(url: str, token: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"serverUrl": url}
    if token:
        entry["headers"] = {"Authorization": f"Bearer {token}"}
    return entry


def _build_entry_http_url(url: str, token: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"httpUrl": url}
    if token:
        entry["headers"] = {"Authorization": f"Bearer {token}"}
    return entry


CLIENT_MCP_TARGETS: dict[str, dict[str, Any]] = {
    "workbuddy": {
        "id": "workbuddy",
        "label": "WorkBuddy",
        "pathFn": lambda home: _home_dir(home) / ".workbuddy" / "mcp.json",
        "rootKey": "mcpServers",
        "serverKey": "allharness",
        "transportStyle": "http-typed",
        "entryFn": _build_entry_http_typed,
        "writable": True,
        "skillTarget": ".workbuddy/skills/allharness-gateway/SKILL.md",
        "complianceNote": "使用官方 ~/.workbuddy/mcp.json (type: http) 与只读 workbuddy.db 监听，不触碰私有 wbipc。",
    },
    "antigravity": {
        "id": "antigravity",
        "label": "Antigravity",
        "pathFn": lambda home: _home_dir(home) / ".gemini" / "config" / "mcp_config.json",
        "rootKey": "mcpServers",
        "serverKey": "allharness",
        "transportStyle": "streamable-url",
        "entryFn": _build_entry_url,
        "writable": True,
        "skillTarget": "AGENTS.md / GEMINI.md",
        "complianceNote": "遵循 Google Antigravity 官方 mcp_config.json (url) 与扩展规范，仅合并 allharness 键。",
    },
    "cursor": {
        "id": "cursor",
        "label": "Cursor",
        "pathFn": lambda home: _home_dir(home) / ".cursor" / "mcp.json",
        "rootKey": "mcpServers",
        "serverKey": "allharness",
        "transportStyle": "url",
        "entryFn": _build_entry_url,
        "writable": True,
        "skillTarget": ".cursor/rules/allharness-gateway.mdc",
        "complianceNote": "使用官方 ~/.cursor/mcp.json 标准配置。",
    },
    "windsurf": {
        "id": "windsurf",
        "label": "Windsurf",
        "pathFn": lambda home: _home_dir(home) / ".codeium" / "windsurf" / "mcp_config.json",
        "rootKey": "mcpServers",
        "serverKey": "allharness",
        "transportStyle": "serverUrl",
        "entryFn": _build_entry_server_url,
        "writable": True,
        "skillTarget": ".windsurfrules",
        "complianceNote": "使用官方 ~/.codeium/windsurf/mcp_config.json 标准配置。",
    },
    "gemini-cli": {
        "id": "gemini-cli",
        "label": "Gemini CLI",
        "pathFn": lambda home: _home_dir(home) / ".gemini" / "settings.json",
        "rootKey": "mcpServers",
        "serverKey": "allharness",
        "transportStyle": "httpUrl",
        "entryFn": _build_entry_http_url,
        "writable": True,
        "skillTarget": "GEMINI.md",
        "complianceNote": "使用官方 ~/.gemini/settings.json (httpUrl) 标准配置。",
    },
    "codebuddy": {
        "id": "codebuddy",
        "label": "CodeBuddy",
        "pathFn": lambda home: _home_dir(home) / ".codebuddy" / "mcp.json",
        "rootKey": "mcpServers",
        "serverKey": "allharness",
        "transportStyle": "http-typed",
        "entryFn": _build_entry_http_typed,
        "writable": True,
        "skillTarget": ".codebuddy/skills/allharness-gateway/SKILL.md",
        "complianceNote": "使用官方 ~/.codebuddy/mcp.json 标准配置。",
    },
    "devin": {
        "id": "devin",
        "label": "Devin",
        "pathFn": lambda home: _appdata_dir(home) / "Devin" / "config.json",
        "rootKey": "mcpServers",
        "serverKey": "allharness",
        "transportStyle": "acp+workspace-mcp",
        "entryFn": _build_entry_url,
        "writable": False,
        "skillTarget": "DEVIN.md / .devin/skills/allharness-gateway/SKILL.md",
        "complianceNote": "遵循 Devin 官方边界：不改写全局 config.json/凭据，通过原生 ACP (devin acp) 与项目 .mcp.json 接入，sessions.db 仅只读监听。",
    },
    "trae": {
        "id": "trae",
        "label": "Trae",
        "pathFn": lambda home: _appdata_dir(home) / "Trae" / "User" / "mcp.json",
        "rootKey": "mcpServers",
        "serverKey": "allharness",
        "transportStyle": "url",
        "entryFn": _build_entry_url,
        "writable": False,
        "skillTarget": "AGENTS.md",
        "complianceNote": "保持只读观测与配置片段引导，不改写桌面端内部配置。",
    },
}

GUI_OVERVIEW_ORDER = (
    "workbuddy",
    "antigravity",
    "devin",
    "cursor",
    "windsurf",
    "codebuddy",
    "trae",
)


def _norm_client_id(raw: str) -> str:
    key = str(raw or "").strip().lower()
    if key in CLIENT_MCP_TARGETS:
        return key
    fam = client_family.client_family(key)
    return fam if fam in CLIENT_MCP_TARGETS else key


def _read_json_safe(path: Path) -> tuple[dict[str, Any] | None, str]:
    if not path.is_file():
        return {}, ""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, f"读取失败: {exc}"
    if not raw.strip():
        return {}, ""
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        return None, f"JSON 解析失败: {exc}"
    if not isinstance(parsed, dict):
        return None, "配置文件根节点必须是 JSON 对象"
    return parsed, ""


def inspect_client_mcp(
    client_id: str,
    *,
    expected_url: str = "",
    home_override: Path | str | None = None,
) -> dict[str, Any]:
    """Inspect official MCP config status for a client without exposing any secrets."""
    cid = _norm_client_id(client_id)
    spec = CLIENT_MCP_TARGETS.get(cid)
    if not spec:
        return {"client": cid, "label": client_id, "exists": False, "writable": False, "configured": False}

    path: Path = spec["pathFn"](home_override)
    data, parse_err = _read_json_safe(path)
    root_key = spec["rootKey"]
    srv_key = spec["serverKey"]
    configured = False
    configured_url = ""
    server_count = 0

    if isinstance(data, dict):
        servers = data.get(root_key)
        if isinstance(servers, dict):
            server_count = len(servers)
            entry = servers.get(srv_key)
            if isinstance(entry, dict):
                configured = True
                configured_url = str(
                    entry.get("url") or entry.get("serverUrl") or entry.get("httpUrl") or ""
                ).strip()

    exp_clean = str(expected_url or "").strip().split("?", 1)[0].rstrip("/")
    cfg_clean = configured_url.split("?", 1)[0].rstrip("/")
    url_matches = bool(configured and exp_clean and cfg_clean == exp_clean)

    out: dict[str, Any] = {
        "client": cid,
        "label": spec["label"],
        "path": str(path),
        "exists": path.is_file(),
        "writable": bool(spec.get("writable")),
        "configured": configured,
        "configuredUrl": configured_url,
        "urlMatches": url_matches,
        "serverCount": server_count,
        "transportStyle": spec["transportStyle"],
        "skillTarget": spec["skillTarget"],
        "complianceNote": spec["complianceNote"],
        "companionCli": COMPANION_CLI_MAP.get(cid, ""),
    }
    if parse_err:
        out["parseError"] = parse_err
    return out


def configure_client_mcp(
    client_id: str,
    *,
    url: str,
    token: str = "",
    home_override: Path | str | None = None,
) -> dict[str, Any]:
    """Safely merge only `mcpServers.allharness` into an officially supported client config."""
    cid = _norm_client_id(client_id)
    spec = CLIENT_MCP_TARGETS.get(cid)
    if not spec:
        return {"ok": False, "error": f"不支持的客户端: {client_id}"}
    if not spec.get("writable"):
        return {"ok": False, "error": f"{spec['label']} 为只读合规模式，不支持直接写入全局配置；请使用页面片段或原生 ACP"}

    clean_url = str(url or "").strip()
    if not (clean_url.startswith("http://") or clean_url.startswith("https://")):
        return {"ok": False, "error": "MCP URL 必须以 http:// 或 https:// 开头"}

    path: Path = spec["pathFn"](home_override)
    data, parse_err = _read_json_safe(path)
    if data is None:
        return {"ok": False, "error": f"现有配置无法解析，已拒绝覆盖（{parse_err}）"}

    backup_path = ""
    if path.is_file() and path.stat().st_size > 0:
        bak = path.with_name(path.name + ".allharness.bak")
        try:
            security.write_private_text(bak, path.read_text(encoding="utf-8"), encoding="utf-8")
            backup_path = str(bak)
        except OSError as exc:
            return {"ok": False, "error": f"创建备份失败: {exc}"}

    root_key = spec["rootKey"]
    srv_key = spec["serverKey"]
    servers = data.get(root_key)
    if servers is None:
        servers = {}
        data[root_key] = servers
    elif not isinstance(servers, dict):
        return {"ok": False, "error": f"配置文件中 {root_key} 不是对象，已取消写入"}

    servers[srv_key] = spec["entryFn"](clean_url, str(token or "").strip())
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    try:
        security.write_private_text(path, payload, encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": f"写入配置失败: {exc}"}

    return {
        "ok": True,
        "client": cid,
        "label": spec["label"],
        "path": str(path),
        "backupPath": backup_path,
        "configured": True,
        "configuredUrl": clean_url,
    }


def remove_client_mcp(
    client_id: str,
    *,
    home_override: Path | str | None = None,
) -> dict[str, Any]:
    """Remove only `mcpServers.allharness` from an officially supported client config."""
    cid = _norm_client_id(client_id)
    spec = CLIENT_MCP_TARGETS.get(cid)
    if not spec:
        return {"ok": False, "error": f"不支持的客户端: {client_id}"}
    if not spec.get("writable"):
        return {"ok": False, "error": f"{spec['label']} 为只读合规模式，不支持改写配置"}

    path: Path = spec["pathFn"](home_override)
    if not path.is_file():
        return {"ok": True, "client": cid, "removed": False, "path": str(path)}
    data, parse_err = _read_json_safe(path)
    if data is None:
        return {"ok": False, "error": f"现有配置无法解析（{parse_err}）"}

    root_key = spec["rootKey"]
    srv_key = spec["serverKey"]
    servers = data.get(root_key)
    if not isinstance(servers, dict) or srv_key not in servers:
        return {"ok": True, "client": cid, "removed": False, "path": str(path)}

    servers.pop(srv_key, None)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    try:
        security.write_private_text(path, payload, encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": f"写回配置失败: {exc}"}
    return {"ok": True, "client": cid, "removed": True, "path": str(path)}


def _open_ro_sqlite(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri()
    try:
        con = sqlite3.connect(f"{uri}?mode=ro", uri=True, timeout=0.8)
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        con.row_factory = sqlite3.Row
        return con
    except sqlite3.Error:
        con = sqlite3.connect(f"{uri}?mode=ro&immutable=1", uri=True, timeout=0.8)
        con.row_factory = sqlite3.Row
        return con


def _max_stat_mtime(paths: list[Path]) -> float:
    best = 0.0
    for p in paths:
        try:
            if p.exists():
                best = max(best, float(p.stat().st_mtime))
        except OSError:
            pass
    return best


def _latest_subdir_mtime(root: Path, *, max_entries: int = 80) -> float:
    if not root.is_dir():
        return 0.0
    best = 0.0
    count = 0
    try:
        with os.scandir(root) as it:
            for entry in it:
                count += 1
                if count > max_entries:
                    break
                try:
                    best = max(best, float(entry.stat().st_mtime))
                except OSError:
                    pass
    except OSError:
        pass
    return best


def _parse_ts_num(raw: Any) -> float:
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val / 1000.0 if val > 1e12 else val
    if isinstance(raw, str) and raw.strip():
        try:
            val = float(raw.strip())
            return val / 1000.0 if val > 1e12 else val
        except ValueError:
            pass
    return 0.0


def _read_workbuddy_activity(home: Path) -> tuple[float, dict[str, Any] | None]:
    db_path = home / ".workbuddy" / "workbuddy.db"
    if not db_path.is_file():
        return 0.0, None
    wal_path = db_path.with_name("workbuddy.db-wal")
    mtime = _max_stat_mtime([db_path, wal_path])
    session: dict[str, Any] | None = None
    con = None
    try:
        con = _open_ro_sqlite(db_path)
        row = con.execute(
            "SELECT id, cwd, title, custom_title, status, updated_at, last_activity_at, model "
            "FROM sessions WHERE deleted_at IS NULL ORDER BY COALESCE(last_activity_at, updated_at) DESC LIMIT 1"
        ).fetchone()
        if row:
            act_ts = max(_parse_ts_num(row["last_activity_at"]), _parse_ts_num(row["updated_at"]))
            if act_ts > mtime:
                mtime = act_ts
            session = {
                "id": str(row["id"] or ""),
                "title": str(row["custom_title"] or row["title"] or "")[:120],
                "cwd": str(row["cwd"] or "").replace("\\", "/"),
                "model": str(row["model"] or ""),
                "status": str(row["status"] or ""),
            }
    except Exception:
        pass
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return mtime, session


def _read_devin_activity(appdata: Path) -> tuple[float, dict[str, Any] | None]:
    db_path = appdata / "Devin" / "cli" / "sessions.db"
    if not db_path.is_file():
        return 0.0, None
    mtime = _max_stat_mtime([db_path, db_path.with_name("sessions.db-wal")])
    session: dict[str, Any] | None = None
    con = None
    try:
        con = _open_ro_sqlite(db_path)
        tables = {
            str(r[0])
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "sessions" in tables:
            cols = {str(r[1]) for r in con.execute("PRAGMA table_info(sessions)").fetchall()}
            order_col = "updated_at" if "updated_at" in cols else ("created_at" if "created_at" in cols else "rowid")
            pick = [c for c in ("id", "session_id", "title", "cwd", "workspace_path", "model", "status") if c in cols]
            if pick:
                row = con.execute(f"SELECT {', '.join(pick)} FROM sessions ORDER BY {order_col} DESC LIMIT 1").fetchone()
                if row:
                    rdict = dict(row)
                    session = {
                        "id": str(rdict.get("id") or rdict.get("session_id") or ""),
                        "title": str(rdict.get("title") or "")[:120],
                        "cwd": str(rdict.get("cwd") or rdict.get("workspace_path") or "").replace("\\", "/"),
                        "model": str(rdict.get("model") or ""),
                        "status": str(rdict.get("status") or ""),
                    }
    except Exception:
        pass
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return mtime, session


def _classify_state(running: bool, last_activity_at: float, now: float) -> tuple[str, int | None]:
    age_sec = max(0, int(now - last_activity_at)) if last_activity_at > 0 else None
    if not running:
        return "offline", age_sec
    if age_sec is not None and age_sec <= 90:
        return "working", age_sec
    if age_sec is not None and age_sec <= 600:
        return "active", age_sec
    return "idle", age_sec


def gui_activity_snapshot(
    *,
    running_procs: set[str] | None = None,
    home_override: Path | str | None = None,
    force: bool = False,
) -> dict[str, dict[str, Any]]:
    """Return read-only live activity snapshot keyed by client id."""
    procs = running_procs if running_procs is not None else client_launcher.running_process_names()
    home = _home_dir(home_override)
    appdata = _appdata_dir(home_override)
    cache_key = (str(home), frozenset(procs))
    now = time.time()

    if not force:
        with _ACTIVITY_LOCK:
            cached = _ACTIVITY_CACHE.get(cache_key)
            if cached and (now - cached[0]) < _ACTIVITY_TTL_SEC:
                return dict(cached[1])

    out: dict[str, dict[str, Any]] = {}
    for cid in GUI_OVERVIEW_ORDER:
        spec = CLIENT_MCP_TARGETS[cid]
        ide_st = (
            client_launcher.detect_ide_status(cid, running_procs=procs)
            if cid in client_launcher.IDE_SPECS
            else {"running": False, "executable": "", "matchedProcess": ""}
        )
        running = bool(ide_st.get("running"))
        last_ts = 0.0
        session: dict[str, Any] | None = None

        if cid == "workbuddy":
            last_ts, session = _read_workbuddy_activity(home)
        elif cid == "devin":
            last_ts, session = _read_devin_activity(appdata)
        elif cid == "antigravity":
            last_ts = _latest_subdir_mtime(home / ".gemini" / "antigravity" / "brain")
        elif cid == "codebuddy":
            last_ts = _latest_subdir_mtime(home / ".codebuddy" / "projects")
        elif cid == "trae":
            last_ts = _latest_subdir_mtime(appdata / "Trae" / "User" / "workspaceStorage")

        state, age_sec = _classify_state(running, last_ts, now)
        iso = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(last_ts)) if last_ts > 0 else ""
        out[cid] = {
            "client": cid,
            "label": spec["label"],
            "state": state,
            "processRunning": running,
            "matchedProcess": str(ide_st.get("matchedProcess") or ""),
            "executable": str(ide_st.get("executable") or ""),
            "lastActivityAt": round(last_ts, 3) if last_ts > 0 else 0.0,
            "lastActivityIso": iso,
            "ageSec": age_sec,
            "activeSession": session,
            "companionCli": COMPANION_CLI_MAP.get(cid, ""),
        }

    with _ACTIVITY_LOCK:
        _ACTIVITY_CACHE[cache_key] = (now, out)
    return dict(out)


def gui_activity_for(
    client_id: str,
    *,
    running_procs: set[str] | None = None,
    home_override: Path | str | None = None,
) -> dict[str, Any] | None:
    cid = _norm_client_id(client_id)
    if cid not in GUI_OVERVIEW_ORDER:
        return None
    snap = gui_activity_snapshot(running_procs=running_procs, home_override=home_override)
    return snap.get(cid)


def _matches_client(value: str, *, agent: str, client: str, family: str) -> bool:
    raw = str(value or "").strip().lower()
    if not raw:
        return False
    if raw in {x for x in (agent.lower(), client.lower(), family.lower()) if x}:
        return True
    if family and family != "other":
        return client_family.client_family(raw, actor=raw) == family
    return False


def poll_client_inbox(
    board,
    *,
    client: str,
    agent: str = "",
    project: str = "",
    include_read: bool = False,
) -> dict[str, Any]:
    """Pull assigned tasks, handoff evidence, and unread messages for a GUI/IDE client."""
    cid = _norm_client_id(client)
    fam = client_family.client_family(cid, agent)
    if fam == "other":
        fam = cid or str(client or "").strip().lower()
    eff_agent = str(agent or "").strip()[:40] or (cid or fam)
    proj_filter = str(project or "").strip()

    assigned_tasks: list[dict[str, Any]] = []
    messages: list[dict[str, Any]] = []

    with board.lock:
        rec = board.state["agents"].get(eff_agent) or {}
        cursor = 0 if include_read else int(rec.get("cursor") or 0)
        for t in board.state.get("tasks") or []:
            t_proj = str(t.get("project") or board.default_project)
            if proj_filter and t_proj != proj_filter:
                continue
            status = str(t.get("status") or "")
            handoff = t.get("handoff") if isinstance(t.get("handoff"), dict) else None
            handoff_to = str((handoff or {}).get("to") or "")
            assignee = str(t.get("assignee") or "")
            t_msgs = t.get("messages") or []

            if status in ("active", "waiting", "expired", "abandoned", "revoked"):
                if _matches_client(assignee, agent=eff_agent, client=cid, family=fam) or _matches_client(
                    handoff_to, agent=eff_agent, client=cid, family=fam
                ):
                    is_handoff = status in ("expired", "abandoned", "revoked")
                    assigned_tasks.append({
                        "id": t["id"],
                        "title": t.get("title", ""),
                        "status": status,
                        "project": t_proj,
                        "owner": t.get("agent", ""),
                        "assignee": assignee,
                        "scope": list((t.get("scope") or [])[:12]),
                        "acceptance": list(t.get("acceptance") or []),
                        "note": t.get("note", ""),
                        "handoff": handoff,
                        "latestMessages": t_msgs[-3:],
                        "recommendedAction": "task_take" if is_handoff else "task_comment",
                    })

            for m in t_msgs:
                if int(m.get("id") or 0) <= cursor:
                    continue
                if str(m.get("from") or "").strip().lower() == eff_agent.lower():
                    continue
                to_val = str(m.get("to") or "")
                directed = (
                    _matches_client(to_val, agent=eff_agent, client=cid, family=fam)
                    or (t.get("agent") == eff_agent)
                    or _matches_client(assignee, agent=eff_agent, client=cid, family=fam)
                )
                if not directed:
                    continue
                messages.append({
                    **m,
                    "task": t["id"],
                    "taskTitle": t.get("title", ""),
                    "taskOwner": t.get("agent", ""),
                    "project": t_proj,
                })

    messages.sort(key=lambda m: int(m.get("id") or 0))
    return {
        "ok": True,
        "client": cid,
        "agent": eff_agent,
        "family": fam,
        "pendingTasks": len(assigned_tasks),
        "unreadMessages": len(messages),
        "assignedTasks": assigned_tasks,
        "messages": messages,
        "nextSteps": [
            "1. 调用 `client_inbox_ack(client, taskId)` 签收任务并在看板留痕",
            "2. 若任务为 expired/abandoned/revoked 交接态，调用 `task_take` 接管；新任务调用 `task_claim`",
            "3. 完成后调用 `task_verify` + `task_handoff`（或 `task_release`）回传证据",
        ],
    }


def ack_client_inbox(
    board,
    *,
    client: str,
    agent: str = "",
    task_id: int | None = None,
    note: str = "",
    mark_read: bool = True,
) -> dict[str, Any]:
    """Acknowledge pulled inbox items, advance cursor, and optionally comment on task."""
    cid = _norm_client_id(client)
    fam = client_family.client_family(cid, agent)
    if fam == "other":
        fam = cid or str(client or "").strip().lower()
    eff_agent = str(agent or "").strip()[:40] or (cid or fam)

    polled = poll_client_inbox(board, client=cid, agent=eff_agent, include_read=False)
    marked_cursor = 0
    if mark_read and polled.get("messages"):
        max_id = max(int(m.get("id") or 0) for m in polled["messages"])
        with board.lock:
            rec = board.state["agents"].get(eff_agent) or {}
            cur = int(rec.get("cursor") or 0)
            if max_id > cur:
                rec["cursor"] = max_id
                board.state["agents"][eff_agent] = rec
                board._save(event_type="inbox_read", actor=eff_agent, payload={"client": cid, "cursor": max_id})
            marked_cursor = int(rec.get("cursor") or 0)

    say_res: dict[str, Any] | None = None
    if task_id is not None:
        receipt = str(note or "").strip()[:400] or f"[{cid}] 已通过 MCP 收件箱签收任务"
        say_res = board.say(int(task_id), eff_agent, receipt)
        if not say_res.get("ok"):
            return {"ok": False, "error": say_res.get("error") or "签收留痕失败", "markedCursor": marked_cursor}

    return {
        "ok": True,
        "client": cid,
        "agent": eff_agent,
        "ackedTaskId": int(task_id) if task_id is not None else None,
        "markedCursor": marked_cursor,
        "receiptPosted": bool(say_res and say_res.get("ok")),
    }


def list_gui_clients_overview(
    board,
    *,
    gateway_url: str = "",
    home_override: Path | str | None = None,
) -> list[dict[str, Any]]:
    """Combine live GUI activity, official MCP config status, and pending inbox count."""
    activity = gui_activity_snapshot(home_override=home_override)
    rows: list[dict[str, Any]] = []
    for cid in GUI_OVERVIEW_ORDER:
        act = activity.get(cid) or {}
        mcp_info = inspect_client_mcp(cid, expected_url=gateway_url, home_override=home_override)
        pending = 0
        if board is not None:
            try:
                polled = poll_client_inbox(board, client=cid, include_read=False)
                pending = int(polled.get("pendingTasks") or 0) + int(polled.get("unreadMessages") or 0)
            except Exception:
                pending = 0
        rows.append({
            **mcp_info,
            "state": act.get("state", "offline"),
            "processRunning": bool(act.get("processRunning")),
            "executable": act.get("executable", ""),
            "lastActivityAt": act.get("lastActivityAt", 0.0),
            "lastActivityIso": act.get("lastActivityIso", ""),
            "ageSec": act.get("ageSec"),
            "activeSession": act.get("activeSession"),
            "pendingInbox": pending,
        })
    return rows


def mcp_poll_inbox(args: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    res = poll_client_inbox(
        ctx.board,
        client=str(args.get("client") or ""),
        agent=str(args.get("agent") or ctx.agent or ""),
        project=str(args.get("project") or ""),
        include_read=bool(args.get("includeRead")),
    )
    return res, not bool(res.get("ok"))


def mcp_ack_inbox(args: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    raw_tid = args.get("taskId")
    tid = int(raw_tid) if raw_tid is not None else None
    res = ack_client_inbox(
        ctx.board,
        client=str(args.get("client") or ""),
        agent=str(args.get("agent") or ctx.agent or ""),
        task_id=tid,
        note=str(args.get("note") or ""),
        mark_read=bool(args.get("markRead", True)),
    )
    return res, not bool(res.get("ok"))


def mcp_gui_status(_args: dict[str, Any], ctx) -> tuple[dict[str, Any], bool]:
    base_url = str(getattr(ctx.board, "gateway_url", "") or "").rstrip("/")
    if not base_url:
        port = getattr(ctx.board, "port", 8790) or 8790
        base_url = f"http://127.0.0.1:{port}"
    items = list_gui_clients_overview(ctx.board, gateway_url=f"{base_url}/_board/mcp")
    return {"ok": True, "items": items}, False
