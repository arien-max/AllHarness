"""OpenAI-compatible API provider registry and streaming client for Agent Board."""
from __future__ import annotations

import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from .security import write_private_text


def _mask_key(secret: str) -> str:
    raw = str(secret or "").strip()
    if not raw:
        return ""
    if len(raw) <= 8:
        return raw[:2] + "••••"
    return raw[:4] + "••••" + raw[-4:]


def _is_masked_key(value: str) -> bool:
    s = str(value or "").strip()
    return not s or "••••" in s or "***" in s


def normalize_chat_completions_url(base_url: str) -> str:
    raw = str(base_url or "").strip().rstrip("/")
    if not raw:
        return ""
    if raw.endswith("/chat/completions"):
        return raw
    parts = urlsplit(raw)
    path = (parts.path or "").rstrip("/")
    if not path:
        return raw + "/v1/chat/completions"
    return raw + "/chat/completions"


def _slug_id(text: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", str(text or "").strip().lower()).strip("-")
    return slug[:48] or f"api-{int(time.time())}"


class OpenAiProviderStore:
    """Thread-safe JSON store for OpenAI-compatible LLM providers."""

    def __init__(self, config_path: Path):
        self.config_path = Path(config_path)
        parent = self.config_path.parent
        parent_existed = parent.exists()
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix" and not parent_existed:
            try:
                os.chmod(parent, 0o700)
            except OSError:
                pass
        self._lock = threading.RLock()

    def _read_raw(self) -> dict[str, Any]:
        if not self.config_path.exists():
            return {"providers": []}
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("providers"), list):
                return data
            if isinstance(data, list):
                return {"providers": data}
        except Exception:
            pass
        return {"providers": []}

    def _write_raw(self, data: dict[str, Any]) -> None:
        write_private_text(self.config_path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")

    @staticmethod
    def _sanitize(entry: dict[str, Any], *, include_secret: bool = False) -> dict[str, Any]:
        key = str(entry.get("apiKey") or "").strip()
        out = {
            "id": str(entry.get("id") or ""),
            "name": str(entry.get("name") or entry.get("model") or entry.get("id") or ""),
            "baseUrl": str(entry.get("baseUrl") or ""),
            "endpointUrl": normalize_chat_completions_url(str(entry.get("baseUrl") or "")),
            "model": str(entry.get("model") or ""),
            "apiKeyMasked": _mask_key(key),
            "hasApiKey": bool(key),
            "temperature": float(entry.get("temperature") if entry.get("temperature") is not None else 0.2),
            "maxTokens": int(entry.get("maxTokens") or 4096),
            "timeoutSec": int(entry.get("timeoutSec") or 120),
            "stream": entry.get("stream", True) is not False,
            "useForChat": entry.get("useForChat", True) is not False,
            "useForCompression": entry.get("useForCompression", True) is not False,
            "isDefaultCompressor": bool(entry.get("isDefaultCompressor")),
            "systemPrompt": str(entry.get("systemPrompt") or ""),
            "updatedAt": str(entry.get("updatedAt") or ""),
        }
        if include_secret:
            out["apiKey"] = key
        return out

    def list_providers(self, *, include_secrets: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            rows = [
                self._sanitize(x, include_secret=include_secrets)
                for x in (self._read_raw().get("providers") or [])
                if isinstance(x, dict) and str(x.get("id") or "").strip()
            ]
        return rows

    def get_provider(
        self,
        provider_id: str = "",
        *,
        purpose: str = "chat",
        include_secret: bool = False,
    ) -> dict[str, Any] | None:
        items = self.list_providers(include_secrets=include_secret)
        if not items:
            return None
        pid = str(provider_id or "").strip()
        if pid:
            pid_low = pid.lower()
            for item in items:
                if item["id"].lower() == pid_low or item["model"].lower() == pid_low or item["name"].lower() == pid_low:
                    return item
        if purpose == "compress":
            comp = [x for x in items if x.get("useForCompression", True)]
            for x in comp:
                if x.get("isDefaultCompressor"):
                    return x
            if comp:
                return comp[0]
        if purpose == "chat":
            chat_items = [x for x in items if x.get("useForChat", True)]
            if chat_items:
                return chat_items[0]
        return items[0]

    def upsert_provider(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {"ok": False, "error": "无效的配置载荷"}
        name = "".join(ch for ch in str(payload.get("name") or "").strip() if ord(ch) >= 32)[:80]
        base_url = str(payload.get("baseUrl") or "").strip()
        model = "".join(ch for ch in str(payload.get("model") or "").strip() if ord(ch) >= 32)[:160]
        if not base_url or not (base_url.startswith("http://") or base_url.startswith("https://")):
            return {"ok": False, "error": "请填写合法的 Base URL（http:// 或 https://）"}
        if not model:
            return {"ok": False, "error": "请填写模型名称（例如 deepseek-chat / gpt-4o-mini）"}
        if not name:
            name = model

        raw_id = str(payload.get("id") or "").strip().lower()
        pid = _slug_id(raw_id or f"{name}-{model}")

        try:
            temp = float(payload.get("temperature") if payload.get("temperature") not in (None, "") else 0.2)
        except (TypeError, ValueError):
            temp = 0.2
        temp = max(0.0, min(2.0, temp))

        try:
            max_tokens = int(payload.get("maxTokens") or 4096)
        except (TypeError, ValueError):
            max_tokens = 4096
        max_tokens = max(128, min(65536, max_tokens))

        try:
            timeout_sec = int(payload.get("timeoutSec") or 120)
        except (TypeError, ValueError):
            timeout_sec = 120
        timeout_sec = max(10, min(600, timeout_sec))

        raw_key = str(payload.get("apiKey") or "").strip()
        is_default_comp = bool(payload.get("isDefaultCompressor"))

        with self._lock:
            data = self._read_raw()
            entries = [x for x in (data.get("providers") or []) if isinstance(x, dict)]
            existing = next((x for x in entries if str(x.get("id") or "").lower() == pid.lower()), None)
            api_key = str(existing.get("apiKey") or "") if existing else ""
            if raw_key and not _is_masked_key(raw_key):
                api_key = raw_key
            if payload.get("clearApiKey") is True:
                api_key = ""

            if not entries and payload.get("isDefaultCompressor") is None:
                is_default_comp = True

            if is_default_comp:
                for e in entries:
                    e["isDefaultCompressor"] = False

            entry = {
                "id": existing.get("id") if existing else pid,
                "name": name,
                "baseUrl": base_url.rstrip("/"),
                "model": model,
                "apiKey": api_key,
                "temperature": temp,
                "maxTokens": max_tokens,
                "timeoutSec": timeout_sec,
                "stream": payload.get("stream", True) is not False,
                "useForChat": payload.get("useForChat", True) is not False,
                "useForCompression": payload.get("useForCompression", True) is not False,
                "isDefaultCompressor": is_default_comp,
                "systemPrompt": str(payload.get("systemPrompt") or "").strip()[:4000],
                "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            entries = [x for x in entries if str(x.get("id") or "").lower() != entry["id"].lower()]
            entries.append(entry)
            data["providers"] = entries
            self._write_raw(data)

        return {
            "ok": True,
            "provider": self._sanitize(entry),
            "items": self.list_providers(),
            "message": f"已保存 OpenAI 兼容模型配置：{name}",
        }

    def delete_provider(self, provider_id: str) -> dict[str, Any]:
        pid = str(provider_id or "").strip().lower()
        if not pid:
            return {"ok": False, "error": "缺少 providerId"}
        with self._lock:
            data = self._read_raw()
            entries = [x for x in (data.get("providers") or []) if isinstance(x, dict)]
            new_entries = [x for x in entries if str(x.get("id") or "").lower() != pid]
            if len(new_entries) == len(entries):
                return {"ok": False, "error": f"未找到配置: {provider_id}"}
            if new_entries and not any(x.get("isDefaultCompressor") for x in new_entries):
                comp = next((x for x in new_entries if x.get("useForCompression", True)), new_entries[0])
                comp["isDefaultCompressor"] = True
            data["providers"] = new_entries
            self._write_raw(data)
        return {"ok": True, "items": self.list_providers(), "message": "已删除模型配置"}

    def set_default_compressor(self, provider_id: str) -> dict[str, Any]:
        pid = str(provider_id or "").strip().lower()
        with self._lock:
            data = self._read_raw()
            entries = [x for x in (data.get("providers") or []) if isinstance(x, dict)]
            found = False
            for x in entries:
                match = str(x.get("id") or "").lower() == pid
                x["isDefaultCompressor"] = match
                if match:
                    x["useForCompression"] = True
                    found = True
            if not found:
                return {"ok": False, "error": f"未找到配置: {provider_id}"}
            data["providers"] = entries
            self._write_raw(data)
        return {"ok": True, "items": self.list_providers(), "message": "已设为默认压缩模型"}


def _build_ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _extract_error_message(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                return f"HTTP {exc.code}: {err.get('message') or raw[:300]}"
            if err:
                return f"HTTP {exc.code}: {str(err)[:300]}"
        return f"HTTP {exc.code}: {raw[:300]}"
    except Exception:
        return f"HTTP {exc.code}: {exc.reason}"


def stream_chat_completion(
    provider: dict[str, Any],
    messages: list[dict[str, str]],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    stream: bool | None = None,
    timeout_sec: int | None = None,
    on_delta: Callable[[str], None] | None = None,
    on_thought: Callable[[str], None] | None = None,
    on_usage: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Call an OpenAI-compatible /chat/completions endpoint with streaming support."""
    endpoint = normalize_chat_completions_url(str(provider.get("baseUrl") or ""))
    if not endpoint:
        raise ValueError("OpenAI API 配置缺少 Base URL")
    model = str(provider.get("model") or "").strip()
    if not model:
        raise ValueError("OpenAI API 配置缺少模型名")

    use_stream = provider.get("stream", True) is not False if stream is None else bool(stream)
    temp = float(provider.get("temperature") if temperature is None else temperature)
    max_tok = int(provider.get("maxTokens") or 4096) if max_tokens is None else int(max_tokens)
    timeout = int(provider.get("timeoutSec") or 120) if timeout_sec is None else int(timeout_sec)

    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if use_stream else "application/json",
        "User-Agent": "FlowOps-AgentBoard/1.0",
    }
    api_key = str(provider.get("apiKey") or "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    body_obj: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": temp,
        "max_tokens": max_tok,
        "stream": use_stream,
    }
    if use_stream:
        body_obj["stream_options"] = {"include_usage": True}

    def _open_request(payload_obj: dict[str, Any]):
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload_obj, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        return urllib.request.urlopen(req, timeout=timeout, context=_build_ssl_context())

    try:
        resp = _open_request(body_obj)
    except urllib.error.HTTPError as exc:
        if use_stream and exc.code == 400 and "stream_options" in body_obj:
            body_obj.pop("stream_options", None)
            try:
                resp = _open_request(body_obj)
            except urllib.error.HTTPError as exc2:
                raise RuntimeError(_extract_error_message(exc2)) from exc2
        else:
            raise RuntimeError(_extract_error_message(exc)) from exc
    except Exception as exc:
        raise RuntimeError(f"请求 OpenAI API 失败: {exc}") from exc

    text_parts: list[str] = []
    thought_parts: list[str] = []
    usage_data: dict[str, Any] = {}
    stop_reason = "end_turn"

    with resp:
        ctype = str(resp.headers.get("Content-Type") or "").lower()
        if not use_stream or ("text/event-stream" not in ctype and "application/json" in ctype):
            raw_json = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw_json)
            choices = parsed.get("choices") or []
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                thought = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
                content = str(msg.get("content") or "")
                if thought:
                    thought_parts.append(thought)
                    if on_thought:
                        on_thought(thought)
                if content:
                    text_parts.append(content)
                    if on_delta:
                        on_delta(content)
                if choices[0].get("finish_reason"):
                    stop_reason = str(choices[0]["finish_reason"])
            if isinstance(parsed.get("usage"), dict):
                usage_data = parsed["usage"]
                if on_usage:
                    on_usage(usage_data)
            return {
                "text": "".join(text_parts),
                "thought": "".join(thought_parts),
                "usage": usage_data,
                "stopReason": stop_reason,
                "model": str(parsed.get("model") or model),
            }

        for raw_line in resp:
            if cancel_event is not None and cancel_event.is_set():
                stop_reason = "cancelled"
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or line.startswith(":"):
                continue
            if line.startswith("data:"):
                data_str = line[5:].strip()
            else:
                continue
            if data_str == "[DONE]":
                break
            try:
                chunk = json.loads(data_str)
            except Exception:
                continue
            if not isinstance(chunk, dict):
                continue
            if isinstance(chunk.get("usage"), dict) and chunk["usage"]:
                usage_data = chunk["usage"]
                if on_usage:
                    on_usage(usage_data)
            choices = chunk.get("choices") or []
            if not choices or not isinstance(choices[0], dict):
                continue
            choice0 = choices[0]
            delta = choice0.get("delta") or {}
            if isinstance(delta, dict):
                r_delta = delta.get("reasoning_content") or delta.get("reasoning")
                if isinstance(r_delta, str) and r_delta:
                    thought_parts.append(r_delta)
                    if on_thought:
                        on_thought(r_delta)
                c_delta = delta.get("content")
                if isinstance(c_delta, str) and c_delta:
                    text_parts.append(c_delta)
                    if on_delta:
                        on_delta(c_delta)
            if choice0.get("finish_reason"):
                stop_reason = str(choice0["finish_reason"])

    return {
        "text": "".join(text_parts),
        "thought": "".join(thought_parts),
        "usage": usage_data,
        "stopReason": stop_reason,
        "model": model,
    }


def build_openai_messages(
    history_rows: list[dict[str, Any]],
    new_prompt: str,
    *,
    system_prompt: str = "",
) -> list[dict[str, str]]:
    """Build OpenAI chat/completions messages from SQLite chat_messages rows."""
    messages: list[dict[str, str]] = []
    if str(system_prompt or "").strip():
        messages.append({"role": "system", "content": str(system_prompt).strip()})
    for row in history_rows or []:
        role = str(row.get("role") or "")
        kind = str(row.get("kind") or "text")
        if role not in ("user", "assistant") or kind != "text":
            continue
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        content = str(meta.get("handoffPayload") or row.get("content") or "").strip()
        if not content:
            continue
        messages.append({"role": role, "content": content})
    if str(new_prompt or "").strip():
        messages.append({"role": "user", "content": str(new_prompt).strip()})
    return messages


def test_provider_connection(provider: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    chunks = 0

    def _count(_delta: str) -> None:
        nonlocal chunks
        chunks += 1

    res = stream_chat_completion(
        provider,
        [{"role": "user", "content": "Reply with OK only."}],
        temperature=0.0,
        max_tokens=16,
        timeout_sec=min(30, int(provider.get("timeoutSec") or 30)),
        on_delta=_count,
    )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return {
        "ok": True,
        "latencyMs": elapsed_ms,
        "reply": (res.get("text") or "").strip()[:120],
        "streamChunks": chunks,
        "model": res.get("model") or provider.get("model"),
        "usage": res.get("usage") or {},
    }
