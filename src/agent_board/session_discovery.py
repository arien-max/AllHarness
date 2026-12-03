"""Read-only session discovery and handoff across Agent Board clients."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import unicodedata
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from .client_family import client_family
from . import codex_session_parser
from . import git_evidence

_LOG = logging.getLogger(__name__)
_CACHE_LOCK = threading.RLock()
_SOURCES_CACHE: dict[tuple[int, str], tuple[float, list[dict[str, Any]]]] = {}
_SOURCES_REFRESHING: set[tuple[int, str]] = set()
_JSONL_PROFILE_CACHE: dict[tuple[str, str], tuple[int, int, dict[str, Any] | None]] = {}
_SQLITE_SCAN_CACHE: dict[tuple[str, str], tuple[tuple[int, int, int, int], list[dict[str, Any]]]] = {}
_UPSERT_FINGERPRINTS: dict[int, tuple[tuple[str, float, int], ...]] = {}
_CACHE_TTL_SEC = 15.0
_CACHE_STALE_MAX_SEC = 300.0
_JSONL_CACHE_MAX = 800
_SCAN_LIMIT = 200
_SAMPLE_BYTES = 512 * 1024
_DETAIL_LIMIT = 400
_DETAIL_BUDGET = 320_000
_FULL_DETAIL_LIMIT = 2000
_FULL_DETAIL_BUDGET = 1_500_000

_HARNESS_LABELS = {
    "codex": "Codex / ChatGPT",
    "claude-code": "Claude Code",
    "devin": "Devin CLI",
    "opencode": "OpenCode",
    "antigravity": "Antigravity",
    "agy": "Antigravity CLI (agy)",
    "gemini-cli": "Gemini CLI",
    "deepseek-harness": "DeepSeek Harness (dsh)",
    "workbuddy": "WorkBuddy",
    "codebuddy": "CodeBuddy",
    "trae": "Trae",
    "aider": "Aider",
    "custom": "Custom Session",
}

_SECRET_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{12,}", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(
        r"""((?:X-Maintenance-Key|FLOWOPS_MAINT_KEY|gateway-token|[A-Z][A-Z0-9_]*_API_KEY)\s*[:=]\s*["']?)[^\s"']{6,}""",
        re.IGNORECASE,
    ),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
]
_VALID_FILE_ID = re.compile(r"[A-Za-z0-9_.-]{1,180}\Z")
_CLIPPED = "\n…[上下文已截断]…\n"


def _redact_secrets(text: str) -> str:
    out = str(text or "")
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub(lambda m: (m.group(1) if m.lastindex else "") + "[REDACTED]", out)
    return out


def _clip(text: Any, limit: int = 180) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:max(1, limit - 1)].rstrip() + "…"


def _parse_ts(raw: Any) -> float:
    if isinstance(raw, (float, int)):
        return float(raw) / 1000 if raw > 1e12 else float(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            value = float(raw)
            return value / 1000 if value > 1e12 else value
        except ValueError:
            try:
                return datetime.fromisoformat(raw.strip().replace("Z", "+00:00")).timestamp()
            except (ValueError, OverflowError, OSError):
                pass
    return 0.0


def _iso_ts(ts: float | int | str | None) -> str:
    try:
        stamp = _parse_ts(ts)
        return datetime.fromtimestamp(stamp).isoformat(sep=" ", timespec="seconds") if stamp else ""
    except (ValueError, OverflowError, OSError):
        return ""


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(str(path or "").strip())).replace("\\", "/")


def _contains_path(path: str, root: str) -> bool:
    if not path or not root:
        return False
    np, nr = _norm(path), _norm(root).rstrip("/")
    return np == nr or np.startswith(nr + "/")


def _project_match(cwd: str, root: str) -> bool:
    if _contains_path(cwd, root):
        return True
    # Codex 和 MAS 会把同一仓库检出到另一盘。只用可识别的 worktree 路径，避免同名目录误判。
    candidate, project = _norm(cwd), _norm(root).rstrip("/")
    repo_name = project.rsplit("/", 1)[-1]
    return bool(cwd and root and repo_name and re.search(
        rf"/(?:\.codex/worktrees/[^/]+/{re.escape(repo_name)}|{re.escape(repo_name)}/\.agents/worktrees/[^/]+)(?:/|$)",
        candidate,
    ))


def _open_ro_sqlite(path: Path) -> sqlite3.Connection:
    uri = path.resolve().as_uri()
    try:
        con = sqlite3.connect(f"{uri}?mode=ro", uri=True, timeout=1.5)
        try:
            con.execute("SELECT name FROM sqlite_schema LIMIT 1").fetchone()
        except sqlite3.Error:
            con.close()
            raise
    except sqlite3.Error:
        con = sqlite3.connect(f"{uri}?mode=ro&immutable=1", uri=True, timeout=1.5)
    con.row_factory = sqlite3.Row
    return con


def _platform_data_home(
    home: Path | None = None,
    *,
    is_nt: bool | None = None,
    platform_name: str | None = None,
) -> Path:
    """Return per-OS application data directory for desktop/CLI state."""
    base_home = home or Path.home()
    nt_mode = (os.name == "nt") if is_nt is None else is_nt
    plat = sys.platform if platform_name is None else platform_name
    if nt_mode:
        return Path(os.environ.get("APPDATA") or (base_home / "AppData" / "Roaming"))
    if plat == "darwin":
        return base_home / "Library" / "Application Support"
    return Path(os.environ.get("XDG_CONFIG_HOME") or (base_home / ".config"))


def _default_roots() -> dict[str, Path]:
    home = Path.home()
    appdata = _platform_data_home(home)
    return {
        "codex": Path(os.environ.get("CODEX_HOME") or home / ".codex") / "sessions",
        "claude": Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude") / "projects",
        "devin_db": appdata / "Devin" / "cli" / "sessions.db",
        "opencode_db": Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "opencode" / "opencode.db",
        "antigravity": home / ".gemini" / "antigravity" / "brain",
        "agy": home / ".gemini" / "antigravity-cli" / "brain",
        "dsh": Path(os.environ.get("DSH_HOME") or home / ".dsh") / "sessions",
        "workbuddy_db": home / ".workbuddy" / "workbuddy.db",
        "codebuddy": home / ".codebuddy" / "projects",
        "trae": appdata / "Trae" / "User" / "workspaceStorage",
        "gemini_cli": home / ".gemini" / "tmp",
    }


def _object(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes, bytearray)):
        try:
            decoded = json.loads(value)
            if isinstance(decoded, dict):
                return decoded
        except (ValueError, UnicodeError):
            pass
    return {}


def _extract_text_content(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and value.get("type") in (None, "text", "input_text", "output_text"):
        text = value.get("text")
        return text if isinstance(text, str) else _extract_text_content(value.get("content"))
    if isinstance(value, list):
        return "\n".join(filter(None, map(_extract_text_content, value)))
    return ""


def _codex_user_text(text: str) -> str:
    text = text.strip()
    if text.startswith("# AGENTS.md instructions"):
        _, mark, rest = text.partition("</INSTRUCTIONS>")
        text = rest.lstrip() if mark else ""
    for tag in ("INSTRUCTIONS", "environment_context"):
        if text.startswith(f"<{tag}>"):
            _, mark, rest = text.partition(f"</{tag}>")
            text = rest.lstrip() if mark else ""
    return text


def _agy_user_text(text: str) -> str:
    opening = "<USER_REQUEST>"
    if opening not in text:
        return text.strip()
    return text.split(opening, 1)[1].split("</USER_REQUEST>", 1)[0].strip()


def _recent_jsonl(root: Path, pattern: str, *, recursive: bool = True) -> list[tuple[Path, float, int, int]]:
    """Fast directory walk using os.scandir without per-file Path.resolve()."""
    if not root.is_dir():
        return []
    found: list[tuple[Path, float, int, int]] = []
    if not recursive:
        # pattern is "*/.system_generated/logs/transcript.jsonl"
        rel_parts = pattern.split("/")[1:]
        try:
            with os.scandir(root) as it:
                for entry in it:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    target = Path(entry.path).joinpath(*rel_parts)
                    try:
                        st = target.stat()
                        if os.path.isfile(target):
                            found.append((target, st.st_mtime, st.st_mtime_ns, st.st_size))
                    except OSError:
                        continue
        except OSError:
            return []
        return sorted(found, key=lambda row: row[1], reverse=True)

    stack = [str(root)]
    suffix = pattern.lstrip("*")
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.name.endswith(suffix) and entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            found.append((Path(entry.path), st.st_mtime, st.st_mtime_ns, st.st_size))
                    except OSError:
                        continue
        except OSError:
            continue
    return sorted(found, key=lambda row: row[1], reverse=True)


def _records(path: Path, *, sampled: bool):
    with path.open("rb") as stream:
        if sampled:
            size = os.fstat(stream.fileno()).st_size
            if size > _SAMPLE_BYTES * 2:
                head = stream.read(_SAMPLE_BYTES).splitlines()
                head = head[:-1]  # 缓冲区末尾可能是未读完的 JSON。
                stream.seek(size - _SAMPLE_BYTES)
                stream.readline()
                lines = head + stream.read(_SAMPLE_BYTES).splitlines()
            else:
                lines = stream.read(_SAMPLE_BYTES * 2).splitlines()
        else:
            lines = stream
        for raw in lines:
            if obj := _object(raw):
                yield obj


def _message(role: str, content: str, timestamp: Any, kind: str = "text", **fields) -> dict:
    return {"role": role, "kind": kind, "content": content, "at": _iso_ts(timestamp), **fields}


def _file_meta(adapter: str, row: dict) -> tuple[str, str]:
    if adapter == "codex":
        sid, cwd, _ = codex_session_parser.codex_meta_fields(row)
        return sid, cwd
    if adapter == "claude":
        return str(row.get("sessionId") or ""), str(row.get("cwd") or "")
    return "", str(row.get("cwd") or row.get("working_directory") or row.get("workingDirectory") or "")


def _jsonl_message(adapter: str, row: dict) -> dict | None:
    event = row.get("type")
    if adapter == "codex":
        payload = _object(row.get("payload"))
        if event != "response_item" or payload.get("type") != "message":
            return None
        role = payload.get("role")
        content = _extract_text_content(payload.get("content"))
        if role == "user":
            content = _codex_user_text(content)
    elif adapter == "claude":
        role = event
        content = _extract_text_content(_object(row.get("message")).get("content"))
        if row.get("isMeta") or row.get("isSidechain"):
            return None
    else:
        role = {"USER_INPUT": "user", "PLANNER_RESPONSE": "assistant"}.get(event)
        content = _extract_text_content(row.get("content") or row.get("response"))
        if role == "user":
            content = _agy_user_text(content)
    if role not in ("user", "assistant") or not content.strip():
        return None
    truncated = isinstance(row.get("truncated_fields"), list) and "content" in row["truncated_fields"]
    return _message(role, content.strip(), row.get("timestamp") or row.get("created_at"),
                    **({"truncated": True} if truncated else {}))


def _agy_paths(row: dict):
    # 工具参数只用于识别项目，不转录命令、工具输出或思考内容。
    tools = row.get("tool_calls")
    if not isinstance(tools, list):
        return
    for tool in tools:
        tool = _object(tool)
        args = _object(tool.get("args"))
        for key in ("Path", "Cwd", "WorkingDirectory"):
            value = args.get(key)
            if isinstance(value, str) and len(value) <= 1024:
                yield value


def _file_id(adapter: str, path: Path) -> str:
    return path.parents[2].name if adapter in ("antigravity", "agy") else path.stem


def _file_name_matches(path: Path, session_id: str, adapter: str) -> bool:
    return path.stem == session_id or (adapter == "codex" and path.stem.endswith("-" + session_id))


def _read_native_jsonl(path: Path, adapter: str, *, limit: int, sampled: bool) -> dict:
    session_id, cwd, model, first_user = "", "", "", None
    meta_matches_filename = False
    paths: set[str] = set()
    user_samples: deque[str] = deque(maxlen=6)
    recent: deque = deque(maxlen=limit)
    count = 0
    truncated = False
    subagent = False
    last_ts = 0.0
    truncated_lines: dict[int, int] = {}

    if not sampled and adapter in ("antigravity", "agy"):
        for line_no, row in enumerate(_records(path, sampled=False), 1):
            tf = row.get("truncated_fields")
            if isinstance(tf, list) and "content" in tf:
                truncated_lines[line_no] = len(truncated_lines)
        full_map = {}
        if truncated_lines:
            from . import context_enricher
            full_map = context_enricher.read_agy_full_lines(path, set(truncated_lines.keys()))
    else:
        full_map = {}

    for line_no, row in enumerate(_records(path, sampled=sampled), 1):
        if line_no in full_map:
            row = full_map[line_no]
        row_ts = _parse_ts(row.get("timestamp") or row.get("created_at"))
        if row_ts > last_ts:
            last_ts = row_ts
        if adapter == "codex":
            explicit_id, explicit_cwd, is_sub = codex_session_parser.codex_meta_fields(row)
            if is_sub and (not meta_matches_filename or _file_name_matches(path, explicit_id, adapter)):
                subagent = True
            tc_model, tc_cwd = codex_session_parser.codex_turn_context(row)
            if tc_model:
                model = tc_model
            if tc_cwd and not cwd:
                cwd = tc_cwd
        else:
            explicit_id, explicit_cwd = _file_meta(adapter, row)
        id_matches_filename = bool(explicit_id and _file_name_matches(path, explicit_id, adapter))
        if explicit_id and (not meta_matches_filename or id_matches_filename):
            session_id = explicit_id
            cwd = explicit_cwd or cwd
            meta_matches_filename = id_matches_filename
        elif explicit_cwd and not cwd:
            cwd = explicit_cwd
        if sampled and adapter in ("antigravity", "agy") and len(paths) < 100:
            paths.update(_agy_paths(row))
        elif adapter == "codex" and (len(paths) < 100 or sampled):
            c_paths, c_refs = codex_session_parser.extract_codex_paths(row)
            if c_paths and len(paths) < 100:
                paths.update(c_paths)
            if c_refs:
                ref_line = " ".join(c_refs)
                if ref_line not in user_samples:
                    user_samples.append(ref_line)
        if adapter == "codex" and not sampled:
            msg = codex_session_parser.codex_rich_message(
                row, iso_ts_fn=_iso_ts, extract_text_fn=_extract_text_content, codex_user_text_fn=_codex_user_text
            )
        else:
            msg = _jsonl_message(adapter, row)
        if msg is None and not sampled and adapter in ("antigravity", "agy"):
            tools = row.get("tool_calls")
            if isinstance(tools, list) and tools:
                names = [str(_object(t).get("name") or _object(t).get("tool") or "").strip() for t in tools[:5]]
                names = [n for n in names if n]
                if names:
                    msg = _message("tool", "[工具调用] " + ", ".join(names), row.get("timestamp") or row.get("created_at"), "tool")
        if msg:
            count += 1
            if msg["role"] == "user":
                first_user = first_user or msg
                user_samples.append(_clip(_redact_secrets(msg["content"]), 1800))
            truncated = truncated or bool(msg.get("truncated"))
            recent.append(msg)
    messages = list(recent)
    if first_user and first_user not in messages:
        messages = [first_user, *messages[-(limit - 1):]] if limit > 1 else [first_user]
    return {
        "sessionId": session_id or _file_id(adapter, path),
        "cwd": cwd,
        "model": model,
        "lastTs": last_ts,
        "title": _clip(_redact_secrets((first_user or {}).get("content") or ""), 120),
        "messages": messages,
        "messageCount": count,
        "truncated": truncated,
        "userSamples": list(user_samples),
        "paths": paths,
        "subagent": subagent,
    }


def _source_item(source_type: str, sid: str, harness: str, *, title: str = "", cwd: str = "",
                 origin: str = "native", **fields) -> dict:
    return {
        "key": f"{source_type}:{sid}",
        "sourceType": source_type,
        "sourceId": sid,
        "harness": harness,
        "harnessLabel": _HARNESS_LABELS.get(harness, harness),
        "clientFamily": client_family(harness),
        "title": _redact_secrets(title or sid),
        "cwd": cwd,
        "origin": origin,
        **fields,
    }


def _generic_row_message(row: dict) -> dict | None:
    body = _object(row.get("message"))
    role = str(row.get("role") or body.get("role") or row.get("type") or "").strip().lower()
    role = {"human": "user", "ai": "assistant", "bot": "assistant"}.get(role, role)
    if role not in ("user", "assistant"):
        return None
    content = _extract_text_content(
        row.get("content") or row.get("text") or body.get("content") or body.get("text")
    ).strip()
    if not content:
        return None
    return _message(role, content, row.get("timestamp") or row.get("created_at") or row.get("time"))


def _read_generic_jsonl(path: Path, *, limit: int, sampled: bool) -> dict:
    session_id, cwd, first_user = "", "", None
    user_samples: deque[str] = deque(maxlen=4)
    recent: deque = deque(maxlen=limit)
    count = 0
    for row in _records(path, sampled=sampled):
        session_id = session_id or str(row.get("sessionId") or row.get("session_id") or row.get("conversationId") or row.get("id") or "")
        cwd = cwd or str(row.get("cwd") or row.get("working_directory") or row.get("workingDirectory") or "")
        msg = _generic_row_message(row)
        if not msg:
            continue
        count += 1
        if msg["role"] == "user":
            first_user = first_user or msg
            user_samples.append(_clip(_redact_secrets(msg["content"]), 1800))
        recent.append(msg)
    messages = list(recent)
    if first_user and first_user not in messages:
        messages = [first_user, *messages[-(limit - 1):]] if limit > 1 else [first_user]
    return {
        "sessionId": session_id or path.stem,
        "cwd": cwd,
        "title": _clip(_redact_secrets((first_user or {}).get("content") or ""), 120),
        "messages": messages,
        "messageCount": count,
        "userSamples": list(user_samples),
    }


def _scan_generic_jsonl(root: Path, cache_adapter: str, *, harness: str = "custom") -> list[dict]:
    recent = _recent_jsonl(root, "*.jsonl")[:_SCAN_LIMIT]
    out: list[dict] = []
    misses: list[tuple[Path, float, int, int]] = []
    with _CACHE_LOCK:
        for path, mtime, mtime_ns, size in recent:
            hit = _JSONL_PROFILE_CACHE.get((cache_adapter, str(path)))
            if hit is not None and hit[0] == mtime_ns and hit[1] == size:
                if hit[2] is not None:
                    out.append(hit[2])
            else:
                misses.append((path, mtime, mtime_ns, size))

    def _parse_one(entry: tuple[Path, float, int, int]):
        path, mtime, mtime_ns, size = entry
        try:
            profile = _read_generic_jsonl(path, limit=6, sampled=True)
            if not profile["messageCount"]:
                return ((cache_adapter, str(path)), (mtime_ns, size, None)), None
            sid = profile["sessionId"]
            item = _source_item(
                "custom_scan", sid, harness, title=profile["title"] or f"Custom Session {sid[:8]}",
                cwd=profile["cwd"], path=str(path), model="", status="native", taskId=0,
                messageCount=profile["messageCount"], messageCountExact=size <= _SAMPLE_BYTES * 2,
                preview=_clip(_redact_secrets(profile["messages"][-1]["content"]), 180),
                updatedAt=_iso_ts(mtime), updatedTs=mtime,
                _userSamples=profile["userSamples"], _paths={profile["cwd"]} if profile["cwd"] else set(),
            )
            return ((cache_adapter, str(path)), (mtime_ns, size, item)), item
        except OSError:
            return None, None

    if len(misses) <= 2:
        parsed = [_parse_one(m) for m in misses]
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(misses))) as pool:
            parsed = list(pool.map(_parse_one, misses))
    new_entries = []
    for cache_pair, item in parsed:
        if cache_pair is not None:
            new_entries.append(cache_pair)
        if item is not None:
            out.append(item)
    if new_entries:
        with _CACHE_LOCK:
            if len(_JSONL_PROFILE_CACHE) > _JSONL_CACHE_MAX:
                _JSONL_PROFILE_CACHE.clear()
            for key, val in new_entries:
                _JSONL_PROFILE_CACHE[key] = val
    out.sort(key=lambda row: row["updatedTs"], reverse=True)
    return out


def _detect_custom_scan_adapter(root: Path, preferred: str = "auto") -> str:
    pref = str(preferred or "auto").strip().lower()
    if pref in ("codex", "claude", "claude-code", "antigravity", "agy"):
        return "claude" if pref == "claude-code" else pref
    if pref in ("custom", "generic", "jsonl"):
        return "generic"
    low = _norm(str(root)).lower()
    if "/.claude" in low or "claude" in low:
        return "claude"
    if "/.codex" in low or "codex" in low:
        return "codex"
    if "antigravity-cli" in low or "/agy" in low:
        return "agy"
    if "antigravity" in low:
        return "antigravity"
    try:
        candidates = _recent_jsonl(root, "*.jsonl")[:4]
    except Exception:
        candidates = []
    for path, _mtime, _mtime_ns, _size in candidates:
        try:
            for row in list(_records(path, sampled=True))[:24]:
                event = str(row.get("type") or "")
                if event in ("session_meta", "response_item"):
                    return "codex"
                if row.get("sessionId") and row.get("message"):
                    return "claude"
                if event in ("USER_INPUT", "PLANNER_RESPONSE"):
                    return "agy"
        except Exception:
            continue
    return "generic"


def _custom_scan_path_id(path: str) -> str:
    return hashlib.sha1(_norm(path).encode("utf-8", "replace")).hexdigest()[:20]


def _customize_scan_rows(rows: list[dict], spec: dict, adapter: str) -> list[dict]:
    out: list[dict] = []
    root_id = str(spec.get("id") or "")
    root_path = str(spec.get("rootPath") or "")
    label = str(spec.get("label") or "").strip()
    for original in rows or []:
        row = dict(original)
        path = str(row.get("path") or "")
        if not path:
            continue
        fp = _custom_scan_path_id(path)
        row["nativeSessionId"] = str(row.get("sourceId") or "")
        row["sourceId"] = fp
        row["sourceType"] = "custom_scan"
        row["key"] = f"custom_scan:{fp}"
        row["scanRootId"] = root_id
        row["scanRootPath"] = root_path
        row["scanAdapter"] = adapter
        if label:
            row["scanRootLabel"] = label
        out.append(row)
    return out


def _scan_custom_session_root(spec: dict, storage: Any) -> list[dict]:
    from . import context_index_store

    root_id = str(spec.get("id") or "")
    root = Path(str(spec.get("rootPath") or ""))
    rows: list[dict] = []
    error = ""
    try:
        if not root.is_dir():
            raise OSError("扫描目录不存在")
        default_hit = any(
            p.is_dir() and _norm(str(p)) == _norm(str(root))
            for p in _default_roots().values()
        )
        if default_hit:
            error = "该目录已由内置客户端扫描覆盖"
        else:
            adapter = _detect_custom_scan_adapter(root, str(spec.get("harness") or "auto"))
            if adapter in ("codex", "claude", "antigravity", "agy"):
                rows = _scan_jsonl(root, adapter)
            else:
                rows = _scan_generic_jsonl(root, "custom:" + root_id, harness="custom")
            rows = _customize_scan_rows(rows, spec, adapter)
    except Exception as exc:
        error = str(exc)[:300]
        rows = []
    try:
        context_index_store.mark_scan_root_result(storage, root_id, len(rows), error)
        if not error:
            context_index_store.delete_discovered_by_scan_root(storage, root_id)
    except Exception:
        pass
    return rows


def invalidate_sources_cache(storage: Any, repo_root: str = "") -> None:
    cache_key = (id(storage), _norm(repo_root))
    with _CACHE_LOCK:
        _SOURCES_CACHE.pop(cache_key, None)


def scan_custom_root_now(storage: Any, spec: dict, repo_root: str = "") -> dict:
    """Index one user-added root immediately; full-machine reconciliation stays background."""
    from . import context_index_store

    rows = _scan_custom_session_root(spec, storage)
    root_id = str(spec.get("id") or "")
    context_index_store.delete_discovered_by_scan_root(storage, root_id)
    if rows and hasattr(storage, "upsert_discovered_sessions"):
        storage.upsert_discovered_sessions(rows)
    invalidate_sources_cache(storage, repo_root)
    current = next((r for r in context_index_store.list_scan_roots(storage) if str(r.get("id") or "") == root_id), {})
    return {
        "count": len(rows),
        "error": str(current.get("lastError") or ""),
        "lastScanAt": str(current.get("lastScanAt") or ""),
    }


def _custom_scan_detail(storage: Any, sid: str, limit: int) -> dict:
    from . import context_index_store

    source_key = f"custom_scan:{sid}"
    payload = context_index_store.get_discovered_payload(storage, source_key)
    path_text = str(payload.get("path") or "")
    if not payload or not path_text:
        return {"ok": False, "error": f"未找到自定义扫描会话 {sid}"}
    path = Path(path_text)
    root_id = str(payload.get("scanRootId") or "")
    roots = context_index_store.list_scan_roots(storage)
    spec = next((r for r in roots if str(r.get("id") or "") == root_id), None)
    root_path = Path(str((spec or {}).get("rootPath") or payload.get("scanRootPath") or ""))
    if not root_path or not _contains_path(str(path), str(root_path)):
        return {"ok": False, "error": "自定义扫描文件不在已登记扫描目录内"}
    if path.suffix.lower() != ".jsonl" or not path.is_file():
        return {"ok": False, "error": "自定义扫描会话文件不存在或不是 JSONL"}
    adapter = str(payload.get("scanAdapter") or "generic")
    if adapter in ("codex", "claude", "antigravity", "agy"):
        profile = _read_native_jsonl(path, adapter, limit=limit, sampled=False)
    else:
        profile = _read_generic_jsonl(path, limit=limit, sampled=False)
    source = {k: v for k, v in payload.items() if not str(k).startswith("_")}
    source["title"] = profile.get("title") or source.get("title") or sid
    source["cwd"] = profile.get("cwd") or source.get("cwd") or ""
    return _detail_result(
        source, profile.get("messages") or [], "custom-jsonl", limit=limit,
        total=int(profile.get("messageCount") or 0),
    )


def _scan_jsonl(root: Path, adapter: str) -> list[dict]:
    is_agy = adapter in ("antigravity", "agy")
    pattern = "*/.system_generated/logs/transcript.jsonl" if is_agy else "*.jsonl"
    harness = "claude-code" if adapter == "claude" else adapter
    recent = _recent_jsonl(root, pattern, recursive=not is_agy)[:_SCAN_LIMIT]
    out: list[dict] = []
    misses: list[tuple[Path, float, int, int]] = []
    with _CACHE_LOCK:
        for path, mtime, mtime_ns, size in recent:
            hit = _JSONL_PROFILE_CACHE.get((adapter, str(path)))
            if hit is not None and hit[0] == mtime_ns and hit[1] == size:
                if hit[2] is not None:
                    out.append(hit[2])
            else:
                misses.append((path, mtime, mtime_ns, size))

    if not misses:
        out.sort(key=lambda row: row["updatedTs"], reverse=True)
        return out

    new_entries: list[tuple[tuple[str, str], tuple[int, int, dict[str, Any] | None]]] = []

    def _parse_one(entry: tuple[Path, float, int, int]):
        path, mtime, mtime_ns, size = entry
        try:
            profile = _read_native_jsonl(path, adapter, limit=6, sampled=True)
            if profile["subagent"] or not profile["messageCount"]:
                return ((adapter, str(path)), (mtime_ns, size, None)), None
            sid = profile["sessionId"]
            effective_mtime = max(mtime, float(profile.get("lastTs") or 0.0))
            item = _source_item(
                f"local_{adapter}", sid, harness, title=profile["title"] or f"{_HARNESS_LABELS[harness]} {sid[:8]}",
                cwd=profile["cwd"], path=str(path), model=profile.get("model") or "", status="native", taskId=0,
                messageCount=profile["messageCount"], messageCountExact=size <= _SAMPLE_BYTES * 2,
                preview=_clip(_redact_secrets(profile["messages"][-1]["content"]), 180),
                updatedAt=_iso_ts(effective_mtime), updatedTs=effective_mtime,
                _userSamples=profile["userSamples"], _paths=profile["paths"],
            )
            return ((adapter, str(path)), (mtime_ns, size, item)), item
        except OSError:
            # 正在轮换的客户端日志下次扫描会重新出现。
            return None, None

    if len(misses) <= 2:
        parsed = [_parse_one(m) for m in misses]
    else:
        with ThreadPoolExecutor(max_workers=min(8, len(misses))) as pool:
            parsed = list(pool.map(_parse_one, misses))

    for cache_pair, item in parsed:
        if cache_pair is not None:
            new_entries.append(cache_pair)
        if item is not None:
            out.append(item)

    if new_entries:
        with _CACHE_LOCK:
            if len(_JSONL_PROFILE_CACHE) > _JSONL_CACHE_MAX:
                _JSONL_PROFILE_CACHE.clear()
            for key, val in new_entries:
                _JSONL_PROFILE_CACHE[key] = val
    out.sort(key=lambda row: row["updatedTs"], reverse=True)
    return out


def _board_message(row: dict) -> dict | None:
    content = str(row.get("content") or "").strip()
    kind = str(row.get("kind") or "text")
    if not content or kind in ("thought", "reasoning"):
        return None
    return _message(str(row.get("role") or "system"), content, row.get("created_at"), kind)


def _scan_board_chats(storage: Any, task_id: int | None = None) -> list[dict]:
    if not storage or not hasattr(storage, "list_chat_sessions"):
        return []
    out = []
    sessions = storage.list_chat_sessions(task_id=task_id, limit=100 if task_id else _SCAN_LIMIT)
    for row in sessions:
        cid = int(row.get("id") or 0)
        tail = storage.list_chat_messages(cid, limit=16)
        role_messages = list(filter(None, map(_board_message, tail)))
        last = next((m["content"] for m in reversed(role_messages) if m["role"] in ("user", "assistant")), "")
        harness = str(row.get("harness") or "cli")
        uts = _parse_ts(row.get("updated_at") or row.get("created_at"))
        out.append(_source_item(
            "board_chat", str(cid), harness, title=str(row.get("title") or f"Chat #{cid}"), cwd=str(row.get("cwd") or ""),
            origin="gateway", model=str(row.get("model") or ""), status=str(row.get("status") or ""),
            taskId=int(row.get("task_id") or 0), messageCount=len(role_messages),
            messageCountExact=len(tail) < 16,
            preview=_clip(_redact_secrets(last), 180), updatedAt=_iso_ts(uts), updatedTs=uts,
            _nativeId=str(row.get("acp_session_id") or ""),
            _userSamples=[_clip(_redact_secrets(m["content"]), 1800) for m in role_messages if m["role"] == "user"][-4:],
        ))
    return out


def _devin_messages(con: sqlite3.Connection, sid: str, sample: bool = False):
    order = "DESC LIMIT 32" if sample else "ASC"
    roles = "AND CASE WHEN json_valid(chat_message) THEN json_extract(chat_message, '$.role') END IN ('user','assistant') " if sample else ""
    rows = con.execute(
        "SELECT chat_message, created_at FROM message_nodes WHERE session_id = ? "
        f"{roles}ORDER BY row_id {order}", (sid,),
    )
    if sample:
        rows = reversed(list(rows))
    for row in rows:
        body = _object(row["chat_message"])
        role = body.get("role")
        content = _extract_text_content(body.get("content")).strip()
        if role in ("user", "assistant") and content:
            yield _message(role, content, row["created_at"])


def _opencode_messages(con: sqlite3.Connection, sid: str, sample: bool = False):
    if sample:
        rows = list(con.execute(
            "SELECT id, data, time_created FROM message WHERE session_id = ? ORDER BY time_created DESC, id DESC LIMIT 24",
            (sid,),
        ))[::-1]
        if not rows:
            return
        # 只查已选消息的文本，避免扫描该会话的完整工具日志。
        placeholders = ",".join("?" for _ in rows)
        part_rows = con.execute(
            f"SELECT message_id, data FROM part WHERE message_id IN ({placeholders}) ORDER BY time_created, id",
            [row["id"] for row in rows],
        )
    else:
        rows = con.execute("SELECT id, data, time_created FROM message WHERE session_id = ? ORDER BY time_created, id", (sid,))
        part_rows = con.execute("SELECT message_id, data FROM part WHERE session_id = ? ORDER BY time_created, id", (sid,))
    parts_by_message: dict[str, list[str]] = {}
    for part_row in part_rows:
        part = _object(part_row["data"])
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            parts_by_message.setdefault(part_row["message_id"], []).append(part["text"])
    for row in rows:
        role = _object(row["data"]).get("role")
        content = "\n".join(parts_by_message.get(row["id"], [])).strip()
        if role in ("user", "assistant") and content:
            yield _message(role, content, row["time_created"])


_SQLITE_ADAPTERS = {
    "devin": ("sessions", "working_directory", "created_at", "last_activity_at", "hidden", _devin_messages),
    "opencode": ("session", "directory", "time_created", "time_updated", "time_archived", _opencode_messages),
}


def _sqlite_fingerprint(path: Path) -> tuple[int, int, int, int]:
    st = path.stat()
    wal = Path(str(path) + "-wal")
    try:
        wst = wal.stat()
        return (st.st_mtime_ns, st.st_size, wst.st_mtime_ns, wst.st_size)
    except OSError:
        return (st.st_mtime_ns, st.st_size, 0, 0)


def _batch_devin_samples(con: sqlite3.Connection, sids: list[str]) -> dict[str, list[dict]]:
    if not sids:
        return {}
    # 按 (session_id, node_id) 索引逐会话取尾部 24 行，避免全表扫描 + json_extract 窗口排序（13 万行下 5.3s → 0.15s）。
    cols = {r["name"] for r in con.execute("PRAGMA table_info(message_nodes)")}
    order_col = "node_id" if "node_id" in cols else "row_id"
    sql = f"SELECT chat_message, created_at FROM message_nodes WHERE session_id = ? ORDER BY {order_col} DESC LIMIT 24"
    by_sid: dict[str, list[dict]] = {}
    for sid in sids:
        items: list[dict] = []
        for row in con.execute(sql, (sid,)):
            body = _object(row["chat_message"])
            role = body.get("role")
            if role not in ("user", "assistant"):
                continue
            content = _extract_text_content(body.get("content")).strip()
            if content:
                items.append(_message(role, content, row["created_at"]))
        if items:
            items.reverse()
            by_sid[str(sid)] = items
    return by_sid


def _batch_opencode_samples(con: sqlite3.Connection, sids: list[str]) -> dict[str, list[dict]]:
    if not sids:
        return {}
    # 走 message_session_time_created_id_idx 索引按会话取最近 16 条，避免全表窗口排序。
    msg_sql = "SELECT id, data, time_created FROM message WHERE session_id = ? ORDER BY time_created DESC, id DESC LIMIT 16"
    msg_rows: list[tuple[str, Any]] = []
    for sid in sids:
        rows_for_sid = list(con.execute(msg_sql, (sid,)))
        rows_for_sid.reverse()
        for r in rows_for_sid:
            msg_rows.append((str(sid), r))
    if not msg_rows:
        return {}
    msg_ids = [r["id"] for _, r in msg_rows]
    parts_by_message: dict[str, list[str]] = {}
    # Chunk IN clause under SQLite's default 999 host parameter limit.
    for start in range(0, len(msg_ids), 800):
        chunk = msg_ids[start:start + 800]
        ph = ",".join("?" for _ in chunk)
        for part_row in con.execute(
            f"SELECT message_id, data FROM part WHERE message_id IN ({ph}) ORDER BY time_created, id",
            chunk,
        ):
            part = _object(part_row["data"])
            if part.get("type") == "text" and isinstance(part.get("text"), str):
                parts_by_message.setdefault(part_row["message_id"], []).append(part["text"])
    by_sid: dict[str, list[dict]] = {}
    for sid, row in msg_rows:
        role = _object(row["data"]).get("role")
        content = "\n".join(parts_by_message.get(row["id"], [])).strip()
        if role in ("user", "assistant") and content:
            by_sid.setdefault(sid, []).append(_message(role, content, row["time_created"]))
    return by_sid


def _scan_sqlite(path: Path, harness: str) -> list[dict]:
    if not path.is_file():
        return []
    try:
        fp = _sqlite_fingerprint(path)
    except OSError:
        return []
    cache_key = (harness, str(path))
    with _CACHE_LOCK:
        hit = _SQLITE_SCAN_CACHE.get(cache_key)
        if hit is not None and hit[0] == fp:
            return list(hit[1])

    table, cwd_col, created, updated, hidden, read_messages = _SQLITE_ADAPTERS[harness]
    con = None
    try:
        con = _open_ro_sqlite(path)
        columns = {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}
        model = "model" if "model" in columns else "''"
        visible = f"WHERE COALESCE({hidden}, 0) = 0" if hidden in columns else ""
        order = f"COALESCE({updated}, {created})" if updated in columns else created
        rows = con.execute(
            f"SELECT id, {cwd_col} AS cwd, title, {order} AS updated, {model} AS model "
            f"FROM {table} {visible} ORDER BY {order} DESC LIMIT ?", (_SCAN_LIMIT,),
        ).fetchall()
        sids = [str(row["id"] or "") for row in rows if row["id"]]
        batch_msgs: dict[str, list[dict]] = {}
        try:
            if harness == "devin":
                batch_msgs = _batch_devin_samples(con, sids)
            elif harness == "opencode":
                batch_msgs = _batch_opencode_samples(con, sids)
        except sqlite3.Error:
            batch_msgs = {}
        out = []
        for row in rows:
            sid = str(row["id"] or "")
            if batch_msgs or harness in ("devin", "opencode"):
                messages = batch_msgs.get(sid, [])
            else:
                try:
                    messages = list(read_messages(con, sid, True))
                except sqlite3.Error:
                    messages = []
            uts = _parse_ts(row["updated"])
            user_samples = [_clip(_redact_secrets(m["content"]), 1800) for m in messages if m["role"] == "user"][-4:]
            out.append(_source_item(
                f"local_{harness}", sid, harness, title=str(row["title"] or "") or (user_samples[0] if user_samples else sid),
                cwd=str(row["cwd"] or ""), model=str(row["model"] or ""), status="native", taskId=0,
                messageCount=len(messages), messageCountExact=False,
                preview=_clip(_redact_secrets(messages[-1]["content"]), 180) if messages else "",
                updatedAt=_iso_ts(uts), updatedTs=uts, _userSamples=user_samples,
            ))
        with _CACHE_LOCK:
            _SQLITE_SCAN_CACHE[cache_key] = (fp, out)
        return out
    except sqlite3.Error:
        return []
    finally:
        if con:
            con.close()


def _normalized_text(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).casefold()


def _title_terms(value: str) -> set[str]:
    words = set(re.findall(r"[a-z][a-z0-9_.-]{2,}", value)) - {"task", "agent", "fix", "the", "and", "for"}
    for chars in re.findall(r"[\u3400-\u9fff]+", value):
        words.update(chars[i:i + 2] for i in range(len(chars) - 1))
    return words - {"修复", "优化", "实现", "任务", "更新", "功能"}


def _title_matches(task_title: str, candidates: list[str]) -> bool:
    task_text = _normalized_text(task_title)
    compact = re.sub(r"[\W_]+", "", task_text)
    if len(compact) >= 6 and any(compact in re.sub(r"[\W_]+", "", _normalized_text(s)) for s in candidates):
        return True
    terms = _title_terms(task_text)
    if len(terms) < 4:
        return False
    return any(len(terms & _title_terms(_normalized_text(s))) >= max(4, len(terms) * 0.67) for s in candidates)


def _scope_matches(task: dict, source: dict, repo_root: str, candidates: list[str]) -> bool:
    corpus = _normalized_text("\n".join([*candidates, *sorted(source.get("_paths") or [])])).replace("\\", "/")
    for path in task.get("scope") or []:
        relative = _norm(path)
        if _contains_path(path, repo_root):
            relative = relative[len(_norm(repo_root).rstrip("/")) + 1:]
        if len(relative) < 8 or ("/" not in relative and "." not in relative):
            continue
        # 保留前导斜杠：既匹配相对 Scope，也匹配会话中提到的绝对路径。
        if re.search(rf"(?<![\w.-]){re.escape(_normalized_text(relative))}(?![\w.-])", corpus):
            return True
    return False


def _prepare_task_match_ctx(task: dict, repo_root: str) -> dict | None:
    tid = int(task.get("id") or 0)
    if not tid:
        return None
    task_text = _normalized_text(task.get("title") or "")
    compact = re.sub(r"[\W_]+", "", task_text)
    terms = _title_terms(task_text)
    norm_root = _norm(repo_root)
    norm_root_prefix = norm_root.rstrip("/") + "/"
    scope_pats: list[re.Pattern[str]] = []
    for path in task.get("scope") or []:
        relative = _norm(path)
        if _contains_path(path, repo_root):
            relative = relative[len(norm_root_prefix):]
        if len(relative) < 8 or ("/" not in relative and "." not in relative):
            continue
        scope_pats.append(re.compile(rf"(?<![\w.-]){re.escape(_normalized_text(relative))}(?![\w.-])"))
    worktree = str(task.get("worktree") or "")
    owner_family = client_family(
        task.get("active_harness") or task.get("activeHarness"),
        (task.get("client") or {}).get("harness"),
        actor=task.get("agent"),
    )
    created_ts = _parse_ts(task.get("created_at") or task.get("createdAt"))
    closed_ts = _parse_ts(task.get("closed_at") or task.get("closedAt"))
    return {
        "tid": tid,
        "compact": compact,
        "terms": terms,
        "min_terms": max(4, len(terms) * 0.67) if len(terms) >= 4 else 0,
        "soft_terms": max(3, len(terms) * 0.35) if len(terms) >= 4 else 0,
        "owner_family": owner_family,
        "created_ts": created_ts,
        "closed_ts": closed_ts,
        "id_head_re": re.compile(rf"^\s*#{tid}(?!\d)"),
        "ref_re": re.compile(rf"(?:\btask\s*|任务\s*)#?\s*{tid}(?!\d)|\bboardq(?:\.py)?\s+show\s+{tid}(?!\d)", re.IGNORECASE),
        "scope_pats": scope_pats,
        "worktree": worktree,
        "has_distinct_worktree": bool(worktree and _norm(worktree) != norm_root),
    }


def _source_match_prep(source: dict) -> dict:
    prep = source.get("_matchPrep")
    if prep is not None:
        return prep
    title = str(source.get("title") or "")
    candidates = [title, *source.get("_userSamples", [])]
    norm_cands = [_normalized_text(s) for s in candidates]
    compact_cands = [re.sub(r"[\W_]+", "", s) for s in norm_cands]
    term_cands = [_title_terms(s) for s in norm_cands]
    scope_corpus = _normalized_text("\n".join([*candidates, *sorted(source.get("_paths") or [])])).replace("\\", "/")
    search_corpus = _normalized_text(" ".join([
        title,
        str(source.get("harness") or ""), str(source.get("harnessLabel") or ""),
        str(source.get("cwd") or ""), str(source.get("preview") or ""), str(source.get("sourceId") or ""),
        *source.get("_userSamples", []), f"#{source['taskId']}" if source.get("taskId") else "",
    ]))
    prep = {
        "title": title,
        "search_corpus": search_corpus,
        "norm_cands": norm_cands,
        "compact_cands": compact_cands,
        "term_cands": term_cands,
        "scope_corpus": scope_corpus,
    }
    source["_matchPrep"] = prep
    return prep


def _task_match(task: dict, source: dict, repo_root: str, ctx: dict | None = None) -> dict | None:
    tid, linked = int(task.get("id") or 0), int(source.get("taskId") or 0)
    if linked:
        return {"level": "linked", "reasons": ["linked-task"]} if linked == tid else None
    if not tid or source["projectMatch"] == "other":
        return None
    if ctx is None:
        ctx = _prepare_task_match_ctx(task, repo_root)
    if ctx is None:
        return None
    prep = _source_match_prep(source)
    exact_id = bool(ctx["id_head_re"].match(prep["title"]) or any(ctx["ref_re"].search(s) for s in prep["norm_cands"]))
    compact = ctx["compact"]
    exact_title = bool(len(compact) >= 6 and any(compact in c for c in prep["compact_cands"]))
    if not exact_title and ctx["min_terms"]:
        terms = ctx["terms"]
        min_terms = ctx["min_terms"]
        exact_title = any(len(terms & tc) >= min_terms for tc in prep["term_cands"])
    scope = any(pat.search(prep["scope_corpus"]) for pat in ctx["scope_pats"])
    cwd = str(source.get("cwd") or "")
    same_worktree = bool(ctx["has_distinct_worktree"] and _contains_path(cwd, ctx["worktree"]))
    src_ts = float(source.get("updatedTs") or _parse_ts(source.get("updatedAt")) or 0.0)
    win_start = (ctx["created_ts"] - 900.0) if ctx.get("created_ts") else 0.0
    win_end = (ctx["closed_ts"] + 900.0) if ctx.get("closed_ts") else (time.time() + 900.0)
    same_harness_window = bool(
        source.get("matchesProject")
        and ctx.get("owner_family")
        and ctx["owner_family"] != "other"
        and source.get("clientFamily") == ctx["owner_family"]
        and int(source.get("messageCount") or 0) > 0
        and src_ts > 0.0
        and (win_start <= src_ts <= win_end)
    )
    soft_title = bool(
        same_harness_window and ctx.get("soft_terms")
        and any(len(ctx["terms"] & tc) >= ctx["soft_terms"] for tc in prep["term_cands"])
    )
    reasons = [name for name, hit in (
        ("task-reference", exact_id), ("title", exact_title or soft_title), ("scope", scope),
        ("worktree", same_worktree), ("same-harness-window", same_harness_window), ("project", source["matchesProject"]),
    ) if hit]
    if exact_id or exact_title or (scope and same_worktree) or (same_harness_window and (soft_title or scope)):
        return {"level": "likely", "reasons": reasons}
    if scope or same_worktree or same_harness_window:
        return {"level": "possible", "reasons": reasons}
    return None


def _set_project_match(source: dict, root: str, worktree: str, tid: int) -> None:
    cwd = str(source.get("cwd") or "")
    verified = (
        (tid > 0 and source.get("taskId") == tid)
        or _project_match(cwd, root)
        or _contains_path(cwd, worktree)
        or any(_project_match(path, root) or _contains_path(path, worktree) for path in source.get("_paths") or ())
    )
    source["matchesProject"] = verified
    source["projectMatch"] = "confirmed" if verified else ("other" if cwd and root else "unknown")


def _decode_dsh_cwd(dirname: str) -> str:
    raw = str(dirname or "").strip()
    if not (raw.startswith("--") and raw.endswith("--")) or len(raw) <= 4:
        return ""
    inner = raw[2:-2]
    parts = [p for p in inner.split("-") if p]
    if not parts:
        return ""
    if len(parts[0]) == 1 and parts[0].isalpha() and os.name == "nt":
        drive = parts[0].upper() + ":"
        rest = parts[1:]
        cur = Path(drive + "/")
        # Reconstruct segments greedily against real directories so hyphenated names like
        # "my-project-repo" stay intact when present on disk.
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
    return "/" + "/".join(parts)


_NODE_BATCH_DSH_SCRIPT = (
    "const fs=require('fs'),z=require('zlib');"
    "if(typeof z.zstdDecompressSync!=='function')process.exit(2);"
    "const paths=JSON.parse(fs.readFileSync(0,'utf8'));"
    "const m=Buffer.from([0x28,0xb5,0x2f,0xfd]);"
    "const wrap=/^<(?:system-reminder|environment_context|user_instructions)/i;"
    "const txt=v=>{if(typeof v==='string')return v;if(Array.isArray(v))return v.map(txt).filter(Boolean).join('\\n');"
    "if(v&&typeof v==='object'){if(typeof v.text==='string')return v.text;if(v.content)return txt(v.content);}return '';};"
    "const out={};"
    "for(const p of paths){try{"
    "const b=fs.readFileSync(p);let o=0,chunks=[],tot=0;"
    "while(o<b.length&&tot<2000000){const n=b.indexOf(m,o+4);const f=n===-1?b.subarray(o):b.subarray(o,n);"
    "try{const d=z.zstdDecompressSync(f);chunks.push(d);tot+=d.length;}catch(e){}if(n===-1)break;o=n;}"
    "const s=Buffer.concat(chunks).toString('utf8',0,Math.min(tot,2000000));"
    "let cwd='',title='',firstU='',lastPreview='',count=0;"
    "for(const ln of s.split(/\\r?\\n/)){if(!ln||ln[0]!=='{')continue;let r;try{r=JSON.parse(ln);}catch(e){continue;}"
    "const t=r.type||'';if(t==='session'){if(r.cwd)cwd=String(r.cwd);continue;}"
    "if(t==='session/title'){const tt=(r.data&&r.data.title)||r.title||'';if(tt)title=String(tt).trim();continue;}"
    "const d=(r.data&&typeof r.data==='object')?r.data:{};"
    "if(t==='user/message'){const k=((d.source&&d.source.kind)||'user').toLowerCase();if(k&&k!=='user')continue;"
    "const u=txt(d.content).trim();if(!u||wrap.test(u))continue;count++;if(!firstU)firstU=u.slice(0,180);lastPreview=u.slice(0,160);}"
    "else if(t==='assistant/message'){const inner=(d.message&&typeof d.message==='object')?d.message:d;"
    "const c=txt(inner.content).trim();if(c){count++;lastPreview=c.slice(0,160);}}}"
    "out[p]={cwd:cwd.replace(/\\\\/g,'/'),title:title||firstU.slice(0,120),preview:lastPreview,messageCount:count};"
    "}catch(e){}}"
    "process.stdout.write(JSON.stringify(out));"
)


def _batch_extract_dsh_zstd(paths: list[Path]) -> dict[str, dict[str, Any]]:
    """一次性在单个 Node 进程里批量解压全部缺失的 .zstd 会话，避免逐文件起子进程耗时 10s+。"""
    if not paths:
        return {}
    node_bin = shutil.which("node")
    if not node_bin:
        return {}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [node_bin, "-e", _NODE_BATCH_DSH_SCRIPT],
            input=json.dumps([str(p) for p in paths], ensure_ascii=False).encode("utf-8"),
            capture_output=True,
            timeout=15,
            creationflags=flags,
        )
        if proc.returncode == 0 and proc.stdout:
            data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
            if isinstance(data, dict):
                return data
    except (OSError, subprocess.SubprocessError, ValueError):
        _LOG.debug("Batch dsh zstd scan fell back to per-file extraction")
    return {}


def _scan_dsh(root: Path, adapter: str = "dsh") -> list[dict]:
    from . import context_enricher

    if not root.is_dir():
        return []
    entries: list[tuple[Path, str, str, float, int, int]] = []
    try:
        for proj_dir in root.iterdir():
            if not proj_dir.is_dir():
                continue
            cwd = _decode_dsh_cwd(proj_dir.name)
            for sess_dir in proj_dir.iterdir():
                if not sess_dir.is_dir():
                    continue
                sid = sess_dir.name
                if not _VALID_FILE_ID.fullmatch(sid):
                    continue
                session_file = None
                for cand_name in ("session.v4.jsonl.zstd", "session.jsonl", "session.v4.jsonl"):
                    cand = sess_dir / cand_name
                    if cand.is_file():
                        session_file = cand
                        break
                if session_file is None:
                    try:
                        session_file = next((p for p in sess_dir.iterdir() if p.is_file() and ".jsonl" in p.name), None)
                    except OSError:
                        session_file = None
                if session_file is None:
                    continue
                try:
                    st = session_file.stat()
                except OSError:
                    continue
                entries.append((session_file, sid, cwd, st.st_mtime, st.st_mtime_ns, st.st_size))
    except OSError:
        return []
    entries.sort(key=lambda item: item[3], reverse=True)
    out: list[dict] = []
    misses: list[tuple[Path, str, str, float, int, int]] = []
    with _CACHE_LOCK:
        for item in entries[:_SCAN_LIMIT]:
            session_file, _, _, _, mtime_ns, size = item
            hit = _JSONL_PROFILE_CACHE.get(("dsh", str(session_file)))
            if hit is not None and hit[0] == mtime_ns and hit[1] == size:
                if hit[2] is not None:
                    out.append(hit[2])
            else:
                misses.append(item)

    zstd_misses = [item[0] for item in misses if item[0].suffix.lower() in (".zstd", ".zst")]
    batched = _batch_extract_dsh_zstd(zstd_misses)

    new_entries: list[tuple[tuple[str, str], tuple[int, int, dict[str, Any] | None]]] = []
    for session_file, sid, fallback_cwd, mtime, mtime_ns, size in misses:
        prof = batched.get(str(session_file))
        if prof is not None:
            cwd = prof.get("cwd") or fallback_cwd
            title = prof.get("title") or f"DeepSeek Session {sid[:8]}"
            msg_count = int(prof.get("messageCount") or 0)
            preview = _clip(prof.get("preview") or f"dsh session ({session_file.name})", 140)
        else:
            prof = context_enricher.extract_dsh_profile(session_file, limit=24)
            cwd = prof.get("cwd") or fallback_cwd
            title = prof.get("title") or f"DeepSeek Session {sid[:8]}"
            msg_count = int(prof.get("messageCount") or 0)
            msgs = prof.get("messages") or []
            preview = _clip((msgs[-1].get("content") if msgs else "") or f"dsh session ({session_file.name})", 140)
        row = _source_item(
            "local_dsh", sid, "deepseek-harness",
            title=title, cwd=cwd, origin="native",
            updatedTs=mtime, updatedAt=_iso_ts(mtime),
            messageCount=msg_count, preview=preview,
            _nativeId=sid, _paths={cwd} if cwd else set(),
        )
        out.append(row)
        new_entries.append((("dsh", str(session_file)), (mtime_ns, size, row)))

    if new_entries:
        with _CACHE_LOCK:
            for k, v in new_entries:
                _JSONL_PROFILE_CACHE[k] = v
    out.sort(key=lambda r: float(r.get("updatedTs") or 0.0), reverse=True)
    return out


def _dsh_detail(root: Path, sid: str, limit: int) -> dict:
    from . import context_enricher

    if not _VALID_FILE_ID.fullmatch(sid) or not root.is_dir():
        return {"ok": False, "error": f"DeepSeek 会话不存在: {sid}"}
    target_file: Path | None = None
    cwd = ""
    try:
        for proj_dir in root.iterdir():
            if not proj_dir.is_dir():
                continue
            cand_dir = proj_dir / sid
            if not cand_dir.is_dir():
                continue
            cwd = _decode_dsh_cwd(proj_dir.name)
            for p in cand_dir.iterdir():
                if p.is_file() and ".jsonl" in p.name:
                    target_file = p
                    break
            if target_file is not None:
                break
    except OSError:
        pass
    if target_file is None:
        return {"ok": False, "error": f"未找到 DeepSeek 会话记录: {sid}"}
    prof = context_enricher.extract_dsh_profile(target_file, limit=limit)
    real_cwd = prof.get("cwd") or cwd
    source = _source_item(
        "local_dsh", sid, "deepseek-harness",
        title=prof.get("title") or f"DeepSeek Session {sid[:8]}", cwd=real_cwd, origin="native",
        updatedTs=target_file.stat().st_mtime,
    )
    msgs = prof.get("messages") or []
    if msgs:
        return _detail_result(
            source, msgs,
            "dsh-zstd" if target_file.suffix.lower() in (".zstd", ".zst") else "native-jsonl",
            limit=limit, total=int(prof.get("messageCount") or len(msgs)),
        )
    fallback_msgs = [_message(
        "system",
        f"DeepSeek Harness (dsh) 原生会话存档位于 `{target_file}`。可直接通过 `dsh --profile headless --session-id {sid}` 或 ACP `session/load` 续接此会话。",
        target_file.stat().st_mtime,
    )]
    return _detail_result(source, fallback_msgs, "dsh-session-index", limit=limit, total=1, exact=False)


def _collect_sources(storage: Any, roots: dict[str, Path], repo_root: str = "") -> list[dict]:
    from . import harness_indexer

    sources = _scan_board_chats(storage)
    tasks: list[tuple[Any, Any, str]] = []
    for adapter in ("codex", "claude", "antigravity", "agy"):
        if roots.get(adapter):
            tasks.append((_scan_jsonl, roots[adapter], adapter))
    if roots.get("dsh"):
        tasks.append((_scan_dsh, roots["dsh"], "dsh"))
    for adapter in _SQLITE_ADAPTERS:
        if path := roots.get(adapter + "_db"):
            tasks.append((_scan_sqlite, path, adapter))
    if roots.get("workbuddy_db") or roots.get("codebuddy"):
        tasks.append((lambda r, _a: harness_indexer.scan_codebuddy_workbuddy(r), roots, "workbuddy"))
    if roots.get("trae"):
        tasks.append((lambda r, _a: harness_indexer.scan_trae(r), roots, "trae"))
    if roots.get("gemini_cli"):
        tasks.append((lambda r, _a: harness_indexer.scan_gemini_cli(r), roots, "gemini"))
    if repo_root:
        tasks.append((lambda rr, _a: harness_indexer.scan_aider(rr), repo_root, "aider"))
    try:
        from . import context_index_store
        custom_specs = context_index_store.list_scan_roots(storage, enabled_only=True) if storage else []
    except Exception:
        custom_specs = []
    for spec in custom_specs:
        tasks.append((lambda sp, _a: _scan_custom_session_root(sp, storage), spec, "custom_scan"))
    if len(tasks) <= 1:
        for fn, arg, adapter in tasks:
            sources.extend(fn(arg, adapter))
        return sources
    with ThreadPoolExecutor(max_workers=min(6, len(tasks))) as pool:
        futures = [pool.submit(fn, arg, adapter) for fn, arg, adapter in tasks]
        for fut in futures:
            sources.extend(fut.result())
    return sources


def _stored_sources_snapshot(storage: Any, *, max_rows: int = 1200) -> list[dict]:
    if not storage or not hasattr(storage, "query_discovered_sessions"):
        return []
    rows: list[dict] = []
    page = 1
    try:
        while len(rows) < max_rows:
            res = storage.query_discovered_sessions(page=page, page_size=min(120, max_rows - len(rows)))
            items = [dict(item) for item in (res.get("items") or []) if isinstance(item, dict)]
            if not items:
                break
            rows.extend(items)
            total = int(res.get("total") or 0)
            if len(rows) >= total or len(items) < int(res.get("pageSize") or 120):
                break
            page += 1
    except Exception:
        _LOG.exception("Failed to read stored client session index")
        return []
    return rows


def _refresh_sources_sync(storage: Any, repo_root: str, cache_key: tuple[int, str], roots: dict[str, Path] | None) -> list[dict]:
    rows = _collect_sources(storage, roots if roots is not None else _default_roots(), repo_root=repo_root)
    if hasattr(storage, "upsert_discovered_sessions"):
        fp = tuple((str(r.get("key") or ""), float(r.get("updatedTs") or 0.0), int(r.get("messageCount") or 0)) for r in rows)
        with _CACHE_LOCK:
            need_upsert = roots is not None or _UPSERT_FINGERPRINTS.get(id(storage)) != fp
        if need_upsert:
            try:
                storage.upsert_discovered_sessions(rows, replace_native=roots is None)
            except Exception:
                _LOG.exception("Failed to persist refreshed client session index")
            else:
                with _CACHE_LOCK:
                    _UPSERT_FINGERPRINTS[id(storage)] = fp
    if roots is None:
        with _CACHE_LOCK:
            now = time.monotonic()
            for key, hit in list(_SOURCES_CACHE.items()):
                if now - hit[0] >= _CACHE_STALE_MAX_SEC:
                    del _SOURCES_CACHE[key]
            _SOURCES_CACHE[cache_key] = (now, rows)
    return rows


def warm_sources_cache(storage: Any, repo_root: str = "") -> None:
    """Kick off background discovery warm-up so first UI context open is instant."""
    cache_key = (id(storage), _norm(repo_root))
    _trigger_background_refresh(storage, repo_root, cache_key)


def _trigger_background_refresh(storage: Any, repo_root: str, cache_key: tuple[int, str]) -> None:
    with _CACHE_LOCK:
        if cache_key in _SOURCES_REFRESHING:
            return
        _SOURCES_REFRESHING.add(cache_key)

    def _worker() -> None:
        try:
            _refresh_sources_sync(storage, repo_root, cache_key, None)
        except Exception:
            _LOG.exception("Background client session index refresh failed")
        finally:
            with _CACHE_LOCK:
                _SOURCES_REFRESHING.discard(cache_key)

    threading.Thread(target=_worker, daemon=True, name="board-sources-swr").start()


def list_sources(
    storage: Any,
    repo_root: str = "",
    *,
    harness: str = "",
    client: str = "",
    task_id: int | None = None,
    match_only: bool = False,
    project_only: bool = False,
    project_key: str = "",
    q: str = "",
    limit: int = 60,
    offset: int = 0,
    force_refresh: bool = False,
    roots: dict[str, Path] | None = None,
) -> dict[str, Any]:
    cache_key = (id(storage), _norm(repo_root))
    rows: list[dict] | None = None
    stale_refresh = False
    if roots is None and not force_refresh:
        with _CACHE_LOCK:
            cached = _SOURCES_CACHE.get(cache_key)
            if cached:
                age = time.monotonic() - cached[0]
                if age < _CACHE_TTL_SEC:
                    rows = cached[1]
                elif age < _CACHE_STALE_MAX_SEC:
                    rows = cached[1]
                    stale_refresh = True
    if stale_refresh:
        _trigger_background_refresh(storage, repo_root, cache_key)
    if rows is None:
        stored = _stored_sources_snapshot(storage) if roots is None and not force_refresh else []
        if stored:
            rows = stored
            with _CACHE_LOCK:
                _SOURCES_CACHE[cache_key] = (time.monotonic(), rows)
            _trigger_background_refresh(storage, repo_root, cache_key)
        else:
            rows = _refresh_sources_sync(storage, repo_root, cache_key, roots)

    tid = int(task_id or 0)
    task = (storage.get_task_full(tid)[0] or {}) if tid and hasattr(storage, "get_task_full") else {}
    target_project_key = str((task.get("project") if task else "") or project_key or "").strip()
    project = storage.get_project(target_project_key) if target_project_key and hasattr(storage, "get_project") else None
    # 主仓的系统注册是启动时路径。以调用方当前主仓为准，外部项目仍用注册路径。
    registered_root = (project or {}).get("rootPath") if (project or {}).get("createdBy") != "system" else ""
    if target_project_key and not project and not task and project_only:
        project_root = "__unmatched_project__"
    else:
        project_root = str(registered_root or repo_root)
    worktree = str(task.get("worktree") or "")
    if worktree and not os.path.isabs(worktree):
        worktree = os.path.join(project_root, worktree)
    task = {**task, "worktree": worktree} if task else task

    if tid:
        # 已与任务关联的旧会话应进入候选，即使掉出全局最近记录的扫描窗口。
        rows = [*_scan_board_chats(storage, tid), *rows]
    native_links = {
        (row["harness"], row["_nativeId"]): row["taskId"] for row in reversed(rows)
        if row.get("_nativeId") and row.get("taskId")
    }
    scopes: list[dict] = []
    seen = set()
    task_match_ctx = _prepare_task_match_ctx(task, project_root) if task else None
    for cached_row in sorted(rows, key=lambda row: row["updatedTs"], reverse=True):
        if cached_row["key"] in seen:
            continue
        seen.add(cached_row["key"])
        # Pre-populate matchPrep on cached_row once so subsequent requests reuse normalized text.
        _source_match_prep(cached_row)
        row = dict(cached_row)
        if row["origin"] == "native":
            native_id = str(row.get("_nativeId") or row.get("sourceId") or "")
            row["taskId"] = native_links.get((row["harness"], native_id), int(row.get("taskId") or 0))
        _set_project_match(row, project_root, worktree, tid)
        row["taskMatch"] = _task_match(task, row, project_root, task_match_ctx) if task else None
        scopes.append(row)

    def _rank_key(row: dict) -> tuple:
        tm = row.get("taskMatch") or {}
        level = tm.get("level") or ""
        ts = float(row.get("updatedTs") or 0.0)
        if not tid:
            is_board = 1 if (int(row.get("taskId") or 0) > 0 or row.get("origin") == "gateway") else 0
            return (is_board, ts)
        if match_only:
            is_linked = 1 if level == "linked" else 0
            match_tier = 3 if level == "linked" else (2 if level == "likely" else (1 if level == "possible" else 0))
            return (is_linked, match_tier, ts)
        return (ts,)

    scopes.sort(key=_rank_key, reverse=True)

    counts: dict[str, int] = {}
    client_counts: dict[str, int] = {}
    index_stats: dict[str, dict[str, Any]] = {}
    result = []
    search_terms = _normalized_text(q).split()
    exact_harness = str(harness or "").strip().casefold()
    family = client_family(client) if client else ""
    for row in scopes:
        if match_only and not row["taskMatch"]:
            continue
        if project_only and not row["matchesProject"]:
            continue
        if search_terms:
            corpus = (row.get("_matchPrep") or {}).get("search_corpus") or ""
            if not all(term in corpus for term in search_terms):
                continue
        h, group = row["harness"], row["clientFamily"]
        counts[h] = counts.get(h, 0) + 1
        client_counts[group] = client_counts.get(group, 0) + 1
        stat = index_stats.setdefault(h, {"count": 0, "withMessages": 0, "latestTs": 0.0})
        stat["count"] += 1
        if int(row.get("messageCount") or 0) > 0:
            stat["withMessages"] += 1
        stat["latestTs"] = max(stat["latestTs"], float(row.get("updatedTs") or 0.0))
        if exact_harness and h.casefold() != exact_harness:
            continue
        if family and group != family:
            continue
        result.append({k: v for k, v in row.items() if not k.startswith("_")})
    lim = max(1, min(120, int(limit or 60)))
    off = max(0, int(offset or 0))
    items = result[off : off + lim]
    if items and hasattr(storage, "list_compressed_contexts"):
        try:
            comp_map = storage.list_compressed_contexts([it["key"] for it in items])
            if comp_map:
                for it in items:
                    comp = comp_map.get(it["key"])
                    if comp:
                        it["compressed"] = comp
        except Exception:
            pass
    return {
        "ok": True,
        "items": items,
        "total": len(result),
        "limit": lim,
        "offset": off,
        "hasMore": off + len(items) < len(result),
        "counts": counts,
        "clientCounts": client_counts,
        "indexStats": index_stats,
        "asOf": _iso_ts(time.time()),
    }


def _priority_indexes(messages: list[dict]) -> tuple[list[int], list[int]]:
    first_user = next((i for i, m in enumerate(messages) if m["role"] == "user" and m["kind"] != "board-note"), None)
    overview = next((i for i, m in enumerate(messages) if m["kind"] == "overview"), None)
    git_anchor = next((i for i, m in enumerate(messages) if m["kind"] == "git-evidence"), None)
    latest_turn = next((i for i in range(len(messages) - 1, -1, -1) if messages[i]["role"] in ("user", "assistant")), None)
    essential = list(dict.fromkeys(i for i in (overview, first_user, git_anchor, latest_turn) if i is not None))
    recent = [i for i in range(len(messages) - 1, -1, -1) if i not in essential]
    return essential, recent


def _fit_detail_count(messages: list[dict], limit: int) -> list[dict]:
    if len(messages) <= limit:
        return messages
    essential, recent = _priority_indexes(messages)
    return [messages[i] for i in sorted([*essential, *recent][:limit])]


def _clip_context(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= len(_CLIPPED):
        return text[:limit]
    tail = max(1, (limit - len(_CLIPPED)) // 3)
    return text[:limit - len(_CLIPPED) - tail] + _CLIPPED + text[-tail:]


def _bounded_rows(messages: list[dict], budget: int, overheads: list[int]) -> list[dict]:
    if sum(len(m["content"]) + n for m, n in zip(messages, overheads)) <= budget:
        return messages
    essential, recent = _priority_indexes(messages)
    picked = {}
    essential_demand = [len(messages[i]["content"]) + overheads[i] for i in essential]
    caps = dict(zip(essential, _shared_budgets(essential_demand, budget)))
    for i in [*essential, *recent]:
        overhead = overheads[i]
        available = min(budget, caps.get(i, budget))
        amount = available - overhead
        if amount <= 0:
            continue
        row = messages[i]
        body = row["content"]
        if len(body) > amount:
            if amount < 64:
                continue
            body = _clip_context(body, amount)
            row = {**row, "content": body, "truncated": True}
        picked[i] = row
        budget -= len(body) + overhead
    return [picked[i] for i in sorted(picked)]


def _detail_result(
    source: dict, messages: list[dict], evidence: str, *, limit: int, total: int | None = None,
    incomplete: bool = False, exact: bool = True, full: bool = False,
) -> dict:
    total = len(messages) if total is None else total
    picked = _fit_detail_count(messages, limit)
    picked = [{**m, "content": _redact_secrets(m["content"])} for m in picked]
    budget = _FULL_DETAIL_BUDGET if full else _DETAIL_BUDGET
    picked = _bounded_rows(picked, budget, [0] * len(picked))
    return {
        "ok": True,
        "source": source,
        "messages": picked,
        "evidenceLevel": evidence,
        "messageCount": total,
        "messageCountExact": exact,
        "includedMessageCount": len(picked),
        "truncated": incomplete or len(picked) < total or any(m.get("truncated") for m in picked),
    }


def _board_chat_messages(storage: Any, chat_id: int) -> tuple[list[dict], bool]:
    raw = storage.list_chat_messages(chat_id, limit=1000)
    messages = list(filter(None, map(_board_message, raw)))
    incomplete = hasattr(storage, "count_chat_messages") and storage.count_chat_messages(chat_id) > len(raw)
    if incomplete and hasattr(storage, "get_chat_first_user"):
        first = storage.get_chat_first_user(chat_id)
        message = _board_message(first) if first else None
        if message and message not in messages:
            messages.insert(0, message)
    return messages, incomplete


def _board_task_detail(storage: Any, sid: str, limit: int, include_chats: bool) -> dict:
    tid = int(sid) if sid.isdigit() else 0
    task, notes, runs = storage.get_task_full(tid) if (tid and hasattr(storage, "get_task_full")) else (None, [], [])
    if not task:
        return {"ok": False, "error": f"任务 #{sid} 不存在"}
    scope = task.get("scope") or []
    acceptance = task.get("acceptance") or []
    harness = str(task.get("active_harness") or task.get("activeHarness") or (task.get("client") or {}).get("harness") or "board")
    overview = [
        f"标题: {task.get('title') or ''}",
        f"项目: {task.get('project') or 'default'} | 负责人: {task.get('agent') or 'unknown'} | 状态: {task.get('status') or 'unknown'}",
        f"客户端: {harness}",
    ]
    for label, key in (("接手人", "assignee"), ("工作区", "worktree"), ("备注", "note"), ("执行结果", "result")):
        if task.get(key):
            overview.append(f"{label}: {task[key]}")
    if scope:
        overview.append("Scope:\n" + "\n".join(f"- {path}" for path in scope))
    if acceptance:
        overview.append("验收标准:\n" + "\n".join(f"{i}. {criterion}" for i, criterion in enumerate(acceptance, 1)))
    opening = _message("system", "\n".join(overview), task.get("created_at") or task.get("createdAt"), "overview")
    records = [
        _message("user", f"[{note.get('from') or '?'}] {note.get('text') or ''}", note.get("ts") or note.get("at"), "board-note")
        for note in notes
    ]
    for run in runs:
        output = str(run.get("outputTail") or run.get("error") or "").strip()
        run_summary = f"Run #{run.get('id')} ({run.get('harness')} · {run.get('status')} · exit={run.get('exitCode')})"
        if output:
            run_summary += f"\n{output}"
        records.append(_message("tool", run_summary, run.get("finishedAt") or run.get("startedAt"), "run"))
    total = 1 + len(records)
    incomplete = False
    exact = True
    chats = storage.list_chat_sessions(task_id=tid, limit=25) if hasattr(storage, "list_chat_sessions") else []
    with ThreadPoolExecutor(max_workers=2) as pool:
        git_fut = pool.submit(git_evidence.collect_git_evidence, task, storage)
        if include_chats:
            incomplete = len(chats) >= 25
            exact = not incomplete
            for chat in chats:
                rows, partial = _board_chat_messages(storage, int(chat["id"]))
                total += len(rows)
                incomplete = incomplete or partial
                exact = exact and not partial
                for row in _fit_detail_count(rows, limit):
                    records.append({
                        **row,
                        "kind": f"chat:{chat['harness']}",
                        "content": f"[Chat #{chat['id']} · {chat['harness']}] {row['content']}",
                    })
        git_info = git_fut.result()
    records.append(_message("tool", git_evidence.render_git_evidence(git_info), time.time(), "git-evidence"))
    total += 1
    warnings: list[str] = []
    if not notes and not runs and not chats:
        warnings.append("任务板原生证据不足：没有协作留言、Harness 运行记录或关联客户端会话；交接主要依赖任务元数据与 git 锚点")
    if git_info.get("commitsFallback"):
        warnings.append("git 提交锚点未命中任务创建后的窗口，展示的是最近触及 scope 的较早提交")
    dirty = git_info.get("uncommitted") or {}
    if not git_info.get("commits") and not int(dirty.get("totalCount") or 0):
        warnings.append("git 证据缺口：scope 内既没有任务窗口提交，也没有未提交改动锚点")
    for warning in git_info.get("warnings") or []:
        if warning not in warnings:
            warnings.append(str(warning))

    records.sort(key=lambda row: row["at"])
    source = _source_item(
        "board_task", sid, harness, title=f"#{tid} {task.get('title') or ''}",
        cwd=str(task.get("worktree") or ""), origin="gateway", status=str(task.get("status") or ""), taskId=tid,
    )
    result = _detail_result(source, [opening, *records], "board-task", limit=limit, total=total, incomplete=incomplete, exact=exact)
    result["warnings"] = warnings
    result["gitEvidence"] = {
        "root": git_info.get("root") or "",
        "commitCount": len(git_info.get("commits") or []),
        "commitsFallback": bool(git_info.get("commitsFallback")),
        "uncommittedCount": int((git_info.get("uncommitted") or {}).get("totalCount") or 0),
        "truncated": bool(git_info.get("truncated")),
    }
    return result


def _board_chat_detail(storage: Any, sid: str, limit: int) -> dict:
    cid = int(sid) if sid.isdigit() else 0
    row = storage.get_chat_session(cid) if cid and hasattr(storage, "get_chat_session") else None
    if not row:
        return {"ok": False, "error": f"网关会话 #{sid} 不存在"}
    messages, incomplete = _board_chat_messages(storage, cid)
    source = _source_item(
        "board_chat", sid, str(row.get("harness") or ""), title=str(row.get("title") or f"Chat #{cid}"),
        cwd=str(row.get("cwd") or ""), origin="gateway", status=str(row.get("status") or ""),
        taskId=int(row.get("task_id") or 0),
    )
    return _detail_result(source, messages, "gateway-transcript", limit=limit, incomplete=incomplete, exact=not incomplete)


def _native_jsonl_detail(root: Path, adapter: str, sid: str, limit: int) -> dict:
    harness = "claude-code" if adapter == "claude" else adapter
    unavailable = {"ok": False, "error": f"未找到 {_HARNESS_LABELS[harness]} 会话 {sid}"}
    if not _VALID_FILE_ID.fullmatch(sid) or sid in (".", ".."):
        return unavailable
    if adapter in ("antigravity", "agy"):
        path = root / sid / ".system_generated" / "logs" / "transcript.jsonl"
        options = [path] if path.is_file() and path.resolve().is_relative_to(root.resolve()) else []
    else:
        paths = [entry[0] for entry in _recent_jsonl(root, "*.jsonl")]
        options = [p for p in paths if _file_name_matches(p, sid, adapter)]
        if not options:
            # 客户端迁移过的会话文件名可能没有携带 ID，改从记录里的确切 ID 查找。
            for path in paths[:_SCAN_LIMIT]:
                try:
                    if any(_file_meta(adapter, row)[0] == sid for row in _records(path, sampled=True)):
                        options.append(path)
                except OSError:
                    continue
    for path in options:
        try:
            profile = _read_native_jsonl(path, adapter, limit=limit, sampled=False)
        except OSError:
            continue
        if profile["subagent"] or profile["sessionId"] != sid:
            continue
        source = _source_item(
            f"local_{adapter}", sid, harness, title=profile["title"], cwd=profile["cwd"],
            model=profile.get("model") or "",
        )
        return _detail_result(
            source, profile["messages"], "native-jsonl", limit=limit,
            total=profile["messageCount"], incomplete=profile["truncated"],
        )
    return unavailable


def _native_sqlite_detail(path: Path, harness: str, sid: str, limit: int) -> dict:
    if not path.is_file():
        return {"ok": False, "error": f"本机未找到 {_HARNESS_LABELS[harness]} 会话数据库"}
    table, cwd_col, _, _, _, read_messages = _SQLITE_ADAPTERS[harness]
    con = None
    try:
        con = _open_ro_sqlite(path)
        row = con.execute(f"SELECT {cwd_col} AS cwd, title FROM {table} WHERE id = ?", (sid,)).fetchone()
        if not row:
            return {"ok": False, "error": f"未找到 {_HARNESS_LABELS[harness]} 会话 {sid}"}
        messages = list(read_messages(con, sid))
        title = str(row["title"] or "") or next((_clip(m["content"], 120) for m in messages if m["role"] == "user"), sid)
        source = _source_item(f"local_{harness}", sid, harness, title=title, cwd=str(row["cwd"] or ""))
        return _detail_result(source, messages, "native-sqlite", limit=limit)
    except sqlite3.Error:
        return {"ok": False, "error": f"暂时无法读取 {_HARNESS_LABELS[harness]} 本机会话"}
    finally:
        if con:
            con.close()


def get_source_detail(
    storage: Any,
    *,
    source_key: str = "",
    source_type: str = "",
    source_id: str = "",
    limit: int = 150,
    include_chats: bool = True,
    full: bool = False,
    roots: dict[str, Path] | None = None,
    repo_root: str = "",
) -> dict[str, Any]:
    from . import harness_indexer

    if source_key and ":" in source_key:
        source_type, source_id = source_key.split(":", 1)
    st, sid = str(source_type or "").strip(), str(source_id or "").strip()
    if not st or not sid:
        return {"ok": False, "error": "缺少会话来源标识"}
    max_lim = _FULL_DETAIL_LIMIT if full else _DETAIL_LIMIT
    lim = max(4, min(max_lim, int(limit or (max_lim if full else 150))))
    if st == "board_task":
        return _board_task_detail(storage, sid, lim, include_chats)
    if st == "board_chat":
        return _board_chat_detail(storage, sid, lim)
    if st == "custom_scan":
        return _custom_scan_detail(storage, sid, lim)

    roots = roots if roots is not None else _default_roots()
    adapter = st.removeprefix("local_")
    if st.startswith("local_"):
        if adapter in ("codex", "claude", "antigravity", "agy") and roots.get(adapter):
            return _native_jsonl_detail(roots[adapter], adapter, sid, lim)
        if adapter == "dsh" and roots.get("dsh"):
            return _dsh_detail(roots["dsh"], sid, lim)
        if adapter in ("workbuddy", "codebuddy"):
            return harness_indexer.detail_codebuddy_workbuddy(roots, adapter, sid, lim)
        if adapter == "trae":
            return harness_indexer.detail_trae(roots, sid, lim)
        if adapter == "gemini":
            return harness_indexer.detail_gemini_cli(roots, sid, lim)
        if adapter == "aider":
            return harness_indexer.detail_aider(repo_root or os.getcwd(), sid, lim)
        if adapter in _SQLITE_ADAPTERS and roots.get(adapter + "_db"):
            return _native_sqlite_detail(roots[adapter + "_db"], adapter, sid, lim)
    return {"ok": False, "error": f"不支持的会话来源类型: {st}"}


def _message_heading(message: dict) -> str:
    role = {"user": "用户", "assistant": "助手", "tool": "工具", "system": "系统"}.get(message["role"], "会话记录")
    at = message.get("at")
    return f"### {role}" + (f" · {at}" if at else "")


def render_context_messages(messages: list[dict], budget: int) -> tuple[str, int, bool]:
    """Render public history within a character budget, retaining the initial request and best recent turns."""
    rows = [
        {
            **m, "role": str(m.get("role") or "system"), "kind": str(m.get("kind") or "text"),
            "content": _redact_secrets(m.get("content") or "").strip(),
        }
        for m in messages
        if m.get("kind") not in ("thought", "reasoning") and str(m.get("content") or "").strip()
    ]
    overheads = [len(_message_heading(m)) + 3 for m in rows]
    selected = _bounded_rows(rows, max(0, int(budget)), overheads)
    rendered = "\n\n".join(f"{_message_heading(m)}\n{m['content']}" for m in selected)
    return rendered, len(selected), len(selected) < len(rows) or any(m.get("truncated") for m in selected)


def _shared_budgets(demand: list[int], budget: int) -> list[int]:
    allocated = [0] * len(demand)
    for remaining, i in enumerate(sorted(range(len(demand)), key=demand.__getitem__), 1):
        share = min(demand[i], budget // (len(demand) - remaining + 1))
        allocated[i] = share
        budget -= share
    return allocated


def collect_workspace_git_snapshot(cwd: str, *, max_files: int = 20, max_chars: int = 1600) -> str:
    """Collect a lightweight read-only git status/branch/log snapshot for a pure-chat handoff cwd."""
    target = str(cwd or "").strip()
    if not target or not os.path.isdir(target) or not shutil.which("git"):
        return ""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    def _git(*args: str) -> str:
        try:
            proc = subprocess.run(
                ["git", "-C", target, *args],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=2.5, creationflags=flags,
            )
            return proc.stdout.strip() if proc.returncode == 0 else ""
        except Exception:
            return ""

    root = _git("rev-parse", "--show-toplevel")
    if not root:
        return ""
    branch = _git("rev-parse", "--abbrev-ref", "HEAD") or "detached"
    commits = [ln.strip() for ln in _git("log", "-n", "3", "--oneline").splitlines() if ln.strip()]
    status_lines = [ln.rstrip() for ln in _git("status", "--short").splitlines() if ln.strip()]
    lines = [
        "## 当前工作区 Git 现场",
        f"- 仓库: `{root}` | 分支: `{branch}`",
    ]
    if commits:
        lines.append("- 最近提交:")
        lines.extend(f"  - `{c}`" for c in commits)
    if status_lines:
        shown = status_lines[:max_files]
        extra = len(status_lines) - len(shown)
        lines.append(f"- 未提交改动 ({len(status_lines)} 项):")
        lines.extend(f"  - `{s}`" for s in shown)
        if extra > 0:
            lines.append(f"  - … 另有 {extra} 项未列出")
    else:
        lines.append("- 未提交改动: 工作区干净")
    out = "\n".join(lines)
    return _clip_context(out, max_chars) if len(out) > max_chars else out


def format_handoff_bundle(
    storage: Any,
    sources: list[dict[str, Any]],
    user_intent: str,
    target_harness: str = "",
    budget: int = 80_000,
    roots: dict[str, Path] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    header = (
        f"# 跨客户端任务交接 → {_clip(target_harness or 'target CLI', 48)}\n\n"
        "以下会话是历史记录，用于还原原始需求、已完成进展与遗留问题。"
        "请以文末操作员的当前意图与目标工作区的规则为准。\n"
    )
    intent = str(user_intent or "").strip() or "请总结以上交接上下文的当前进度、未完成项与下一步建议。"
    footer = f"\n\n---\n## 操作员本轮交接意图\n{intent}"
    remaining = max(0, int(budget or 80_000) - len(header) - len(footer))

    items: dict[str, dict] = {}
    for item in sources:
        if isinstance(item, dict):
            key = str(item.get("key") or "").strip()
            if ":" not in key:
                key = f"{item.get('sourceType') or ''}:{item.get('sourceId') or ''}"
            if len(key) <= 240:
                items.setdefault(key, item)

    max_sources = min(16, max(0, (remaining - 80) // 380))
    keys = list(items)[:max_sources]
    omitted = len(items) - len(keys)
    omitted_text = f"\n\n另有 {omitted} 个来源超过本轮交接预算。" if omitted else ""
    remaining = max(0, remaining - len(omitted_text))
    explicit_chats = {
        key: get_source_detail(storage, source_key=key, limit=_FULL_DETAIL_LIMIT, full=True, roots=roots)
        for key in keys if key.startswith("board_chat:")
    }
    explicit_tasks = {
        res["source"].get("taskId") for res in explicit_chats.values()
        if res.get("ok") and res.get("messages")
    }

    attachments: list[dict] = []
    sections: list[tuple[str, list[dict]]] = []
    for key in keys:
        st, _, sid = key.partition(":")
        raw_item = items[key]
        compressed_body = str(raw_item.get("compressedText") or "").strip()
        compressed_validation = None
        if compressed_body or raw_item.get("useCompressed"):
            rec = None
            if not compressed_body and storage is not None and hasattr(storage, "get_compressed_context"):
                rec = storage.get_compressed_context(key)
                compressed_body = str((rec or {}).get("compressedText") or "").strip()
            compressed_validation = ((rec or {}).get("validation") or ((raw_item.get("compressed") or {}).get("validation")))
            validation_warnings = []
            if isinstance(compressed_validation, dict) and compressed_validation.get("status") in ("warn", "fail"):
                validation_warnings.append(
                    "压缩摘要保真校验%s：得分 %.1f，缺失 %d 项，疑似新增 %d 项" % (
                        "未通过" if compressed_validation.get("status") == "fail" else "告警",
                        float(compressed_validation.get("score") or 0),
                        int(compressed_validation.get("missingCount") or 0),
                        int(compressed_validation.get("unexpectedCount") or 0),
                    )
                )
            res = {
                "ok": True,
                "source": raw_item,
                "messages": [{"role": "compressed", "at": "", "content": _redact_secrets(compressed_body)}] if compressed_body else [],
                "messageCount": 1 if compressed_body else 0,
                "messageCountExact": True,
                "truncated": False,
                "warnings": validation_warnings,
            }
        else:
            res = explicit_chats.get(key)
            if res is None:
                include_chats = st != "board_task" or not sid.isdigit() or int(sid) not in explicit_tasks
                res = get_source_detail(storage, source_key=key, limit=_FULL_DETAIL_LIMIT, include_chats=include_chats, full=True, roots=roots)
        src = res.get("source") or items[key]
        harness = src.get("harness") or ""
        label = src.get("harnessLabel") or harness or "客户端"
        title = _clip(_redact_secrets(src.get("title") or key), 140)
        heading = f"\n\n## 来源：{_clip(label, 40)} · {title} ({_clip(key, 85)})"
        messages = res.get("messages") or []
        total = res.get("messageCount", len(messages))
        attachment = {
            "key": src.get("key") or key,
            "harness": harness,
            "harnessLabel": label,
            "title": title,
            "cwd": src.get("cwd") or "",
            "evidenceLevel": res.get("evidenceLevel") or "",
            "messageCount": 0,
            "totalMessageCount": total,
            "messageCountExact": res.get("messageCountExact", True),
            "truncated": bool(res.get("truncated")),
        }
        if isinstance(compressed_validation, dict):
            attachment["compressedValidation"] = {
                "status": compressed_validation.get("status") or "unknown",
                "score": float(compressed_validation.get("score") or 0),
                "coveragePct": float(compressed_validation.get("coveragePct") or 0),
                "factCount": int(compressed_validation.get("factCount") or 0),
                "missingCount": int(compressed_validation.get("missingCount") or 0),
                "unexpectedCount": int(compressed_validation.get("unexpectedCount") or 0),
            }
        evidence_warnings = [_clip(_redact_secrets(str(x)), 140) for x in (res.get("warnings") or []) if str(x).strip()]
        if evidence_warnings:
            attachment["evidenceWarnings"] = evidence_warnings[:4]
        if not res.get("ok"):
            attachment["warning"] = _clip(_redact_secrets(res.get("error") or "读取失败"), 120)
        elif attachment["cwd"]:
            heading += f"\n工作目录: {_clip(attachment['cwd'], 180)}"
        sections.append((heading, messages))
        attachments.append(attachment)

    overhead = sum(len(heading) + 100 for heading, _ in sections)
    demands = [sum(len(_message_heading(m)) + len(m["content"]) + 3 for m in messages) for _, messages in sections]
    shares = _shared_budgets(demands, max(0, remaining - overhead))
    blocks = [header.rstrip()]
    section_budget = remaining
    for (heading, messages), attachment, share in zip(sections, attachments, shares):
        rendered, count, clipped = render_context_messages(messages, share)
        attachment["messageCount"] = count
        attachment["truncated"] = attachment["truncated"] or clipped
        if attachment["truncated"]:
            attachment["warning"] = "会话原文或交接载荷已有截断"
        status = f"\n已引入 {count} / {attachment['totalMessageCount']} 条"
        if not attachment["messageCountExact"]:
            status += "（总数为已读取记录）"
        notices = []
        if attachment.get("warning"):
            notices.append(str(attachment["warning"]))
        notices.extend(attachment.get("evidenceWarnings") or [])
        if notices:
            status += " · " + "；".join(dict.fromkeys(notices))
        block = heading + status + (f"\n\n{rendered}" if rendered else "")
        if len(block) > section_budget:
            allowance = max(0, section_budget - len(heading) - len(status) - 2)
            rendered, count, _ = render_context_messages(messages, allowance)
            attachment.update(messageCount=count, truncated=True, warning="会话未完整纳入本轮交接预算")
            notices = [str(attachment["warning"]), *(attachment.get("evidenceWarnings") or [])]
            status = f"\n已引入 {count} / {attachment['totalMessageCount']} 条 · " + "；".join(dict.fromkeys(notices))
            block = heading + status + (f"\n\n{rendered}" if rendered else "")
        if len(block) <= section_budget:
            blocks.append(block)
            section_budget -= len(block)
        else:
            attachment.update(messageCount=0, truncated=True, warning="可用交接预算不足")
    has_board_task = any(k.startswith("board_task:") for k in keys)
    if section_budget > 260:
        seen_cwds: set[str] = set()
        task_root = next((_norm(a.get("cwd") or "") for a in attachments if str(a.get("key") or "").startswith("board_task:") and a.get("cwd")), "")
        for att in attachments:
            cwd_val = str(att.get("cwd") or "").strip()
            norm_cwd = _norm(cwd_val)
            if not cwd_val or norm_cwd in seen_cwds:
                continue
            if has_board_task and norm_cwd == task_root:
                continue
            if has_board_task and "/.codex/worktrees/" not in norm_cwd and "/.agents/worktrees/" not in norm_cwd:
                continue
            seen_cwds.add(norm_cwd)
            git_snap = collect_workspace_git_snapshot(cwd_val, max_chars=min(1600, section_budget - 40))
            if git_snap and len(git_snap) + 2 <= section_budget:
                blocks.append("\n\n" + git_snap)
                section_budget -= len(git_snap) + 2
                break
    return "".join(blocks) + omitted_text + footer, attachments
