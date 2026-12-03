"""Native multi-turn streaming CLI driver for Agent Board chat runtime.

Supports real multi-turn sessions (with native session IDs and JSONL streaming)
for local developer CLIs such as Codex, Claude Code, OpenCode, Gemini CLI,
and Aider using only the Python standard library.
"""
from __future__ import annotations

import codecs
import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .acp_config import kill_process_tree

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
CLI_CHAT_HARNESSES = frozenset({"codex", "claude-code", "codebuddy", "opencode", "gemini-cli", "agy", "aider", "deepseek-harness", "zcode", "minimax-code", "grok"})


def supports_cli_chat(spec: dict[str, Any] | None) -> bool:
    if not isinstance(spec, dict):
        return False
    hid = str(spec.get("id") or "").strip().lower()
    return bool(spec.get("supportsExec") and (hid in CLI_CHAT_HARNESSES or spec.get("supportsChat")))


def _clip_json(obj: Any, limit: int = 1200) -> str:
    try:
        text = json.dumps(obj, ensure_ascii=False, indent=2)
    except Exception:
        text = str(obj)
    text = text.strip()
    if len(text) > limit:
        text = text[:limit] + "\n…"
    return text


def _extract_text_parts(val: Any) -> str:
    if isinstance(val, str):
        return val
    if isinstance(val, dict):
        if isinstance(val.get("text"), str):
            return val.get("text") or ""
        if "content" in val and val.get("content") is not val:
            return _extract_text_parts(val.get("content"))
    if isinstance(val, list):
        return "".join(_extract_text_parts(item) for item in val)
    return ""


_CLAUDE_PERM_MAP = {
    "plan": "plan", "read-only": "plan",
    "manual": "manual",
    "acceptedits": "acceptEdits", "workspace-write": "acceptEdits",
    "dontask": "dontAsk",
    "auto": "auto", "full-auto": "auto",
    "bypasspermissions": "bypassPermissions", "bypass": "bypassPermissions",
    "dangerous": "bypassPermissions", "yolo": "bypassPermissions",
    "danger-full-access": "bypassPermissions", "yes": "bypassPermissions",
}


def _claude_permission_args(harness_id: str, permission_mode: str) -> list[str]:
    """Build permission CLI flags for Claude-family harnesses without leaking unsupported flags to CodeBuddy."""
    hid = str(harness_id or "").strip().lower()
    perm = str(permission_mode or "default").strip().lower()
    mapped = _CLAUDE_PERM_MAP.get(perm)
    if not mapped:
        return []
    if hid == "claude-code" and mapped == "bypassPermissions":
        return ["--dangerously-skip-permissions", "--permission-mode", "bypassPermissions"]
    return ["--permission-mode", mapped]


def interactive_permission_args(harness_id: str, permission_mode: str, *, resuming: bool = False) -> list[str]:
    """Map permission_mode to CLI flags for interactive terminal launch/resume."""
    hid = str(harness_id or "").strip().lower()
    perm = str(permission_mode or "default").strip().lower()
    if not perm or perm == "default":
        return []
    if hid in ("claude-code", "codebuddy"):
        return _claude_permission_args(hid, perm)
    if hid == "codex":
        if perm in ("bypass", "dangerous", "bypasspermissions", "yolo", "yes"):
            return ["--dangerously-bypass-approvals-and-sandbox"]
        if perm in ("read-only", "workspace-write", "danger-full-access"):
            return ["-c", f'sandbox_mode="{perm}"'] if resuming else ["-s", perm]
        if perm in ("approve-for-me", "full-auto"):
            return ["-c", 'sandbox_mode="workspace-write"'] if resuming else ["--approve-for-me"]
        return []
    if hid == "devin":
        devin_perm = {
            "auto": "auto", "read-only": "auto",
            "accept-edits": "accept-edits", "workspace-write": "accept-edits",
            "smart": "smart", "full-auto": "smart",
            "dangerous": "dangerous", "bypass": "dangerous",
            "bypasspermissions": "dangerous", "danger-full-access": "dangerous",
            "yolo": "dangerous", "yes": "dangerous",
        }.get(perm)
        return ["--permission-mode", devin_perm] if devin_perm else []
    if hid == "gemini-cli":
        if perm in ("plan", "read-only"):
            return ["--approval-mode", "plan"]
        if perm in ("auto_edit", "workspace-write"):
            return ["--approval-mode", "auto_edit"]
        if perm == "sandbox-auto_edit":
            return ["--sandbox", "--approval-mode", "auto_edit"]
        if perm == "sandbox-yolo":
            return ["--sandbox", "--approval-mode", "yolo"]
        if perm in ("yolo", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yes"):
            return ["--approval-mode", "yolo"]
        return []
    if hid == "agy":
        if perm in ("plan", "read-only"):
            return ["--mode", "plan"]
        if perm in ("accept-edits", "workspace-write"):
            return ["--mode", "accept-edits"]
        if perm == "sandbox-accept-edits":
            return ["--sandbox", "--mode", "accept-edits"]
        if perm in ("auto", "full-auto"):
            return ["--mode", "auto"]
        if perm == "sandbox-auto":
            return ["--sandbox", "--mode", "auto"]
        if perm in ("bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo", "yes"):
            return ["--dangerously-skip-permissions"]
        return []
    if hid == "aider":
        if perm in ("yes", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo", "full-auto"):
            return ["--yes"]
        if perm == "yes-no-commit":
            return ["--yes", "--no-auto-commits"]
        if perm in ("dry-run", "read-only", "plan"):
            return ["--dry-run"]
        return []
    return []


def build_terminal_resume_argv(
    harness_id: str,
    binary: str,
    session_id: str = "",
    model: str = "",
    permission_mode: str = "default",
) -> list[str]:
    hid = str(harness_id or "").strip().lower()
    sid = str(session_id or "").strip()
    mod = str(model or "").strip()
    args: list[str] = []
    if hid == "codex":
        if sid:
            args.extend(["resume", sid])
        if mod:
            args.extend(["-m", mod])
    elif hid in ("claude-code", "codebuddy"):
        if sid:
            args.extend(["--resume", sid])
        if mod:
            args.extend(["--model", mod])
    elif hid == "opencode":
        if sid:
            args.extend(["--session", sid])
    elif hid == "gemini-cli":
        if sid:
            args.extend(["--resume", sid])
        if mod:
            args.extend(["-m", mod])
    elif hid == "agy":
        if sid:
            args.extend(["--resume", sid])
        if mod:
            args.extend(["--model", mod])
    elif hid == "devin":
        if mod:
            args.extend(["--model", mod])
    elif hid == "aider":
        if mod:
            args.extend(["--model", mod])
    elif hid == "deepseek-harness":
        if sid:
            args.extend(["--profile", "headless", "--session-id", sid])
        else:
            args.extend(["--profile", "web"])
    elif hid == "zcode":
        if sid:
            args.extend(["--resume", sid])
        if mod:
            args.extend(["--model", mod])
    elif hid == "minimax-code":
        if sid:
            args.extend(["--session", sid])
        if mod:
            args.extend(["--model", mod])
    elif hid == "grok":
        if sid:
            args.extend(["--resume", sid])
        if mod:
            args.extend(["-m", mod])
    args.extend(interactive_permission_args(hid, permission_mode, resuming=bool(sid)))
    return [binary, *args]


def build_turn_argv(
    harness_id: str,
    binary: str,
    prompt: str,
    *,
    session_id: str = "",
    model: str = "",
    permission_mode: str = "default",
    effort: str = "",
) -> tuple[list[str], str | None, str | None]:
    """Build native CLI argv, optional stdin payload, and optional temp file path."""
    hid = str(harness_id or "").strip().lower()
    sid = str(session_id or "").strip()
    mod = str(model or "").strip()
    eff = str(effort or "").strip()
    perm = str(permission_mode or "default").strip().lower()
    prompt_str = str(prompt or "")
    stdin_text: str | None = None
    temp_file: str | None = None

    if hid == "codex":
        if sid:
            args = ["exec", "resume", sid, "--json", "--skip-git-repo-check"]
            # `codex exec resume` rejects `-s` and `--approve-for-me`; use `-c sandbox_mode=...`.
            if perm in ("read-only", "workspace-write", "danger-full-access"):
                args.extend(["-c", f'sandbox_mode="{perm}"'])
            elif perm in ("approve-for-me", "full-auto"):
                args.extend(["-c", 'sandbox_mode="workspace-write"'])
            elif perm in ("bypass", "dangerous", "bypasspermissions", "yolo", "yes"):
                args.append("--dangerously-bypass-approvals-and-sandbox")
        else:
            args = ["exec", "--json", "--skip-git-repo-check"]
            if perm == "read-only":
                args.extend(["-s", "read-only"])
            elif perm == "workspace-write":
                args.extend(["-s", "workspace-write"])
            elif perm in ("approve-for-me", "full-auto"):
                args.append("--approve-for-me")
            elif perm == "danger-full-access":
                args.extend(["-s", "danger-full-access"])
            elif perm in ("bypass", "dangerous", "bypasspermissions", "yolo", "yes"):
                args.append("--dangerously-bypass-approvals-and-sandbox")
        if eff:
            args.extend(["-c", f"model_reasoning_effort={eff}"])
        if mod:
            args.extend(["-m", mod])
        args.append("-")
        stdin_text = prompt_str

    elif hid in ("claude-code", "codebuddy"):
        args = ["-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        if sid:
            args.extend(["--resume", sid])
        args.extend(_claude_permission_args(hid, perm))
        if eff:
            args.extend(["--effort", eff])
        if mod:
            args.extend(["--model", mod])
        stdin_text = prompt_str

    elif hid == "opencode":
        args = ["run", "--format", "json", "--thinking"]
        if sid:
            args.extend(["--session", sid])
        if perm in ("plan", "read-only"):
            # plan agent 只读不写，正好承载面板的只读档位。
            args.extend(["--agent", "plan"])
        elif perm in ("auto", "workspace-write", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo", "yes"):
            args.append("--auto")
        if mod:
            eff_model = f"{mod}#{eff}" if (eff and "#" not in mod) else mod
            args.extend(["-m", eff_model])
        if len(prompt_str) > (4000 if os.name == "nt" else 6000):
            fd, temp_file = tempfile.mkstemp(prefix="flowops-opencode-", suffix=".md")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(prompt_str)
            args.extend(["-f", temp_file, "Please read the attached prompt file and respond accordingly."])
        else:
            args.append(prompt_str)

    elif hid == "gemini-cli":
        args = ["-p", "--output-format", "stream-json"]
        if sid:
            args.extend(["--resume", sid])
        if perm in ("plan", "read-only"):
            args.extend(["--approval-mode", "plan"])
        elif perm in ("auto_edit", "workspace-write"):
            args.extend(["--approval-mode", "auto_edit"])
        elif perm == "sandbox-auto_edit":
            args.extend(["--sandbox", "--approval-mode", "auto_edit"])
        elif perm == "sandbox-yolo":
            args.extend(["--sandbox", "--approval-mode", "yolo"])
        elif perm in ("yolo", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yes"):
            args.extend(["--approval-mode", "yolo"])
        if mod:
            args.extend(["-m", mod])
        stdin_text = prompt_str

    elif hid == "agy":
        args = ["--output-format", "stream-json"]
        if sid:
            args.extend(["--resume", sid])
        if perm in ("plan", "read-only"):
            args.extend(["--mode", "plan"])
        elif perm in ("accept-edits", "workspace-write"):
            args.extend(["--mode", "accept-edits"])
        elif perm == "sandbox-accept-edits":
            args.extend(["--sandbox", "--mode", "accept-edits"])
        elif perm in ("auto", "full-auto"):
            args.extend(["--mode", "auto"])
        elif perm == "sandbox-auto":
            args.extend(["--sandbox", "--mode", "auto"])
        elif perm in ("bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo", "yes"):
            args.append("--dangerously-skip-permissions")
        if eff:
            args.extend(["--effort", eff])
        if mod:
            args.extend(["--model", mod])
        if len(prompt_str) > (4000 if os.name == "nt" else 6000) or (os.name == "nt" and binary.lower().endswith((".cmd", ".bat"))):
            # 跨客户端交接可能超过 Windows 命令行上限，长输入走 CLI 的逐行 JSON 协议。
            args.extend(["--input-format", "stream-json"])
            stdin_text = json.dumps({"event": "user", "message": {"content": prompt_str}}, ensure_ascii=False) + "\n"
        else:
            args.append(f"--print={prompt_str}")

    elif hid == "aider":
        args = ["--no-pretty", "--no-stream"]
        if perm == "dry-run":
            args.append("--dry-run")
        elif perm == "yes-no-commit":
            args.extend(["--yes", "--no-auto-commits"])
        elif perm in ("yes", "workspace-write", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo"):
            args.append("--yes")
        if eff:
            args.extend(["--reasoning-effort", eff])
        if mod:
            args.extend(["--model", mod])
        if len(prompt_str) > (4000 if os.name == "nt" else 6000):
            fd, temp_file = tempfile.mkstemp(prefix="flowops-aider-", suffix=".md")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(prompt_str)
            args.extend(["--message-file", temp_file])
        else:
            args.extend(["--message", prompt_str])

    elif hid == "deepseek-harness":
        args = ["--profile", "headless", "--json"]
        if sid:
            args.extend(["--session-id", sid])
        args.append("-")
        stdin_text = prompt_str

    elif hid == "zcode":
        zmode = "build"
        if perm in ("plan", "read-only"):
            zmode = "plan"
        elif perm in ("edit", "workspace-write", "accept-edits", "acceptedits"):
            zmode = "edit"
        elif perm in ("guarded", "smart", "auto"):
            zmode = "guarded"
        elif perm in ("yolo", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yes"):
            zmode = "yolo"
        args = ["--prompt", prompt_str, "--mode", zmode, "--output-format", "stream-json", "--no-color"]
        if sid:
            args.extend(["--resume", sid])
        if eff:
            args.extend(["--effort", eff])
        if mod:
            args.extend(["--model", mod])

    elif hid == "minimax-code":
        mc_perm = "smart"
        if perm in ("full", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo", "yes"):
            mc_perm = "full"
        elif perm == "off":
            mc_perm = "off"
        args = ["exec", "--input", "-", "--input-format", "text", "--prompt-mode", "coding",
                "--permission", mc_perm, "--output-format", "stream-json"]
        if sid:
            args.extend(["--session", sid])
        if eff:
            args.extend(["--effort", eff])
        if mod:
            args.extend(["--model", mod])
        stdin_text = prompt_str

    elif hid == "grok":
        if len(prompt_str) > (4000 if os.name == "nt" else 6000):
            fd, temp_file = tempfile.mkstemp(prefix="flowops-grok-", suffix=".md")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(prompt_str)
            args = ["--no-auto-update", "--prompt-file", temp_file, "--output-format", "streaming-json"]
        else:
            args = ["--no-auto-update", "-p", prompt_str, "--output-format", "streaming-json"]
        if sid:
            args.extend(["--resume", sid])
        gperm = "default"
        if perm in ("plan", "read-only"):
            gperm = "plan"
        elif perm in ("acceptedits", "accept-edits", "workspace-write", "edit"):
            gperm = "acceptEdits"
        elif perm in ("auto",):
            gperm = "auto"
        elif perm in ("dontask", "dont-ask"):
            gperm = "dontAsk"
        elif perm in ("always-approve", "yolo", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yes"):
            gperm = "bypassPermissions"
        args.extend(["--permission-mode", gperm])
        if eff:
            args.extend(["--effort", eff])
        if mod:
            args.extend(["-m", mod])

    else:
        args = [prompt_str]

    argv = [binary, *args]
    if os.name == "nt" and binary.lower().endswith((".cmd", ".bat")):
        argv = ["cmd.exe", "/c", *argv]
    elif os.name == "nt" and binary.lower().endswith(".ps1"):
        argv = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", binary, *args]
    return argv, stdin_text, temp_file


class _TurnParserState:
    def __init__(
        self,
        harness_id: str,
        *,
        on_session_id: Callable[[str], None] | None = None,
        on_text_delta: Callable[[str, str], None] | None = None,
        on_thought_delta: Callable[[str, str], None] | None = None,
        on_tool_update: Callable[[str, str, str, str, str], None] | None = None,
        on_usage: Callable[[dict[str, Any]], None] | None = None,
        on_init: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.harness_id = str(harness_id or "").strip().lower()
        self.on_session_id = on_session_id
        self.on_text_delta = on_text_delta
        self.on_thought_delta = on_thought_delta
        self.on_tool_update = on_tool_update
        self.on_usage = on_usage
        self.on_init = on_init

        self.session_id = ""
        self.error_text = ""
        self.usage: dict[str, Any] = {}
        self.applied_permission_mode = ""
        self.init_meta: dict[str, Any] = {}
        self.saw_json = False
        self.had_text = False
        self.emitted_text_len: dict[str, int] = {}
        self.emitted_thought_len: dict[str, int] = {}
        self.claude_streamed_text = False
        self.claude_streamed_thought = False
        self.claude_tools: dict[str, str] = {}
        self.fallback_lines: list[str] = []

    def _set_session(self, sid: str) -> None:
        sid = str(sid or "").strip()
        if sid and sid != self.session_id:
            self.session_id = sid
            if self.on_session_id:
                self.on_session_id(sid)

    def _emit_incremental_text(self, key: str, full_text: str) -> None:
        if not full_text:
            return
        prev = self.emitted_text_len.get(key, 0)
        if len(full_text) <= prev:
            return
        delta = full_text[prev:]
        self.emitted_text_len[key] = len(full_text)
        if delta:
            self.had_text = True
            if self.on_text_delta:
                self.on_text_delta(key, delta)

    def _emit_incremental_thought(self, key: str, full_text: str) -> None:
        if not full_text:
            return
        prev = self.emitted_thought_len.get(key, 0)
        if len(full_text) <= prev:
            return
        delta = full_text[prev:]
        self.emitted_thought_len[key] = len(full_text)
        if delta and self.on_thought_delta:
            self.on_thought_delta(key, delta)

    def feed_line(self, line: str) -> None:
        raw = line.rstrip("\r\n")
        stripped = raw.strip()
        if not stripped:
            return
        if self.harness_id == "aider":
            self.had_text = True
            if self.on_text_delta:
                self.on_text_delta("aider:main", raw + "\n")
            return
        try:
            obj = json.loads(stripped)
        except Exception:
            self.fallback_lines.append(raw)
            if not self.saw_json and not stripped.startswith("{"):
                # Stream plain-text CLIs immediately if no JSON envelope was seen.
                self.had_text = True
                if self.on_text_delta:
                    self.on_text_delta(f"{self.harness_id}:plain", raw + "\n")
            return

        if not isinstance(obj, dict):
            return
        self.saw_json = True
        if self.harness_id == "codex":
            self._handle_codex(obj)
        elif self.harness_id in ("claude-code", "codebuddy"):
            self._handle_claude(obj)
        elif self.harness_id == "opencode":
            self._handle_opencode(obj)
        elif self.harness_id == "gemini-cli":
            self._handle_gemini(obj)
        elif self.harness_id == "agy":
            self._handle_agy(obj)
        elif self.harness_id == "deepseek-harness":
            self._handle_deepseek(obj)
        elif self.harness_id == "zcode":
            self._handle_zcode(obj)
        elif self.harness_id == "minimax-code":
            self._handle_mcode(obj)
        elif self.harness_id == "grok":
            self._handle_grok(obj)
        else:
            self._handle_generic(obj)

    def _handle_codex(self, obj: dict[str, Any]) -> None:
        etype = str(obj.get("type") or "")
        if etype == "thread.started":
            self._set_session(str(obj.get("thread_id") or ""))
            return
        if etype in ("item.started", "item.updated", "item.completed"):
            item = obj.get("item")
            if not isinstance(item, dict):
                return
            iid = str(item.get("id") or "codex-msg")
            itype = str(item.get("type") or "")
            if itype == "agent_message":
                text = _extract_text_parts(item.get("text") if "text" in item else item.get("content"))
                self._emit_incremental_text("agent:" + iid, text)
            elif itype == "reasoning":
                text = _extract_text_parts(item.get("text") if "text" in item else item.get("summary"))
                self._emit_incremental_thought("thought:" + iid, text)
            elif itype in ("command_execution", "file_change", "mcp_tool_call", "web_search", "tool_call"):
                status = "complete" if etype == "item.completed" else "in_progress"
                if item.get("status") in ("failed", "error"):
                    status = "error"
                title = str(
                    item.get("command")
                    or item.get("tool")
                    or item.get("name")
                    or item.get("query")
                    or itype
                )
                out_parts: list[str] = []
                if item.get("aggregated_output"):
                    out_parts.append(str(item["aggregated_output"])[:1400])
                elif item.get("changes"):
                    out_parts.append(_clip_json(item["changes"], 900))
                elif item.get("arguments"):
                    out_parts.append(_clip_json(item["arguments"], 700))
                if item.get("exit_code") is not None:
                    out_parts.append(f"exit_code={item['exit_code']}")
                if self.on_tool_update:
                    self.on_tool_update("tool:" + iid, title[:200], itype, status, "\n".join(out_parts))
            return
        if etype == "turn.completed":
            usage = obj.get("usage")
            if isinstance(usage, dict):
                self.usage = usage
                if self.on_usage:
                    self.on_usage(usage)
            return
        if etype in ("error", "turn.failed"):
            err = obj.get("error")
            msg = err.get("message") if isinstance(err, dict) else (obj.get("message") or str(err or etype))
            if msg:
                self.error_text = str(msg)[:1400]

    def _handle_claude(self, obj: dict[str, Any]) -> None:
        if obj.get("session_id"):
            self._set_session(str(obj.get("session_id") or ""))
        etype = str(obj.get("type") or "")
        if etype == "system" and str(obj.get("subtype") or "") == "init":
            pm = str(obj.get("permissionMode") or "").strip()
            meta: dict[str, Any] = {}
            if pm:
                self.applied_permission_mode = pm
                meta["appliedPermissionMode"] = pm
            if obj.get("claude_code_version"):
                meta["cliVersion"] = str(obj["claude_code_version"])[:40]
            if isinstance(obj.get("sandbox_enabled"), bool):
                meta["sandboxEnabled"] = obj["sandbox_enabled"]
            if meta:
                self.init_meta.update(meta)
                if self.on_init:
                    self.on_init(dict(self.init_meta))
            return
        if etype == "stream_event":
            ev = obj.get("event")
            if not isinstance(ev, dict):
                return
            if ev.get("type") == "content_block_delta":
                delta = ev.get("delta") or {}
                dtype = str(delta.get("type") or "")
                idx = str(ev.get("index") or 0)
                if dtype == "text_delta" and delta.get("text"):
                    self.claude_streamed_text = True
                    self.had_text = True
                    if self.on_text_delta:
                        self.on_text_delta("claude:text:" + idx, str(delta["text"]))
                elif dtype == "thinking_delta" and delta.get("thinking"):
                    self.claude_streamed_thought = True
                    if self.on_thought_delta:
                        self.on_thought_delta("claude:thought:" + idx, str(delta["thinking"]))
            return
        if etype == "assistant":
            msg = obj.get("message") or {}
            content = msg.get("content") or []
            if not isinstance(content, list):
                return
            for idx, block in enumerate(content):
                if not isinstance(block, dict):
                    continue
                btype = str(block.get("type") or "")
                if btype == "text" and block.get("text") and not self.claude_streamed_text:
                    self._emit_incremental_text(f"claude:assistant:{idx}", str(block["text"]))
                elif btype == "thinking" and block.get("thinking") and not self.claude_streamed_thought:
                    self._emit_incremental_thought(f"claude:assist-thought:{idx}", str(block["thinking"]))
                elif btype == "tool_use":
                    tid = str(block.get("id") or f"tool-{idx}")
                    name = str(block.get("name") or "tool")
                    self.claude_tools[tid] = name
                    if self.on_tool_update:
                        self.on_tool_update("tool:" + tid, name, "tool", "in_progress", _clip_json(block.get("input") or {}, 900))
            return
        if etype == "user":
            msg = obj.get("message") or {}
            content = msg.get("content") or []
            if not isinstance(content, list):
                return
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                tid = str(block.get("tool_use_id") or "")
                name = self.claude_tools.get(tid, "tool")
                status = "error" if block.get("is_error") else "complete"
                out = _extract_text_parts(block.get("content"))[:1400]
                if self.on_tool_update and tid:
                    self.on_tool_update("tool:" + tid, name, "tool", status, out)
            return
        if etype == "result":
            usage = dict(obj.get("usage") or {}) if isinstance(obj.get("usage"), dict) else {}
            if obj.get("total_cost_usd") is not None:
                usage["total_cost_usd"] = obj.get("total_cost_usd")
            if usage:
                self.usage = usage
                if self.on_usage:
                    self.on_usage(usage)
            if obj.get("is_error"):
                self.error_text = str(obj.get("result") or "Claude Code execution error")[:1400]
            elif not self.had_text and isinstance(obj.get("result"), str) and obj["result"].strip():
                self.had_text = True
                if self.on_text_delta:
                    self.on_text_delta("claude:result", obj["result"])

    def _handle_opencode(self, obj: dict[str, Any]) -> None:
        sid = obj.get("sessionID") or obj.get("sessionId") or obj.get("session_id")
        if sid:
            self._set_session(str(sid))
        etype = str(obj.get("type") or "")
        part = obj.get("part") if isinstance(obj.get("part"), dict) else obj
        if etype in ("text", "text_delta", "message"):
            text = str(part.get("text") or obj.get("text") or _extract_text_parts(obj.get("content")))
            pid = str(part.get("id") or "opencode:text")
            if etype == "text_delta":
                if text:
                    self.had_text = True
                    if self.on_text_delta:
                        self.on_text_delta(pid, text)
            else:
                self._emit_incremental_text(pid, text)
        elif etype in ("reasoning", "thinking"):
            text = str(part.get("text") or obj.get("text") or "")
            self._emit_incremental_thought(str(part.get("id") or "opencode:thought"), text)
        elif etype in ("tool_use", "tool_call"):
            tid = str(part.get("callID") or part.get("id") or "oc-tool")
            name = str(part.get("tool") or part.get("name") or "tool")
            st = part.get("state") if isinstance(part.get("state"), dict) else {}
            status = str(st.get("status") or part.get("status") or "complete")
            out = str(st.get("output") or st.get("error") or _clip_json(st.get("input") or part.get("input") or {}, 900))
            if self.on_tool_update:
                self.on_tool_update("tool:" + tid, name, "tool", "error" if status == "error" else ("in_progress" if status in ("pending", "running") else "complete"), out[:1400])
        elif etype == "step_finish":
            tokens = part.get("tokens")
            if isinstance(tokens, dict):
                self.usage = tokens
                if self.on_usage:
                    self.on_usage(tokens)
        elif etype == "error":
            err = obj.get("error")
            msg = err.get("message") if isinstance(err, dict) else (obj.get("message") or str(err or "OpenCode error"))
            self.error_text = str(msg)[:1400]

    def _handle_gemini(self, obj: dict[str, Any]) -> None:
        if obj.get("session_id") or obj.get("sessionId"):
            self._set_session(str(obj.get("session_id") or obj.get("sessionId")))
        etype = str(obj.get("type") or "")
        if etype == "message" and obj.get("role") == "assistant":
            text = _extract_text_parts(obj.get("content"))
            if obj.get("delta"):
                if text:
                    self.had_text = True
                    if self.on_text_delta:
                        self.on_text_delta("gemini:msg", text)
            else:
                self._emit_incremental_text("gemini:msg", text)
        elif etype == "tool_use":
            tid = str(obj.get("tool_id") or obj.get("id") or "gemini-tool")
            if self.on_tool_update:
                self.on_tool_update("tool:" + tid, str(obj.get("tool_name") or "tool"), "tool", "in_progress", _clip_json(obj.get("parameters") or {}, 900))
        elif etype == "tool_result":
            tid = str(obj.get("tool_id") or obj.get("id") or "gemini-tool")
            if self.on_tool_update:
                self.on_tool_update("tool:" + tid, "tool", "tool", str(obj.get("status") or "complete"), str(obj.get("output") or "")[:1400])
        elif etype == "result":
            if isinstance(obj.get("stats"), dict):
                self.usage = obj["stats"]
                if self.on_usage:
                    self.on_usage(self.usage)
            if obj.get("status") == "error":
                self.error_text = str(obj.get("error") or "Gemini CLI error")[:1400]
        elif etype == "error":
            self.error_text = str(obj.get("message") or obj.get("error") or "Gemini CLI error")[:1400]

    def _handle_agy(self, obj: dict[str, Any]) -> None:
        if obj.get("conversation_id"):
            self._set_session(str(obj.get("conversation_id")))
        ev = str(obj.get("event") or "")
        if ev == "step_update":
            upd = obj.get("step_update") if isinstance(obj.get("step_update"), dict) else {}
            if upd.get("conversation_id"):
                self._set_session(str(upd.get("conversation_id")))
            step_idx = str(upd.get("step_index") if upd.get("step_index") is not None else 0)
            step_type = str(upd.get("step_type") or "")
            if upd.get("thinking_delta") and self.on_thought_delta:
                self.on_thought_delta("agy:thought:" + step_idx, str(upd["thinking_delta"]))
            if upd.get("text_delta"):
                self.had_text = True
                if self.on_text_delta:
                    self.on_text_delta("agy:text:" + step_idx, str(upd["text_delta"]))
            elif step_type == "agent_response" and upd.get("text"):
                self._emit_incremental_text("agy:text:" + step_idx, str(upd["text"]))
            elif step_type and step_type not in ("user_input", "agent_response"):
                state_raw = str(upd.get("state") or "").upper()
                status = "error" if state_raw in ("ERROR", "FAILED") else ("complete" if state_raw == "DONE" else "in_progress")
                title = str(upd.get("tool_name") or upd.get("name") or step_type)
                out = str(upd.get("output") or upd.get("error") or _clip_json(upd.get("input") or upd.get("arguments") or {}, 900))
                if self.on_tool_update:
                    self.on_tool_update("tool:agy:" + step_idx, title[:200], step_type, status, out[:1400])
            if isinstance(upd.get("usage"), dict) and upd["usage"]:
                self.usage = upd["usage"]
                if self.on_usage:
                    self.on_usage(self.usage)
            return
        if ev == "result":
            res = obj.get("result") if isinstance(obj.get("result"), dict) else {}
            if res.get("conversation_id"):
                self._set_session(str(res.get("conversation_id")))
            if isinstance(res.get("usage"), dict) and res["usage"]:
                self.usage = res["usage"]
                if self.on_usage:
                    self.on_usage(self.usage)
            status = str(res.get("status") or "").upper()
            if status in ("ERROR", "FAILED") or res.get("error"):
                self.error_text = str(res.get("error") or res.get("response") or "Antigravity CLI error")[:1400]
            elif not self.had_text and isinstance(res.get("response"), str) and res["response"].strip():
                self.had_text = True
                if self.on_text_delta:
                    self.on_text_delta("agy:result", res["response"])
            return
        if ev == "error":
            self.error_text = str(obj.get("message") or obj.get("error") or "Antigravity CLI error")[:1400]

    def _handle_deepseek(self, obj: dict[str, Any]) -> None:
        sid = obj.get("sessionId") or obj.get("session_id")
        if sid:
            self._set_session(str(sid))
        etype = str(obj.get("type") or obj.get("event") or "").lower()
        if etype in ("error", "run.failed", "turn.failed"):
            err = obj.get("error")
            msg = err.get("message") if isinstance(err, dict) else (obj.get("message") or str(err or etype))
            if msg:
                self.error_text = str(msg)[:1400]
            return
        if isinstance(obj.get("usage"), dict) and obj["usage"]:
            self.usage = obj["usage"]
            if self.on_usage:
                self.on_usage(self.usage)
        if etype in ("tool_call", "tool.started", "tool.completed", "tool_result"):
            tid = str(obj.get("id") or obj.get("callId") or obj.get("toolCallId") or "dsh-tool")
            name = str(obj.get("name") or obj.get("tool") or "tool")
            status = "error" if obj.get("isError") or etype == "tool.failed" else ("complete" if "completed" in etype or "result" in etype else "in_progress")
            out = str(obj.get("output") or obj.get("result") or _clip_json(obj.get("arguments") or obj.get("input") or {}, 900))
            if self.on_tool_update:
                self.on_tool_update("tool:" + tid, name[:200], "tool", status, out[:1400])
            return
        thought = _extract_text_parts(obj.get("reasoning") or obj.get("thinking") or obj.get("thought"))
        if thought:
            self._emit_incremental_thought("dsh:thought", thought)
        text = _extract_text_parts(obj.get("delta") or obj.get("text") or obj.get("content") or obj.get("message") or obj.get("result"))
        if text:
            self.had_text = True
            if self.on_text_delta:
                self.on_text_delta("dsh:msg", text)

    def _handle_zcode(self, obj: dict[str, Any]) -> None:
        sid = obj.get("sessionId") or obj.get("session_id")
        if sid:
            self._set_session(str(sid))
        etype = str(obj.get("type") or obj.get("event") or "")
        payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else obj
        usage_obj = obj.get("usage") if isinstance(obj.get("usage"), dict) else payload.get("usage")
        if isinstance(usage_obj, dict) and usage_obj:
            self.usage = usage_obj
            if self.on_usage:
                self.on_usage(self.usage)
        if etype in ("error", "turn.failed") or payload.get("error"):
            err = payload.get("error")
            msg = err.get("message") if isinstance(err, dict) else str(err or obj.get("message") or etype)
            self.error_text = str(msg)[:1400]
            return
        if etype in ("tool.updated", "tool.started", "tool.completed", "tool_call", "tool_call_update"):
            tid = str(payload.get("toolCallId") or payload.get("id") or "zcode-tool")
            name = str(payload.get("toolName") or payload.get("name") or payload.get("tool") or "tool")
            result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
            status = "error" if result.get("success") is False or payload.get("status") == "error" else (
                "complete" if result or "completed" in etype or payload.get("kind") == "result" else "in_progress")
            out = str(result.get("content") or payload.get("output") or _clip_json(payload.get("input") or payload.get("arguments") or {}, 900))
            if self.on_tool_update:
                self.on_tool_update("tool:" + tid, name[:200], "tool", status, out[:1400])
            return
        kind = str(payload.get("kind") or payload.get("field") or "")
        delta = str(payload.get("delta") or payload.get("text") or "")
        if delta and ("reason" in kind or "think" in kind):
            self._emit_incremental_thought("zcode:thought", delta) if not payload.get("delta") else (
                self.on_thought_delta and self.on_thought_delta("zcode:thought", delta))
            return
        if delta:
            self.had_text = True
            if self.on_text_delta:
                self.on_text_delta("zcode:text", delta)
            return
        if etype in ("result", "turn.completed") or payload.get("response") or payload.get("output"):
            text = _extract_text_parts(payload.get("response") or payload.get("output") or payload.get("result"))
            if text and not self.had_text:
                self.had_text = True
                if self.on_text_delta:
                    self.on_text_delta("zcode:result", text)

    def _handle_mcode(self, obj: dict[str, Any]) -> None:
        sid = obj.get("sessionId") or obj.get("session_id")
        if sid:
            self._set_session(str(sid))
        etype = str(obj.get("type") or "")
        if isinstance(obj.get("usage"), dict) and obj["usage"]:
            self.usage = obj["usage"]
            if self.on_usage:
                self.on_usage(self.usage)
        item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
        itype = str(item.get("type") or "")
        iid = str(item.get("id") or "mcode-item")
        if itype == "agent_message":
            delta = str(item.get("contentDelta") or "")
            if delta:
                self.had_text = True
                if self.on_text_delta:
                    self.on_text_delta("mcode:text:" + iid, delta)
            else:
                text = _extract_text_parts(item.get("content") or item.get("text"))
                self._emit_incremental_text("mcode:text:" + iid, text)
            return
        if itype == "reasoning":
            delta = str(item.get("contentDelta") or "")
            if delta and self.on_thought_delta:
                self.on_thought_delta("mcode:thought:" + iid, delta)
            else:
                self._emit_incremental_thought("mcode:thought:" + iid, _extract_text_parts(item.get("content") or item.get("text")))
            return
        if itype in ("tool_call", "command_execution", "file_change", "mcp_tool_call") or etype.startswith("item."):
            name = str(item.get("title") or item.get("toolName") or item.get("name") or item.get("command") or itype or "tool")
            status = "error" if item.get("status") in ("failed", "error") else (
                "complete" if etype == "item.completed" or item.get("status") in ("completed", "complete") else "in_progress")
            out = str(item.get("output") or item.get("error") or item.get("content") or _clip_json(item.get("input") or item.get("arguments") or {}, 900))
            if self.on_tool_update and itype:
                self.on_tool_update("tool:" + iid, name[:200], itype, status, out[:1400])
            return
        if etype in ("turn.failed", "exec.completed", "exec.result"):
            status = str(obj.get("status") or "")
            err = obj.get("error")
            msg = err.get("message") if isinstance(err, dict) else str(err or obj.get("message") or "")
            if status and status != "succeeded" and msg:
                self.error_text = msg[:1400]
            output = _extract_text_parts(obj.get("output") or obj.get("response"))
            if output and not self.had_text:
                self.had_text = True
                if self.on_text_delta:
                    self.on_text_delta("mcode:result", output)

    def _handle_grok(self, obj: dict[str, Any]) -> None:
        if obj.get("sessionId"):
            self._set_session(str(obj.get("sessionId")))
        etype = str(obj.get("type") or "")
        if etype == "text" and obj.get("data"):
            self.had_text = True
            if self.on_text_delta:
                self.on_text_delta("grok:text", str(obj["data"]))
            return
        if etype == "thought" and obj.get("data") and self.on_thought_delta:
            self.on_thought_delta("grok:thought", str(obj["data"]))
            return
        if etype in ("tool_call", "tool_call_update"):
            tid = str(obj.get("toolCallId") or obj.get("id") or "grok-tool")
            status_raw = str(obj.get("status") or "")
            status = "error" if status_raw in ("failed", "error") else ("complete" if status_raw in ("completed", "complete") else "in_progress")
            out = str(obj.get("rawOutput") or _clip_json(obj.get("rawInput") or {}, 900))
            if self.on_tool_update:
                self.on_tool_update("tool:" + tid, str(obj.get("title") or obj.get("toolName") or "tool")[:200], str(obj.get("kind") or "tool"), status, out[:1400])
            return
        if etype in ("usage", "end") and isinstance(obj.get("usage"), dict):
            self.usage = obj["usage"]
            if self.on_usage:
                self.on_usage(self.usage)
        if etype == "error":
            self.error_text = str(obj.get("message") or obj.get("error") or "Grok CLI error")[:1400]

    def _handle_generic(self, obj: dict[str, Any]) -> None:
        text = _extract_text_parts(obj.get("text") or obj.get("content") or obj.get("result"))
        if text:
            self.had_text = True
            if self.on_text_delta:
                self.on_text_delta("generic:msg", text)


class CliTurnRunner:
    """Runs one native CLI turn with live incremental stdout streaming and cancellation."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._cancelled = False

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            proc = self._proc
        if proc and proc.poll() is None:
            if os.name != "nt":
                import signal
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except (ProcessLookupError, OSError):
                    try:
                        proc.terminate()
                    except OSError:
                        pass
            else:
                try:
                    proc.terminate()
                except OSError:
                    pass
            pid = proc.pid

            def _force_kill() -> None:
                time.sleep(0.6)
                if proc.poll() is None:
                    kill_process_tree(pid)

            threading.Thread(target=_force_kill, daemon=True).start()

    def run_turn(
        self,
        harness_id: str,
        binary: str,
        cwd: str,
        prompt: str,
        *,
        session_id: str = "",
        model: str = "",
        permission_mode: str = "default",
        effort: str = "",
        on_session_id: Callable[[str], None] | None = None,
        on_text_delta: Callable[[str, str], None] | None = None,
        on_thought_delta: Callable[[str, str], None] | None = None,
        on_tool_update: Callable[[str, str, str, str, str], None] | None = None,
        on_usage: Callable[[dict[str, Any]], None] | None = None,
        on_init: Callable[[dict[str, Any]], None] | None = None,
        on_stderr: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        argv, stdin_text, temp_file = build_turn_argv(
            harness_id,
            binary,
            prompt,
            session_id=session_id,
            model=model,
            permission_mode=permission_mode,
            effort=effort,
        )
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_PAGER"] = "cat"
        env["PAGER"] = "cat"
        env["LESS"] = "-FRX"
        env["GCM_INTERACTIVE"] = "never"
        env["NO_COLOR"] = "1"
        env.setdefault("CI", "1")
        env.setdefault("TERM", "dumb")
        if str(harness_id or "").strip().lower() == "deepseek-harness":
            p = str(permission_mode or "default").strip().lower()
            if p in ("plan", "read-only"):
                env["DSH_PERMISSION_MODE"] = "read-only"
            elif p in ("bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo", "yes"):
                env["DSH_PERMISSION_MODE"] = "danger-full-access"
            else:
                env["DSH_PERMISSION_MODE"] = "workspace-write"

        stderr_lines: list[str] = []
        parser = _TurnParserState(
            harness_id,
            on_session_id=on_session_id,
            on_text_delta=on_text_delta,
            on_thought_delta=on_thought_delta,
            on_tool_update=on_tool_update,
            on_usage=on_usage,
            on_init=on_init,
        )
        try:
            popen_kwargs: dict[str, Any] = {
                "cwd": cwd,
                "env": env,
                "stdin": subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = _CREATE_NO_WINDOW
            else:
                popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen(argv, **popen_kwargs)
            with self._lock:
                self._proc = proc
                already_cancelled = self._cancelled or (cancel_event is not None and cancel_event.is_set())
            if already_cancelled:
                self.cancel()

            stdin_thread: threading.Thread | None = None
            if stdin_text is not None and proc.stdin is not None:
                def _write_stdin() -> None:
                    assert proc.stdin is not None
                    try:
                        proc.stdin.write(stdin_text.encode("utf-8"))
                        proc.stdin.flush()
                    except OSError:
                        pass
                    finally:
                        try:
                            proc.stdin.close()
                        except OSError:
                            pass

                stdin_thread = threading.Thread(target=_write_stdin, name="cli-turn-stdin", daemon=True)
                stdin_thread.start()

            def _read_stderr() -> None:
                assert proc.stderr is not None
                dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
                buf = ""
                while True:
                    try:
                        chunk = proc.stderr.read1(4096)  # type: ignore[attr-defined]
                    except AttributeError:
                        chunk = proc.stderr.read(4096)
                    if not chunk:
                        break
                    buf += dec.decode(chunk)
                    while "\n" in buf:
                        line, buf = buf.split("\n", 1)
                        s = line.strip()
                        if s:
                            stderr_lines.append(s[:500])
                            if on_stderr:
                                on_stderr(s[:500])
                tail = (buf + dec.decode(b"", final=True)).strip()
                if tail:
                    stderr_lines.append(tail[:500])
                    if on_stderr:
                        on_stderr(tail[:500])

            err_thread = threading.Thread(target=_read_stderr, daemon=True)
            err_thread.start()

            turn_done = threading.Event()
            if cancel_event is not None:
                def _watch_cancel() -> None:
                    while not turn_done.is_set() and proc.poll() is None:
                        if cancel_event.wait(0.15):
                            if not turn_done.is_set():
                                self.cancel()
                            return
                threading.Thread(target=_watch_cancel, daemon=True).start()

            assert proc.stdout is not None
            dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
            buf = ""
            while True:
                try:
                    chunk = proc.stdout.read1(4096)  # type: ignore[attr-defined]
                except AttributeError:
                    chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                buf += dec.decode(chunk)
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    parser.feed_line(line)
            rem = buf + dec.decode(b"", final=True)
            if rem.strip():
                parser.feed_line(rem)

            rc = proc.wait()
            turn_done.set()
            if stdin_thread is not None:
                stdin_thread.join(timeout=1.0)
            err_thread.join(timeout=2.0)

            with self._lock:
                cancelled = self._cancelled or (cancel_event is not None and cancel_event.is_set())

            if cancelled:
                return {
                    "sessionId": parser.session_id or session_id,
                    "stopReason": "cancelled",
                    "usage": parser.usage,
                    "appliedPermissionMode": parser.applied_permission_mode,
                    "error": "",
                }
            if parser.error_text:
                return {
                    "sessionId": parser.session_id or session_id,
                    "stopReason": "error",
                    "usage": parser.usage,
                    "appliedPermissionMode": parser.applied_permission_mode,
                    "error": parser.error_text,
                }
            if rc != 0 and not parser.had_text:
                err_msg = "\n".join(stderr_lines[-5:] or parser.fallback_lines[-5:]) or f"CLI exited with code {rc}"
                return {
                    "sessionId": parser.session_id or session_id,
                    "stopReason": "error",
                    "usage": parser.usage,
                    "appliedPermissionMode": parser.applied_permission_mode,
                    "error": err_msg[:1400],
                }
            return {
                "sessionId": parser.session_id or session_id,
                "stopReason": "end_turn",
                "usage": parser.usage,
                "appliedPermissionMode": parser.applied_permission_mode,
                "error": "",
            }
        finally:
            try:
                turn_done.set()
            except Exception:
                pass
            with self._lock:
                proc_ref = self._proc
                self._proc = None
            if proc_ref is not None:
                if proc_ref.poll() is None:
                    try:
                        proc_ref.terminate()
                        proc_ref.wait(timeout=0.5)
                    except Exception:
                        kill_process_tree(proc_ref.pid)
                for stream_name in ("stdin", "stdout", "stderr"):
                    try:
                        s = getattr(proc_ref, stream_name, None)
                        if s:
                            s.close()
                    except Exception:
                        pass
            if temp_file:
                try:
                    os.remove(temp_file)
                except OSError:
                    pass
