"""All-machine local Harness Context Indexer & Full-Fidelity Context Reader.

Pure Python 3.11+ standard library. Indexes local sessions across CodeBuddy,
WorkBuddy, Trae, Gemini CLI, Aider, and aggregates unified index status &
full-fidelity Markdown exports for every harness on the machine.
"""
from __future__ import annotations

from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any
from urllib.parse import unquote, urlparse

_INDEX_CACHE_LOCK = threading.RLock()
_FILE_CACHE: dict[tuple[str, str], tuple[int, int, dict[str, Any]]] = {}
_VALID_ID = re.compile(r"^[A-Za-z0-9_.-]{1,180}$")


def _open_ro_sqlite(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri()
    try:
        con = sqlite3.connect(f"{uri}?mode=ro", uri=True, timeout=1.5)
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error:
        con = sqlite3.connect(f"{uri}?mode=ro&immutable=1", uri=True, timeout=1.5)
    con.row_factory = sqlite3.Row
    return con


def _iso_ts(val: Any) -> str:
    from . import session_discovery
    return session_discovery._iso_ts(val)


def _num_ts(val: Any) -> float:
    from . import session_discovery
    return session_discovery._parse_ts(val)


def _clip(text: Any, limit: int = 160) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: max(1, limit - 1)] + "…"


def _extract_blocks_text(val: Any) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, dict):
        if isinstance(val.get("text"), str):
            return val["text"]
        if "content" in val and val.get("content") is not val:
            return _extract_blocks_text(val["content"])
    if isinstance(val, list):
        parts: list[str] = []
        for item in val:
            if isinstance(item, dict):
                itype = str(item.get("type") or "")
                if itype in ("", "text", "input_text", "output_text") and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif itype in ("tool_use", "toolCall"):
                    parts.append(f"[工具 {item.get('name') or 'tool'}]")
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(p for p in parts if p)
    return ""


def _decode_codebuddy_proj_dir(name: str) -> str:
    raw = str(name or "").strip()
    if not raw:
        return ""
    if os.name == "nt" and len(raw) > 2 and raw[0].isalpha() and raw[1] == "-":
        drive = raw[0].upper() + ":"
        rest = raw[2:].split("-")
        cur = Path(drive + "/")
        idx = 0
        while idx < len(rest):
            matched = ""
            for end in range(len(rest), idx, -1):
                cand = "-".join(rest[idx:end])
                if (cur / cand).exists():
                    matched = cand
                    idx = end
                    break
            if matched:
                cur = cur / matched
            else:
                cur = cur / "-".join(rest[idx:])
                break
        return str(cur).replace("\\", "/")
    return "/" + raw.replace("-", "/")


def _workbuddy_sessions_meta(db_path: Path | None) -> dict[str, dict[str, Any]]:
    if not db_path or not db_path.is_file():
        return {}
    con = None
    out: dict[str, dict[str, Any]] = {}
    try:
        con = _open_ro_sqlite(db_path)
        rows = con.execute(
            "SELECT id, cwd, title, custom_title, status, created_at, updated_at, last_activity_at, model "
            "FROM sessions WHERE deleted_at IS NULL ORDER BY updated_at DESC LIMIT 300"
        ).fetchall()
        for r in rows:
            sid = str(r["id"] or "").strip()
            if not sid:
                continue
            out[sid] = {
                "id": sid,
                "cwd": str(r["cwd"] or "").replace("\\", "/"),
                "title": str(r["custom_title"] or r["title"] or "").strip(),
                "status": str(r["status"] or ""),
                "model": str(r["model"] or ""),
                "createdAt": r["created_at"],
                "updatedTs": _num_ts(r["last_activity_at"] or r["updated_at"] or r["created_at"]),
            }
    except sqlite3.Error:
        return {}
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return out


def _parse_codebuddy_jsonl(path: Path, *, limit: int = 120) -> dict[str, Any]:
    title = ""
    cwd = ""
    first_user: dict[str, Any] | None = None
    recent: deque[dict[str, Any]] = deque(maxlen=max(4, limit))
    count = 0
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                s = raw.strip()
                if not s or not s.startswith("{"):
                    continue
                try:
                    row = json.loads(s)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                if row.get("cwd") and not cwd:
                    cwd = str(row["cwd"]).replace("\\", "/")
                rtype = str(row.get("type") or "")
                if rtype == "ai-title" and row.get("aiTitle"):
                    title = str(row["aiTitle"]).strip()
                    continue
                if rtype == "message" or row.get("role") in ("user", "assistant"):
                    role = str(row.get("role") or "")
                    if role not in ("user", "assistant"):
                        continue
                    text = _extract_blocks_text(row.get("content")).strip()
                    if not text:
                        continue
                    msg = {"role": role, "kind": "text", "content": text, "at": _iso_ts(row.get("timestamp"))}
                    count += 1
                    if role == "user" and first_user is None:
                        first_user = msg
                    recent.append(msg)
    except OSError:
        pass
    messages = list(recent)
    if first_user and first_user not in messages:
        messages = [first_user, *messages[-(limit - 1):]] if limit > 1 else [first_user]
    if not title and first_user:
        title = _clip(first_user["content"], 120)
    return {"title": title, "cwd": cwd, "messages": messages, "messageCount": count}


def scan_codebuddy_workbuddy(roots: dict[str, Path]) -> list[dict[str, Any]]:
    from . import session_discovery

    wb_db = roots.get("workbuddy_db")
    cb_root = roots.get("codebuddy")
    wb_meta = _workbuddy_sessions_meta(wb_db)
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    if cb_root and cb_root.is_dir():
        candidates: list[tuple[Path, float, int, int]] = []
        try:
            for p in cb_root.rglob("*.jsonl"):
                try:
                    st = p.stat()
                except OSError:
                    continue
                if st.st_size <= 20:
                    continue
                candidates.append((p, st.st_mtime, st.st_mtime_ns, st.st_size))
        except OSError:
            candidates = []
        candidates.sort(key=lambda x: x[1], reverse=True)
        for p, mtime, mtime_ns, size in candidates[:150]:
            sid = p.stem
            seen_ids.add(sid)
            meta = wb_meta.get(sid)
            harness = "workbuddy" if meta else "codebuddy"
            stype = f"local_{harness}"
            with _INDEX_CACHE_LOCK:
                hit = _FILE_CACHE.get((stype, str(p)))
            if hit and hit[0] == mtime_ns and hit[1] == size:
                out.append(dict(hit[2]))
                continue
            prof = _parse_codebuddy_jsonl(p, limit=16)
            cwd = (meta or {}).get("cwd") or prof["cwd"] or _decode_codebuddy_proj_dir(p.parent.name)
            title = (meta or {}).get("title") or prof["title"] or f"{harness.title()} {sid[:8]}"
            msgs = prof["messages"]
            preview = _clip((msgs[-1]["content"] if msgs else "") or title, 140)
            row = session_discovery._source_item(
                stype, sid, harness,
                title=title, cwd=cwd, origin="native",
                updatedTs=mtime, updatedAt=_iso_ts(mtime),
                messageCount=int(prof["messageCount"]), preview=preview,
                _nativeId=sid, _paths={cwd} if cwd else set(),
            )
            with _INDEX_CACHE_LOCK:
                _FILE_CACHE[(stype, str(p))] = (mtime_ns, size, dict(row))
            out.append(row)

    # Index WorkBuddy DB sessions that do not have a JSONL file yet
    mem_dir = wb_db.parent / "memory" if wb_db else None
    for sid, meta in list(wb_meta.items())[:150]:
        if sid in seen_ids:
            continue
        has_mem = bool(mem_dir and (mem_dir / f"{sid}_memory.md").is_file())
        uts = float(meta.get("updatedTs") or 0.0)
        cwd = str(meta.get("cwd") or "")
        title = str(meta.get("title") or f"WorkBuddy {sid[:8]}")
        out.append(session_discovery._source_item(
            "local_workbuddy", sid, "workbuddy",
            title=title, cwd=cwd, origin="native",
            updatedTs=uts, updatedAt=_iso_ts(uts),
            messageCount=1 if has_mem else 0,
            preview=_clip(f"WorkBuddy {meta.get('model') or ''} · {meta.get('status') or ''}", 140),
            _nativeId=sid, _paths={cwd} if cwd else set(),
        ))
    return out


def detail_codebuddy_workbuddy(roots: dict[str, Path], harness: str, sid: str, limit: int) -> dict[str, Any]:
    from . import session_discovery

    if not _VALID_ID.fullmatch(sid):
        return {"ok": False, "error": f"无效会话 ID: {sid}"}
    cb_root = roots.get("codebuddy")
    wb_db = roots.get("workbuddy_db")
    wb_meta = _workbuddy_sessions_meta(wb_db) if harness == "workbuddy" else {}
    meta = wb_meta.get(sid) or {}

    target: Path | None = None
    if cb_root and cb_root.is_dir():
        try:
            target = next((p for p in cb_root.rglob(f"{sid}.jsonl") if p.is_file() and p.stat().st_size > 0), None)
        except OSError:
            target = None

    if target is not None:
        prof = _parse_codebuddy_jsonl(target, limit=limit)
        cwd = meta.get("cwd") or prof["cwd"] or _decode_codebuddy_proj_dir(target.parent.name)
        title = meta.get("title") or prof["title"] or sid
        src = session_discovery._source_item(f"local_{harness}", sid, harness, title=title, cwd=cwd)
        return session_discovery._detail_result(
            src, prof["messages"], "native-jsonl", limit=limit, total=prof["messageCount"], full=limit > 400,
        )

    if meta:
        msgs = [{
            "role": "system",
            "kind": "overview",
            "content": f"WorkBuddy 会话 `{sid}`\n- 标题: {meta.get('title')}\n- 工作区: {meta.get('cwd')}\n- 模型: {meta.get('model') or 'default'}\n- 状态: {meta.get('status') or 'unknown'}",
            "at": _iso_ts(meta.get("updatedTs")),
        }]
        mem_file = (wb_db.parent / "memory" / f"{sid}_memory.md") if wb_db else None
        if mem_file and mem_file.is_file():
            try:
                mem_txt = mem_file.read_text(encoding="utf-8", errors="replace")[:40_000].strip()
                if mem_txt:
                    msgs.append({"role": "assistant", "kind": "text", "content": mem_txt, "at": _iso_ts(mem_file.stat().st_mtime)})
            except OSError:
                pass
        src = session_discovery._source_item("local_workbuddy", sid, "workbuddy", title=meta.get("title") or sid, cwd=meta.get("cwd") or "")
        return session_discovery._detail_result(src, msgs, "native-sqlite", limit=limit, full=limit > 400)
    return {"ok": False, "error": f"未找到 {harness} 会话 {sid}"}


def _decode_vscode_folder_uri(ws_dir: Path) -> str:
    wj = ws_dir / "workspace.json"
    if not wj.is_file():
        return ""
    try:
        obj = json.loads(wj.read_text(encoding="utf-8", errors="replace"))
        uri = str(obj.get("folder") or "")
        if not uri.startswith("file://"):
            return ""
        parsed = urlparse(uri)
        p = unquote(parsed.path or "")
        if os.name == "nt" and len(p) >= 3 and p[0] == "/" and p[2] == ":":
            p = p[1:]
        return p.replace("\\", "/")
    except Exception:
        return ""


def _trae_sessions_from_db(db_path: Path) -> list[dict[str, Any]]:
    con = None
    try:
        con = _open_ro_sqlite(db_path)
        row = con.execute("SELECT value FROM ItemTable WHERE key = 'memento/icube-ai-agent-storage'").fetchone()
        if not row or not row[0]:
            return []
        raw = row[0].decode("utf-8", errors="replace") if isinstance(row[0], (bytes, bytearray)) else str(row[0])
        data = json.loads(raw)
        if isinstance(data, dict) and isinstance(data.get("list"), list):
            return [s for s in data["list"] if isinstance(s, dict)]
    except (sqlite3.Error, ValueError):
        return []
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return []


def scan_trae(roots: dict[str, Path]) -> list[dict[str, Any]]:
    from . import session_discovery

    trae_root = roots.get("trae")
    if not trae_root or not trae_root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    try:
        dirs = sorted((d for d in trae_root.iterdir() if d.is_dir()), key=lambda d: d.stat().st_mtime, reverse=True)[:40]
    except OSError:
        return []
    for ws_dir in dirs:
        db_path = ws_dir / "state.vscdb"
        if not db_path.is_file():
            continue
        cwd = _decode_vscode_folder_uri(ws_dir)
        mtime = db_path.stat().st_mtime
        for sess in _trae_sessions_from_db(db_path):
            sid = str(sess.get("sessionId") or "").strip()
            msgs = sess.get("messages") if isinstance(sess.get("messages"), list) else []
            if not sid or not msgs:
                continue
            full_sid = f"{ws_dir.name}__{sid}"
            title = str(sess.get("title") or "") or _clip(_extract_blocks_text(msgs[0].get("content") if isinstance(msgs[0], dict) else ""), 120) or f"Trae {sid[:8]}"
            preview = _clip(_extract_blocks_text(msgs[-1].get("content") if isinstance(msgs[-1], dict) else ""), 140)
            uts = _num_ts(sess.get("updatedAt") or sess.get("createdAt") or mtime) or mtime
            out.append(session_discovery._source_item(
                "local_trae", full_sid, "trae",
                title=title, cwd=cwd, origin="native",
                updatedTs=uts, updatedAt=_iso_ts(uts),
                messageCount=len(msgs), preview=preview,
                _nativeId=full_sid, _paths={cwd} if cwd else set(),
            ))
    return out


def detail_trae(roots: dict[str, Path], sid: str, limit: int) -> dict[str, Any]:
    from . import session_discovery

    trae_root = roots.get("trae")
    if not trae_root or "__" not in sid:
        return {"ok": False, "error": f"未找到 Trae 会话 {sid}"}
    ws_hash, real_sid = sid.split("__", 1)
    ws_dir = trae_root / ws_hash
    db_path = ws_dir / "state.vscdb"
    if not db_path.is_file():
        return {"ok": False, "error": f"未找到 Trae 工作区数据库 {ws_hash}"}
    cwd = _decode_vscode_folder_uri(ws_dir)
    for sess in _trae_sessions_from_db(db_path):
        if str(sess.get("sessionId") or "") != real_sid:
            continue
        raw_msgs = sess.get("messages") if isinstance(sess.get("messages"), list) else []
        messages: list[dict[str, Any]] = []
        for m in raw_msgs:
            if not isinstance(m, dict):
                continue
            role = "user" if str(m.get("role") or "").lower() in ("user", "human") else "assistant"
            txt = _extract_blocks_text(m.get("content") or m.get("text")).strip()
            if txt:
                messages.append({"role": role, "kind": "text", "content": txt, "at": _iso_ts(m.get("timestamp") or m.get("createdAt"))})
        title = str(sess.get("title") or "") or (messages[0]["content"][:80] if messages else real_sid)
        src = session_discovery._source_item("local_trae", sid, "trae", title=title, cwd=cwd)
        return session_discovery._detail_result(src, messages, "native-sqlite", limit=limit, full=limit > 400)
    return {"ok": False, "error": f"未找到 Trae 会话 {real_sid}"}


def scan_gemini_cli(roots: dict[str, Path]) -> list[dict[str, Any]]:
    from . import session_discovery

    g_root = roots.get("gemini_cli")
    if not g_root or not g_root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    try:
        files = sorted(g_root.glob("*/chats/session-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:80]
    except OSError:
        return []
    for p in files:
        try:
            obj = json.loads(p.read_text(encoding="utf-8", errors="replace")[:500_000])
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        sid = str(obj.get("sessionId") or p.stem)
        msgs = obj.get("messages") if isinstance(obj.get("messages"), list) else []
        first_u = next((_extract_blocks_text(m.get("content")) for m in msgs if isinstance(m, dict) and m.get("type") == "user"), "")
        last_m = _extract_blocks_text(msgs[-1].get("content")) if msgs and isinstance(msgs[-1], dict) else ""
        uts = _num_ts(obj.get("lastUpdated") or obj.get("startTime") or p.stat().st_mtime) or p.stat().st_mtime
        out.append(session_discovery._source_item(
            "local_gemini", sid, "gemini-cli",
            title=_clip(first_u, 120) or sid, cwd="", origin="native",
            updatedTs=uts, updatedAt=_iso_ts(uts),
            messageCount=len(msgs), preview=_clip(last_m, 140),
            _nativeId=sid,
        ))
    return out


def detail_gemini_cli(roots: dict[str, Path], sid: str, limit: int) -> dict[str, Any]:
    from . import session_discovery

    g_root = roots.get("gemini_cli")
    if not g_root or not g_root.is_dir():
        return {"ok": False, "error": f"未找到 Gemini CLI 会话 {sid}"}
    for p in g_root.glob("*/chats/session-*.json"):
        try:
            obj = json.loads(p.read_text(encoding="utf-8", errors="replace")[:2_000_000])
        except Exception:
            continue
        if str(obj.get("sessionId") or p.stem) != sid:
            continue
        msgs: list[dict[str, Any]] = []
        for m in obj.get("messages") or []:
            if not isinstance(m, dict):
                continue
            role = "user" if m.get("type") == "user" else "assistant"
            txt = _extract_blocks_text(m.get("content")).strip()
            if txt:
                msgs.append({"role": role, "kind": "text", "content": txt, "at": _iso_ts(m.get("timestamp"))})
        src = session_discovery._source_item("local_gemini", sid, "gemini-cli", title=(msgs[0]["content"][:80] if msgs else sid))
        return session_discovery._detail_result(src, msgs, "native-jsonl", limit=limit, full=limit > 400)
    return {"ok": False, "error": f"未找到 Gemini CLI 会话 {sid}"}


def scan_aider(repo_root: str | Path) -> list[dict[str, Any]]:
    from . import session_discovery

    if not repo_root:
        return []
    hist = Path(repo_root) / ".aider.chat.history.md"
    if not hist.is_file() or hist.stat().st_size < 10:
        return []
    sid = hashlib.sha1(str(hist.resolve()).encode("utf-8")).hexdigest()[:12]
    mtime = hist.stat().st_mtime
    txt = hist.read_text(encoding="utf-8", errors="replace")[:200_000]
    turns = [ln[5:].strip() for ln in txt.splitlines() if ln.startswith("#### ")]
    return [session_discovery._source_item(
        "local_aider", sid, "aider",
        title=_clip(turns[0] if turns else "Aider Chat History", 120),
        cwd=str(Path(repo_root)).replace("\\", "/"), origin="native",
        updatedTs=mtime, updatedAt=_iso_ts(mtime),
        messageCount=len(turns) * 2, preview=_clip(turns[-1] if turns else "", 140),
        _nativeId=sid, _paths={str(Path(repo_root)).replace("\\", "/")},
    )]


def detail_aider(repo_root: str | Path, sid: str, limit: int) -> dict[str, Any]:
    from . import session_discovery

    hist = Path(repo_root) / ".aider.chat.history.md"
    if not hist.is_file():
        return {"ok": False, "error": "未找到 .aider.chat.history.md"}
    txt = hist.read_text(encoding="utf-8", errors="replace")[:1_500_000]
    msgs: list[dict[str, Any]] = []
    cur_role = "assistant"
    buf: list[str] = []
    for ln in txt.splitlines():
        if ln.startswith("#### "):
            if buf:
                msgs.append({"role": cur_role, "kind": "text", "content": "\n".join(buf).strip(), "at": ""})
                buf = []
            msgs.append({"role": "user", "kind": "text", "content": ln[5:].strip(), "at": ""})
            cur_role = "assistant"
        else:
            buf.append(ln)
    if buf:
        msgs.append({"role": cur_role, "kind": "text", "content": "\n".join(buf).strip(), "at": ""})
    msgs = [m for m in msgs if m["content"]]
    src = session_discovery._source_item("local_aider", sid, "aider", title="Aider Chat History", cwd=str(repo_root))
    return session_discovery._detail_result(src, msgs, "native-jsonl", limit=limit, full=limit > 400)


def build_index_report(
    storage: Any,
    repo_root: str | Path,
    *,
    force_refresh: bool = False,
    roots: dict[str, Path] | None = None,
) -> dict[str, Any]:
    from . import session_discovery

    eff_roots = roots if roots is not None else session_discovery._default_roots()
    res = session_discovery.list_sources(
        storage, repo_root=str(repo_root), limit=500, force_refresh=force_refresh, roots=roots,
    )
    items = res.get("items") or []

    root_map: list[tuple[str, str, Path | None]] = [
        ("codex", "Codex / ChatGPT", eff_roots.get("codex")),
        ("claude-code", "Claude Code", eff_roots.get("claude")),
        ("devin", "Devin CLI", eff_roots.get("devin_db")),
        ("opencode", "OpenCode", eff_roots.get("opencode_db")),
        ("antigravity", "Antigravity", eff_roots.get("antigravity")),
        ("agy", "Antigravity CLI (agy)", eff_roots.get("agy")),
        ("deepseek-harness", "DeepSeek Harness (dsh)", eff_roots.get("dsh")),
        ("workbuddy", "WorkBuddy", eff_roots.get("workbuddy_db")),
        ("codebuddy", "CodeBuddy", eff_roots.get("codebuddy")),
        ("trae", "Trae", eff_roots.get("trae")),
        ("gemini-cli", "Gemini CLI", eff_roots.get("gemini_cli")),
        ("aider", "Aider", Path(repo_root) / ".aider.chat.history.md" if repo_root else None),
    ]
    by_h: dict[str, dict[str, Any]] = {}
    for row in items:
        h = str(row.get("harness") or "other")
        st = by_h.setdefault(h, {"count": 0, "withMessages": 0, "latestTs": 0.0})
        st["count"] += 1
        if int(row.get("messageCount") or 0) > 0:
            st["withMessages"] += 1
        uts = float(row.get("updatedTs") or 0.0)
        if uts > st["latestTs"]:
            st["latestTs"] = uts

    clients: list[dict[str, Any]] = []
    for hid, label, rpath in root_map:
        exists = bool(rpath and rpath.exists())
        st = by_h.get(hid, {"count": 0, "withMessages": 0, "latestTs": 0.0})
        status = "indexed" if st["count"] > 0 else ("empty" if exists else "not_installed")
        clients.append({
            "id": hid,
            "label": label,
            "rootPath": str(rpath) if rpath else "",
            "rootExists": exists,
            "indexedCount": st["count"],
            "withMessagesCount": st["withMessages"],
            "latestTs": st["latestTs"],
            "latestAt": _iso_ts(st["latestTs"]) if st["latestTs"] else "",
            "status": status,
        })

    return {
        "ok": True,
        "indexedAt": _iso_ts(time.time()),
        "totalSessions": len(items),
        "activeClients": sum(1 for c in clients if c["indexedCount"] > 0),
        "clients": clients,
    }


def read_full_context(
    storage: Any,
    source_key: str,
    *,
    full: bool = True,
    max_chars: int = 1_500_000,
    roots: dict[str, Path] | None = None,
) -> dict[str, Any]:
    from . import context_compressor, session_discovery

    lim = 2000 if full else 150
    detail = session_discovery.get_source_detail(
        storage, source_key=source_key, limit=lim, full=full, roots=roots,
    )
    if not detail.get("ok"):
        return detail
    msgs = detail.get("messages") or []
    src = detail.get("source") or {}
    raw_md, included, truncated = session_discovery.render_context_messages(msgs, max_chars if full else 120_000)
    compressed = storage.get_compressed_context(source_key) if hasattr(storage, "get_compressed_context") else None
    return {
        "ok": True,
        "sourceKey": source_key,
        "source": src,
        "evidenceLevel": detail.get("evidenceLevel") or "",
        "messageCount": int(detail.get("messageCount") or len(msgs)),
        "includedMessageCount": included,
        "rawChars": len(raw_md),
        "estimatedTokens": context_compressor.estimate_tokens(raw_md),
        "truncated": bool(truncated or detail.get("truncated")),
        "rawMarkdown": raw_md,
        "messages": msgs,
        "compressed": compressed,
    }
