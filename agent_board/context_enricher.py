"""Deep native client context extraction and disconnected session continuity helpers.

Kept separate from chat_runtime.py and session_discovery.py so both stay compact
and well below single-file line budgets, using only Python 3.11+ standard library.
"""
from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
_DSH_WRAPPER_RE = re.compile(r"^\s*<(?:system-reminder|project_instructions|environment_context|permissions instructions)>", re.IGNORECASE)

_NODE_ZSTD_SCRIPT = (
    "const fs=require('fs'),z=require('zlib');"
    "if(typeof z.zstdDecompressSync!=='function')process.exit(2);"
    "const b=fs.readFileSync(process.argv[1]);"
    "const m=Buffer.from([0x28,0xb5,0x2f,0xfd]);"
    "let o=0;"
    "while(o<b.length){"
    "const n=b.indexOf(m,o+4);"
    "const f=n===-1?b.subarray(o):b.subarray(o,n);"
    "try{process.stdout.write(z.zstdDecompressSync(f));}catch(e){}"
    "if(n===-1)break;o=n;"
    "}"
)


def _extract_text(val: Any) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, dict):
        if isinstance(val.get("text"), str):
            return val["text"]
        if "content" in val and val.get("content") is not val:
            return _extract_text(val["content"])
    if isinstance(val, list):
        parts = [_extract_text(item) for item in val]
        return "\n".join(p for p in parts if p)
    return ""


def _clip(text: Any, limit: int = 180) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: max(1, limit - 1)] + "…"


def read_dsh_zstd_records(path: Path, *, max_bytes: int = 2_000_000) -> list[dict[str, Any]]:
    """Read DeepSeek Harness (dsh) session JSONL or multi-frame .zstd records."""
    if not path.is_file():
        return []
    raw_text = ""
    if path.suffix.lower() not in (".zstd", ".zst"):
        try:
            raw_text = path.read_text(encoding="utf-8", errors="replace")[:max_bytes]
        except OSError:
            return []
    else:
        node_bin = shutil.which("node")
        if node_bin:
            try:
                proc = subprocess.run(
                    [node_bin, "-e", _NODE_ZSTD_SCRIPT, str(path)],
                    capture_output=True,
                    timeout=4,
                    creationflags=_CREATE_NO_WINDOW,
                )
                if proc.returncode == 0 and proc.stdout:
                    raw_text = proc.stdout[:max_bytes].decode("utf-8", errors="replace")
            except (OSError, subprocess.SubprocessError):
                raw_text = ""
        if not raw_text:
            zstd_bin = shutil.which("zstd")
            if zstd_bin:
                try:
                    proc = subprocess.run(
                        [zstd_bin, "-dc", str(path)],
                        capture_output=True,
                        timeout=4,
                        creationflags=_CREATE_NO_WINDOW,
                    )
                    if proc.returncode == 0 and proc.stdout:
                        raw_text = proc.stdout[:max_bytes].decode("utf-8", errors="replace")
                except (OSError, subprocess.SubprocessError):
                    raw_text = ""
    if not raw_text:
        return []
    out: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        s = line.strip()
        if not s or not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                out.append(obj)
        except ValueError:
            continue
    return out


def extract_dsh_profile(path: Path, *, limit: int = 150) -> dict[str, Any]:
    """Parse DeepSeek Harness v4 session records into normalized metadata & messages."""
    records = read_dsh_zstd_records(path)
    sid = path.parent.name
    cwd = ""
    title = ""
    first_user: dict[str, Any] | None = None
    recent: deque[dict[str, Any]] = deque(maxlen=max(4, limit))
    count = 0

    for row in records:
        rtype = str(row.get("type") or "")
        if rtype == "session":
            sid = str(row.get("id") or sid)
            cwd = str(row.get("cwd") or cwd)
            continue
        if rtype == "session/title":
            t = str(((row.get("data") or {}).get("title")) or row.get("title") or "").strip()
            if t:
                title = t
            continue
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        ts = row.get("time") or row.get("timestamp")
        if rtype == "user/message":
            src_kind = str(((data.get("source") or {}).get("kind")) or "user").lower()
            if src_kind not in ("user", ""):
                continue
            text = _extract_text(data.get("content")).strip()
            if not text or _DSH_WRAPPER_RE.match(text):
                continue
            msg = {"role": "user", "kind": "text", "content": text, "at": ts}
            count += 1
            first_user = first_user or msg
            recent.append(msg)
        elif rtype == "assistant/message":
            inner = data.get("message") if isinstance(data.get("message"), dict) else data
            content = inner.get("content")
            text_parts: list[str] = []
            tool_notes: list[str] = []
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = str(block.get("type") or "")
                    if btype in ("text", "output_text", "") and isinstance(block.get("text"), str):
                        text_parts.append(block["text"])
                    elif btype in ("toolCall", "tool_use"):
                        tname = str(block.get("name") or "tool")
                        args = block.get("arguments") or block.get("input") or {}
                        hint = ""
                        if isinstance(args, dict):
                            hint = str(args.get("Path") or args.get("path") or args.get("CommandLine") or args.get("command") or "")[:120]
                        tool_notes.append(f"{tname}({hint})" if hint else tname)
            else:
                txt = _extract_text(content).strip()
                if txt:
                    text_parts.append(txt)
            body = "\n".join(p.strip() for p in text_parts if p.strip()).strip()
            if not body and tool_notes:
                body = "[工具调用] " + ", ".join(tool_notes[:8])
            if body:
                msg = {"role": "assistant", "kind": "text", "content": body, "at": ts}
                count += 1
                recent.append(msg)

    messages = list(recent)
    if first_user and first_user not in messages:
        messages = [first_user, *messages[-(limit - 1):]] if limit > 1 else [first_user]
    if not title and first_user:
        title = _clip(first_user.get("content") or "", 120)
    return {
        "sessionId": sid,
        "cwd": cwd.replace("\\", "/") if cwd else "",
        "title": title or f"DeepSeek Session {sid[:8]}",
        "messages": messages,
        "messageCount": count,
    }


def read_agy_full_lines(transcript_path: Path, line_numbers: set[int], *, per_line_cap: int = 24_000) -> dict[int, dict[str, Any]]:
    """Fetch untruncated Antigravity/AGY records from sibling transcript_full.jsonl by 1-based line number."""
    if not line_numbers:
        return {}
    full_path = transcript_path.with_name("transcript_full.jsonl")
    if not full_path.is_file():
        return {}
    max_line = max(line_numbers)
    out: dict[int, dict[str, Any]] = {}
    try:
        with full_path.open("rb") as fh:
            for idx, raw in enumerate(fh, 1):
                if idx > max_line:
                    break
                if idx not in line_numbers:
                    continue
                if len(raw) > per_line_cap * 4:
                    raw = raw[: per_line_cap * 4]
                try:
                    obj = json.loads(raw.decode("utf-8", errors="replace"))
                    if isinstance(obj, dict):
                        out[idx] = obj
                except ValueError:
                    continue
    except OSError:
        return {}
    return out


def find_best_native_session(storage: Any, task: dict[str, Any], repo_root: str | Path) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Find and load the highest-confidence real native client conversation for a task."""
    from . import session_discovery

    tid = int(task.get("id") or 0)
    if tid <= 0:
        return None, {}
    res = session_discovery.list_sources(storage, repo_root=str(repo_root), task_id=tid, limit=30)
    items = [r for r in (res.get("items") or []) if r.get("origin") == "native"]
    if not items:
        return None, {}

    task_harness = str(task.get("active_harness") or task.get("activeHarness") or (task.get("client") or {}).get("harness") or "").strip().lower()
    created_ts = float(task.get("created_at") or 0.0)

    def _score(row: dict[str, Any]) -> tuple[int, int, int, float]:
        tm = row.get("taskMatch") or {}
        lvl = str(tm.get("level") or "")
        tier = 3 if lvl == "linked" else (2 if lvl == "likely" else (1 if lvl == "possible" else 0))
        if tier == 0 and not row.get("matchesProject"):
            return (0, 0, 0, 0.0)
        same_h = 1 if (task_harness and str(row.get("harness") or "").lower() == task_harness) else 0
        has_msgs = 1 if int(row.get("messageCount") or 0) > 0 or row.get("sourceType") == "local_dsh" else 0
        uts = float(row.get("updatedTs") or 0.0)
        recent_enough = 1 if (created_ts <= 0 or uts >= created_ts - 3600) else 0
        if tier == 0 and not (same_h and recent_enough):
            return (0, 0, 0, 0.0)
        return (tier, has_msgs, same_h, uts)

    ranked = sorted(items, key=_score, reverse=True)
    for cand in ranked[:4]:
        if _score(cand) == (0, 0, 0, 0.0):
            break
        detail = session_discovery.get_source_detail(storage, source_key=str(cand.get("key") or ""), limit=120)
        if detail.get("ok") and (detail.get("messages") or []):
            return cand, detail
    return None, {}


_RECOVERY_END_MARKER = "---\n请基于以上已发生的对话继续处理用户下面的新消息，不要丢失状态或从零开始："


def detect_auto_context_payload(content: str) -> dict[str, Any] | None:
    """Detect auto-generated carryover/summarization prompts so UI can render a compact card."""
    raw = str(content or "").strip()
    if not raw:
        return None
    if raw.startswith("Conversation to summarize:") and ("=== MESSAGE " in raw or "<system_info>" in raw or len(raw) > 400):
        return {
            "kind": "summary",
            "title": "会话压缩摘要",
            "reason": "客户端自动上下文压缩",
            "context": raw,
            "userText": "",
            "charCount": len(raw),
        }
    if raw.startswith("## 会话状态恢复（原底层会话已重置"):
        idx = raw.find(_RECOVERY_END_MARKER)
        if idx >= 0:
            end_pos = idx + len(_RECOVERY_END_MARKER)
            ctx_part = raw[:end_pos].strip()
            user_tail = raw[end_pos:].strip()
        else:
            ctx_part = raw
            user_tail = ""
        return {
            "kind": "recovery",
            "title": "会话续接上下文",
            "reason": "会话过期或中断自动补全",
            "context": ctx_part,
            "userText": user_tail,
            "charCount": len(ctx_part),
        }
    return None


def build_continuity_carryover(messages: list[dict[str, Any]], *, max_chars: int = 8000, reason: str = "") -> str:
    """Summarize existing chat transcript into a compact continuity header when underlying session resets."""
    from . import session_discovery

    usable = [
        m for m in (messages or [])
        if str(m.get("role") or "") in ("user", "assistant", "tool")
        and str(m.get("kind") or "text") not in ("thought", "reasoning")
        and str(m.get("content") or "").strip()
    ]
    if not usable:
        return ""
    head_lines = [
        "## 会话状态恢复（原底层会话已重置，以下为已保留的真实对话上下文）",
    ]
    if reason:
        head_lines.append(f"- 恢复原因：{reason}")
    first_user = next((m for m in usable if m.get("role") == "user"), None)
    selected: list[dict[str, Any]] = []
    if first_user:
        selected.append(first_user)
    for m in usable[-10:]:
        if m is not first_user:
            selected.append(m)
    body_lines: list[str] = []
    used = 0
    for m in selected:
        role = {"user": "用户", "assistant": "助手", "tool": "工具"}.get(str(m.get("role")), "记录")
        content = session_discovery._redact_secrets(str(m.get("content") or "").strip())
        if len(content) > 1200:
            content = content[:800] + "\n…[clipped]…\n" + content[-300:]
        entry = f"### {role}\n{content}"
        if used + len(entry) > max_chars:
            break
        body_lines.append(entry)
        used += len(entry)
    if not body_lines:
        return ""
    return "\n\n".join([*head_lines, *body_lines, "---\n请基于以上已发生的对话继续处理用户下面的新消息，不要丢失状态或从零开始："])


def sync_native_session_tail(storage: Any, chat: dict[str, Any]) -> int:
    """Backfill any missed user/assistant turns from native CLI storage into chat_messages on reconnect."""
    from . import session_discovery

    acp_sid = str(chat.get("acp_session_id") or "").strip()
    harness = str(chat.get("harness") or "").strip().lower()
    cid = int(chat.get("id") or 0)
    if not acp_sid or cid <= 0 or not harness:
        return 0
    adapter_map = {
        "opencode": "local_opencode",
        "devin": "local_devin",
        "codex": "local_codex",
        "claude-code": "local_claude",
        "deepseek-harness": "local_dsh",
        "agy": "local_agy",
    }
    prefix = adapter_map.get(harness)
    if not prefix:
        return 0
    try:
        detail = session_discovery.get_source_detail(storage, source_key=f"{prefix}:{acp_sid}", limit=80)
    except Exception:
        return 0
    if not detail.get("ok"):
        return 0
    native_msgs = [
        m for m in (detail.get("messages") or [])
        if str(m.get("role") or "") in ("user", "assistant") and str(m.get("content") or "").strip()
    ]
    if not native_msgs:
        return 0
    existing = storage.list_chat_messages(cid, limit=400)
    seen = {
        (str(m.get("role") or ""), " ".join(str(m.get("content") or "").split())[:240])
        for m in existing
    }
    added = 0
    for nm in native_msgs[-20:]:
        role = str(nm.get("role") or "")
        content = str(nm.get("content") or "").strip()
        sig = (role, " ".join(content.split())[:240])
        if sig in seen:
            continue
        seen.add(sig)
        msg_meta: dict[str, Any] = {"syncedFromNative": True, "nativeSource": f"{prefix}:{acp_sid}"}
        store_content = content
        if role == "user":
            detected = detect_auto_context_payload(content)
            if detected:
                store_content = detected["userText"]
                msg_meta["carryoverContext"] = {
                    "content": detected["context"],
                    "kind": detected["kind"],
                    "title": detected["title"],
                    "reason": detected["reason"],
                    "charCount": detected["charCount"],
                    "source": "native-sync",
                }
        storage.add_chat_message(
            cid,
            role=role,
            kind=str(nm.get("kind") or "text"),
            content=store_content,
            status="complete",
            meta=msg_meta,
        )
        added += 1
    return added
