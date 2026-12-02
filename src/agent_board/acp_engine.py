"""Core ACP / CLI engine primitives: error classification, orphan cleanup, and streaming coalescing.

Stdlib-only so maintenance-gateway remains self-contained without pip dependencies.
"""
from __future__ import annotations

import os
import random
import re
import subprocess
import threading
import time
from typing import Any, Callable

from .acp_config import kill_process_tree

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

SESSION_LOCK_RETRY_DELAYS: tuple[float, ...] = (0.55, 1.35)
STREAM_FLUSH_BYTES = 512
STREAM_FLUSH_INTERVAL_SEC = 0.08

_AUTH_ERR_RE = re.compile(
    r"not\s+logged\s+in|auth\s+login|requires?\s+login|unauthoriz|invalid\s+api\s+key"
    r"|authenticated|authentication|\b401\b|未登录|请先登录|授权|认证失败",
    re.IGNORECASE,
)
_RATE_LIMIT_RE = re.compile(
    r"\b429\b|rate[\s_-]*limit|too\s+many\s+requests|quota\s+exceeded|overloaded"
    r"|resource_exhausted|请求过于频繁|限流|配额已用尽",
    re.IGNORECASE,
)
_SESSION_LOCKED_RE = re.compile(
    r"already\s+open\s+in\s+another\s+process|session\s+is\s+locked|session_locked"
    r"|lock\s+held\s+by|acquire_session_lock",
    re.IGNORECASE,
)
_SESSION_MISSING_RE = re.compile(
    r"session\s+not\s+found|conversation\s+not\s+found|no\s+such\s+session|invalid\s+session"
    r"|unknown\s+session|thread\s+not\s+found|could\s+not\s+(?:load|resume|find)\s+session"
    r"|session\s+expired|resum(?:e|ing)\s+.*(?:failed|missing|corrupt)",
    re.IGNORECASE,
)
_TRANSPORT_ERR_RE = re.compile(
    r"broken\s+pipe|\beof\b|closed|not\s+running|not\s+available|process\s+exited"
    r"|connection\s+reset|pipe\s+is\s+being\s+closed|session\s+not\s+found|not\s+found",
    re.IGNORECASE,
)


def classify_runtime_error(
    exc_or_text: Any,
    *,
    code: int | None = None,
    data: Any = None,
) -> dict[str, Any]:
    """Classify an ACP/CLI runtime error into a canonical kind and retryability."""
    err_code = code if code is not None else getattr(exc_or_text, "code", None)
    err_data = data if data is not None else getattr(exc_or_text, "data", None)
    text = str(exc_or_text or "")
    data_kind = ""
    if isinstance(err_data, dict):
        data_kind = str(err_data.get("cognition.ai/errorKind") or err_data.get("errorKind") or "").strip().lower()

    if _AUTH_ERR_RE.search(text):
        return {"kind": "auth", "retryable": False, "errorKind": data_kind or "auth"}
    if _RATE_LIMIT_RE.search(text):
        return {"kind": "rate_limit", "retryable": False, "errorKind": data_kind or "rate_limit"}
    if err_code == -32015 or data_kind == "session_locked" or _SESSION_LOCKED_RE.search(text):
        return {"kind": "session_locked", "retryable": True, "errorKind": data_kind or "session_locked"}
    if err_code in (-32016, -32002) or _SESSION_MISSING_RE.search(text):
        return {"kind": "session_missing", "retryable": True, "errorKind": data_kind or "session_missing"}
    if _TRANSPORT_ERR_RE.search(text):
        return {"kind": "transport", "retryable": True, "errorKind": data_kind or "transport"}
    return {"kind": "unknown", "retryable": False, "errorKind": data_kind}


def backoff_delay(attempt: int, delays: tuple[float, ...] = SESSION_LOCK_RETRY_DELAYS) -> float:
    """Return a polite jittered backoff delay (±15%) for bounded retries."""
    if not delays:
        return 0.5
    idx = max(0, min(int(attempt), len(delays) - 1))
    base = float(delays[idx])
    return max(0.1, base * (0.85 + random.random() * 0.30))


def _read_process_cmdline(pid: int) -> str:
    """Best-effort read of another process's command line; returns '' on failure."""
    if pid <= 0:
        return ""
    if os.name == "nt":
        ps_cmd = (
            f"$p = Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}' "
            "-ErrorAction SilentlyContinue; if ($p) { $p.CommandLine }"
        )
        try:
            res = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=2.0,
                creationflags=_CREATE_NO_WINDOW,
            )
            return str(res.stdout or "").strip()
        except Exception:
            return ""
    proc_cmd = f"/proc/{int(pid)}/cmdline"
    try:
        with open(proc_cmd, "rb") as fh:
            raw = fh.read()
        return raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
    except OSError:
        return ""


def _is_owned_acp_cmdline(cmdline: str, expected_harness: str = "") -> bool:
    low = str(cmdline or "").strip().lower()
    if not low:
        return False
    # Never touch GUI/IDE desktop hosts; only headless ACP child processes.
    has_acp_mode = (" acp" in low) or ("--profile acp" in low) or ("agent stdio" in low)
    if not has_acp_mode:
        return False
    if "--agent-type summarizer" in low or "--agent-type codemap" in low:
        return False
    harness = str(expected_harness or "").strip().lower()
    if not harness:
        return True
    tokens = {
        "devin": ("devin",),
        "opencode": ("opencode",),
        "deepseek-harness": ("dsh", "deepseek"),
        "kilocode": ("kilocode",),
        "goose": ("goose",),
        "minimax-code": ("mcode", "minimax"),
        "grok": ("grok",),
    }.get(harness, (harness,))
    return any(tok in low for tok in tokens)


def terminate_owned_acp_pid(pid: int | None, expected_harness: str = "") -> bool:
    """Terminate an orphaned headless ACP child persisted from a prior gateway run.

    Refuses to touch self, parent PID, or non-ACP desktop applications.
    """
    try:
        target = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if target <= 0 or target in (os.getpid(), os.getppid()):
        return False
    cmdline = _read_process_cmdline(target)
    if not _is_owned_acp_cmdline(cmdline, expected_harness):
        return False
    kill_process_tree(target)
    return True


class StreamingChunkBuffer:
    """Coalesces rapid token deltas per (chat_id, message_key) to cut SQLite write amplification."""

    def __init__(
        self,
        *,
        flush_bytes: int = STREAM_FLUSH_BYTES,
        flush_interval: float = STREAM_FLUSH_INTERVAL_SEC,
    ) -> None:
        self.flush_bytes = max(64, int(flush_bytes))
        self.flush_interval = max(0.01, float(flush_interval))
        self._lock = threading.RLock()
        self._bufs: dict[tuple[int, str], dict[str, Any]] = {}

    def append(
        self,
        chat_id: int,
        role: str,
        kind: str,
        key: str,
        chunk: str,
        streaming: bool,
        turn_id: str,
    ) -> bool:
        """Buffer a chunk; returns True when flush threshold is reached."""
        if not chunk:
            return False
        cid = int(chat_id)
        map_key = (cid, str(key))
        now = time.monotonic()
        with self._lock:
            entry = self._bufs.get(map_key)
            if entry is None:
                entry = {
                    "role": role,
                    "kind": kind,
                    "turn_id": turn_id,
                    "streaming": bool(streaming),
                    "chunks": [chunk],
                    "byte_len": len(chunk),
                    "first_ts": now,
                }
                self._bufs[map_key] = entry
            else:
                entry["chunks"].append(chunk)
                entry["byte_len"] += len(chunk)
                entry["streaming"] = bool(streaming)
                if turn_id:
                    entry["turn_id"] = turn_id
            if not streaming:
                return True
            return entry["byte_len"] >= self.flush_bytes or (now - entry["first_ts"]) >= self.flush_interval

    def flush_chat(
        self,
        chat_id: int,
        writer_fn: Callable[[int, str, str, str, str, bool, str], None],
    ) -> int:
        """Atomically pop and flush all buffered entries for one chat_id."""
        cid = int(chat_id)
        with self._lock:
            keys = [k for k in self._bufs if k[0] == cid]
            if not keys:
                return 0
            items = [(k[1], self._bufs.pop(k)) for k in keys]
        for msg_key, entry in items:
            merged = "".join(entry["chunks"])
            if merged:
                writer_fn(
                    cid,
                    entry["role"],
                    entry["kind"],
                    msg_key,
                    merged,
                    entry["streaming"],
                    entry["turn_id"],
                )
        return len(items)

    def clear_chat(self, chat_id: int) -> None:
        cid = int(chat_id)
        with self._lock:
            for k in [k for k in self._bufs if k[0] == cid]:
                self._bufs.pop(k, None)

    def peek_overlay(self, chat_id: int) -> dict[str, str]:
        """Return currently buffered unflushed text keyed by message_key."""
        cid = int(chat_id)
        with self._lock:
            return {
                k[1]: "".join(v["chunks"])
                for k, v in self._bufs.items()
                if k[0] == cid and v.get("chunks")
            }
