"""Codex Desktop / CLI JSONL session parsing helpers.

Extracts subagent markers, model metadata, touched repository paths, task ID
references, subagent FINAL_ANSWER reports, key tool execution traces, and
terminal error/abort reasons without inflating session_discovery.py.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[/\\][^\s\"'`,;)>\]\}]+|(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,8})"
)
_PATCH_FILE_RE = re.compile(r"^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s*(.+)$", re.MULTILINE)
_TASK_REF_RE = re.compile(r"(?:\btask\s*|任务\s*)?#\s*(\d{2,6})\b|\bboardq(?:\.py)?\s+(?:show|take|done)\s+(\d{2,6})\b", re.IGNORECASE)


def _obj(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _clip_line(text: str, limit: int = 160) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: max(1, limit - 1)].rstrip() + "…"


def is_codex_subagent_meta(payload: dict[str, Any]) -> bool:
    """Return True if a Codex session_meta payload belongs to a spawned subagent."""
    if not isinstance(payload, dict):
        return False
    if payload.get("parent_thread_id") or payload.get("agent_nickname") or payload.get("agent_path"):
        return True
    for key in ("source", "thread_source"):
        src = payload.get(key)
        if isinstance(src, dict) and "subagent" in src:
            return True
    return False


def codex_meta_fields(row: dict[str, Any]) -> tuple[str, str, bool]:
    """Extract (session_id, cwd, is_subagent) from a Codex session_meta record.

    Prefers payload['id'] over payload['session_id'] because Codex subagent
    JSONL files put the subagent's own ID in 'id' and the parent thread ID in
    'session_id'.
    """
    if row.get("type") != "session_meta":
        return "", "", False
    payload = _obj(row.get("payload"))
    sid = str(payload.get("id") or payload.get("session_id") or "")
    cwd = str(payload.get("cwd") or "")
    return sid, cwd, is_codex_subagent_meta(payload)


def codex_turn_context(row: dict[str, Any]) -> tuple[str, str]:
    """Extract (model, cwd) from a Codex turn_context record."""
    if row.get("type") != "turn_context":
        return "", ""
    payload = _obj(row.get("payload"))
    return str(payload.get("model") or "").strip(), str(payload.get("cwd") or "").strip()


def _extract_paths_from_text(text: str, out: list[str], seen: set[str], limit: int) -> None:
    if not text or len(out) >= limit:
        return
    for m in _PATCH_FILE_RE.finditer(text):
        p = m.group(1).strip().replace("\\", "/")
        if p and p not in seen:
            seen.add(p)
            out.append(p)
            if len(out) >= limit:
                return
    for m in _PATH_RE.finditer(text):
        p = m.group(0).strip().rstrip(".,;:)'\"").replace("\\", "/")
        if len(p) >= 6 and p not in seen:
            seen.add(p)
            out.append(p)
            if len(out) >= limit:
                return


def extract_codex_paths(row: dict[str, Any], limit: int = 12) -> tuple[list[str], list[str]]:
    """Extract (paths, task_refs) from Codex tool calls and agent messages."""
    event = row.get("type")
    payload = _obj(row.get("payload"))
    paths: list[str] = []
    seen_paths: set[str] = set()
    refs: list[str] = []
    seen_refs: set[str] = set()

    texts: list[str] = []
    if event == "response_item":
        ptype = payload.get("type")
        if ptype == "custom_tool_call":
            inp = payload.get("input")
            if isinstance(inp, str):
                texts.append(inp[:4000])
            elif isinstance(inp, dict):
                texts.append(json.dumps(inp, ensure_ascii=False)[:4000])
        elif ptype == "function_call":
            args = _obj(payload.get("arguments"))
            for key in ("path", "file_path", "target_file", "cwd", "cmd", "command"):
                val = args.get(key)
                if isinstance(val, str):
                    texts.append(val[:1500])
        elif ptype == "agent_message":
            for part in payload.get("content") or []:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    texts.append(part["text"][:2000])

    for txt in texts:
        _extract_paths_from_text(txt, paths, seen_paths, limit)
        for m in _TASK_REF_RE.finditer(txt):
            tid = m.group(1) or m.group(2)
            if tid and tid not in seen_refs:
                seen_refs.add(tid)
                refs.append(f"#{tid}")
    return paths, refs


def _summarize_agent_message(payload: dict[str, Any], extract_text_fn: Callable[[Any], str]) -> str:
    raw = extract_text_fn(payload.get("content")).strip()
    if not raw:
        return ""
    author = str(payload.get("author") or "subagent").strip()
    # Strip boilerplate transport headers ("Message Type:", "Task name:", "Sender:")
    lines = []
    in_body = False
    is_final = "Message Type: FINAL_ANSWER" in raw or "FINAL_ANSWER" in raw[:160]
    for ln in raw.splitlines():
        if not in_body:
            if ln.startswith(("Message Type:", "Task name:", "Sender:", "Recipient:", "Payload:")):
                continue
            if not ln.strip():
                continue
            in_body = True
        lines.append(ln)
    body = "\n".join(lines).strip() or raw
    if len(body) > 1600:
        body = body[:1560].rstrip() + "\n…[已截断]"
    tag = "FINAL_ANSWER" if is_final else "汇报"
    return f"[子代理{tag} · {author}]\n{body}"


def _summarize_tool_call(payload: dict[str, Any]) -> str:
    ptype = payload.get("type")
    name = str(payload.get("name") or "").strip()
    if ptype == "custom_tool_call":
        raw_inp = str(payload.get("input") or "")
        if name == "apply_patch":
            files = [m.group(1).strip() for m in _PATCH_FILE_RE.finditer(raw_inp)]
            if files:
                shown = ", ".join(files[:8])
                extra = f" (+{len(files) - 8})" if len(files) > 8 else ""
                return f"[工具变更 · apply_patch] {shown}{extra}"
        return f"[工具调用 · {name or 'custom'}] {_clip_line(raw_inp, 160)}" if raw_inp else ""
    if ptype == "function_call":
        args = _obj(payload.get("arguments"))
        cmd = args.get("cmd") or args.get("command") or args.get("path") or args.get("file_path") or ""
        if name in ("exec_command", "shell_command", "run_command") and cmd:
            return f"[执行命令 · {name}] {_clip_line(str(cmd), 160)}"
        if cmd:
            return f"[工具调用 · {name}] {_clip_line(str(cmd), 140)}"
    return ""


def codex_rich_message(
    row: dict[str, Any],
    *,
    iso_ts_fn: Callable[[Any], str],
    extract_text_fn: Callable[[Any], str],
    codex_user_text_fn: Callable[[str], str],
) -> dict[str, Any] | None:
    """Parse a Codex JSONL row into a normalized context message when meaningful."""
    event = row.get("type")
    payload = _obj(row.get("payload"))
    ts = row.get("timestamp") or row.get("created_at")

    if event == "response_item":
        ptype = payload.get("type")
        if ptype == "message":
            role = payload.get("role")
            content = extract_text_fn(payload.get("content"))
            if role == "user":
                content = codex_user_text_fn(content)
            if role in ("user", "assistant") and content.strip():
                return {"role": role, "kind": "text", "content": content.strip(), "at": iso_ts_fn(ts)}
            return None
        if ptype == "agent_message":
            summary = _summarize_agent_message(payload, extract_text_fn)
            if summary:
                return {"role": "assistant", "kind": "agent-report", "content": summary, "at": iso_ts_fn(ts)}
            return None
        if ptype in ("custom_tool_call", "function_call"):
            summary = _summarize_tool_call(payload)
            if summary:
                return {"role": "tool", "kind": "tool", "content": summary, "at": iso_ts_fn(ts)}
            return None
        return None

    if event == "event_msg":
        ptype = payload.get("type")
        if ptype == "task_complete":
            err = payload.get("error")
            msg = err.get("message") if isinstance(err, dict) else (str(err) if err else "")
            if msg:
                return {"role": "system", "kind": "status", "content": f"[会话异常结束] {_clip_line(msg, 300)}", "at": iso_ts_fn(ts)}
        elif ptype == "turn_aborted":
            reason = str(payload.get("reason") or payload.get("message") or "aborted").strip()
            return {"role": "system", "kind": "status", "content": f"[轮次中止] {_clip_line(reason, 220)}", "at": iso_ts_fn(ts)}
        elif ptype == "error":
            msg = str(payload.get("message") or payload.get("error") or "").strip()
            if msg:
                return {"role": "system", "kind": "status", "content": f"[客户端错误] {_clip_line(msg, 240)}", "at": iso_ts_fn(ts)}
    return None
