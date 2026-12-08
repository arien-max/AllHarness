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

# 2026 主流 agent 模型已进入 1M 上下文时代；这里保存的是“单次输出预算”
# 与“模型上下文窗口”两个不同概念，避免继续把二者混成一个 4096 上限。
MIN_OUTPUT_TOKENS = 128
DEFAULT_OUTPUT_TOKENS = 25_000
MAX_OUTPUT_TOKENS = 1_048_576
MIN_CONTEXT_TOKENS = 4_096
DEFAULT_CONTEXT_TOKENS = 1_048_576
MAX_CONTEXT_TOKENS = 4_194_304


def _bounded_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        number = default
    return max(minimum, min(maximum, number))


def _key_state(entry: dict[str, Any], now: int | None = None) -> tuple[str, int, bool, int]:
    """Return (active_key, expires_at, expired, expired_at) for a stored provider."""
    key = str((entry or {}).get("apiKey") or "").strip()
    expired_at = int((entry or {}).get("apiKeyExpiredAt") or 0)
    return key, 0, False, expired_at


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


def _slug_text(text: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", str(text or "").strip().lower()).strip("-")


def _slug_id(text: str) -> str:
    slug = _slug_text(text)
    return slug[:48] or f"api-{int(time.time())}"


def _suffixed_slug(text: str, suffix: str) -> str:
    base = _slug_text(text) or "api"
    keep = max(1, 48 - len(suffix))
    return (base[:keep].rstrip("-") or "api") + suffix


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
        stored_key, expires_at, expired, expired_at = _key_state(entry)
        key = stored_key
        expires_in = 0
        out = {
            "id": str(entry.get("id") or ""),
            "name": str(entry.get("name") or entry.get("model") or entry.get("id") or ""),
            "baseUrl": str(entry.get("baseUrl") or ""),
            "endpointUrl": normalize_chat_completions_url(str(entry.get("baseUrl") or "")),
            "model": str(entry.get("model") or ""),
            "apiKeyMasked": _mask_key(key),
            "hasApiKey": bool(key),
            "apiKeyExpired": bool(expired or (not key and expired_at)),
            "apiKeyExpiresAt": expires_at if key else 0,
            "apiKeyExpiresInSec": expires_in,
            "temperature": float(entry.get("temperature") if entry.get("temperature") is not None else 0.2),
            "maxTokens": _bounded_int(entry.get("maxTokens"), DEFAULT_OUTPUT_TOKENS, MIN_OUTPUT_TOKENS, MAX_OUTPUT_TOKENS),
            "contextTokens": _bounded_int(entry.get("contextTokens"), DEFAULT_CONTEXT_TOKENS, MIN_CONTEXT_TOKENS, MAX_CONTEXT_TOKENS),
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
            data = self._read_raw()

            rows = [
                self._sanitize(x, include_secret=include_secrets)
                for x in (data.get("providers") or [])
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
        # 自动 ID 以模型为基准；名称只是展示名。旧逻辑用 name-model 拼接，
        # 名称缺省等于模型时会出现 deepseek-v4.1-flash-deepseek-v4.1-flash 这种重复 ID。
        pid = _slug_id(raw_id or model)

        try:
            temp = float(payload.get("temperature") if payload.get("temperature") not in (None, "") else 0.2)
        except (TypeError, ValueError):
            temp = 0.2
        temp = max(0.0, min(2.0, temp))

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
            if not raw_id:
                # 同一个 endpoint+model 视为同一条连接配置（避免重复卡片）；
                # 同模型但不同 endpoint 自动追加宿主后缀，避免静默互相覆盖。
                wanted_cfg = (base_url.rstrip("/").lower(), model)
                endpoint_existing = next(
                    (
                        x for x in entries
                        if (str(x.get("baseUrl") or "").rstrip("/").lower(), str(x.get("model") or "")) == wanted_cfg
                    ),
                    None,
                )
                if endpoint_existing:
                    pid = str(endpoint_existing.get("id") or pid)
                else:
                    taken = {str(x.get("id") or "").lower() for x in entries}
                    if pid.lower() in taken:
                        host_slug = _slug_id(urlsplit(base_url).netloc or base_url)
                        stem = f"{model}-{host_slug}" if host_slug != pid else model
                        seq = 2
                        candidate = _slug_id(stem)
                        while candidate.lower() in taken:
                            suffix = f"-{seq}"
                            candidate = _suffixed_slug(stem, suffix)
                            seq += 1
                        pid = candidate
            existing = next((x for x in entries if str(x.get("id") or "").lower() == pid.lower()), None)
            max_input = payload.get("maxTokens")
            if max_input in (None, "") and existing:
                max_input = existing.get("maxTokens")
            max_tokens = _bounded_int(max_input, DEFAULT_OUTPUT_TOKENS, MIN_OUTPUT_TOKENS, MAX_OUTPUT_TOKENS)
            context_input = payload.get("contextTokens")
            if context_input in (None, "") and existing:
                context_input = existing.get("contextTokens")
            context_tokens = _bounded_int(context_input, DEFAULT_CONTEXT_TOKENS, MIN_CONTEXT_TOKENS, MAX_CONTEXT_TOKENS)
            existing_key, _existing_expires_at, _existing_expired, existing_expired_at = _key_state(existing or {})
            api_key = existing_key
            api_key_expired_at = existing_expired_at if not api_key else 0
            if raw_key and not _is_masked_key(raw_key):
                # 密钥是用户显式登记的本机连接凭据：保存后永久有效；
                # 编辑其它字段但密钥留空时继续复用，只有替换/显式清除才改变。
                api_key = raw_key
                api_key_expired_at = 0
            if payload.get("clearApiKey") is True:
                api_key = ""
                api_key_expired_at = 0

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
                "apiKeyExpiresAt": 0,
                "apiKeyExpiredAt": api_key_expired_at if not api_key else 0,
                "temperature": temp,
                "maxTokens": max_tokens,
                "contextTokens": context_tokens,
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


def _token_numbers(text: str) -> list[int]:
    numbers: list[int] = []
    body = re.sub(r"^HTTP\s+\d+\s*:\s*", "", str(text or ""), flags=re.IGNORECASE)
    for token in re.findall(r"\d[\d,]*(?:\.\d+)?\s*[kKmM]?\b", body):
        match = re.match(r"^([\d,]+(?:\.\d+)?)\s*([kKmM])?$", token)
        if not match:
            continue
        try:
            value = float(match.group(1).replace(",", ""))
        except ValueError:
            continue
        unit = (match.group(2) or "").lower()
        if unit == "k":
            value *= 1024
        elif unit == "m":
            value *= 1024 * 1024
        numbers.append(int(value))
    return numbers


def _estimate_messages_tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
    total = 0
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        raw_content = message.get("content")
        if isinstance(raw_content, list):
            parts_len = 0
            for blk in raw_content:
                if isinstance(blk, dict):
                    if blk.get("type") == "text":
                        parts_len += len(str(blk.get("text") or ""))
                    elif blk.get("type") == "image_url":
                        # 视觉图片按固定保守 token 估算，不按 base64 字符数暴算
                        parts_len += 1800
                    else:
                        parts_len += len(json.dumps(blk, ensure_ascii=False))
                else:
                    parts_len += len(str(blk or ""))
            total += 4 + max(1, int(round(parts_len / 3.2)))
        else:
            content = str(raw_content or "")
            total += 4 + max(1, int(round(len(content) / 3.2)))
        tc = message.get("tool_calls")
        if isinstance(tc, list) and tc:
            total += max(8, int(round(len(json.dumps(tc, ensure_ascii=False)) / 3.2)))
    if isinstance(tools, list) and tools:
        total += max(16, int(round(len(json.dumps(tools, ensure_ascii=False)) / 3.5)))
    return total


def extract_cached_tokens(usage: Any) -> int:
    """兼容提取 OpenAI / DeepSeek / Anthropic / OpenRouter 的前缀缓存命中 token 数。"""
    if not isinstance(usage, dict):
        return 0
    for key in ("cached_tokens", "prompt_cache_hit_tokens", "cache_read_input_tokens"):
        val = usage.get(key)
        if val:
            try:
                return max(0, int(val))
            except (TypeError, ValueError):
                pass
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict) and details.get("cached_tokens"):
        try:
            return max(0, int(details["cached_tokens"]))
        except (TypeError, ValueError):
            pass
    return 0


def _normalize_usage(usage: Any) -> dict[str, Any]:
    if not isinstance(usage, dict):
        return {}
    out = dict(usage)
    c_tok = extract_cached_tokens(out)
    if c_tok > 0 and not out.get("cached_tokens"):
        out["cached_tokens"] = c_tok
    return out


def _compatibility_retry_payload(payload: dict[str, Any], error_message: str) -> tuple[dict[str, Any] | None, str]:
    """Return a conservative one-step retry payload for common OpenAI-compatible 400s."""
    lower = str(error_message or "").lower()
    if (
        isinstance(payload.get("messages"), list)
        and payload["messages"]
        and isinstance(payload["messages"][0], dict)
        and isinstance(payload["messages"][0].get("content"), list)
        and ("cache_control" in lower or ("content" in lower and any(t in lower for t in ("string", "invalid_type", "unsupported"))))
    ):
        next_payload = dict(payload)
        msgs_copy = list(payload["messages"])
        m0 = dict(msgs_copy[0])
        m0["content"] = "\n".join(str(b.get("text") or "") for b in m0["content"] if isinstance(b, dict))
        msgs_copy[0] = m0
        next_payload["messages"] = msgs_copy
        return next_payload, "strip cache_control"
    current_key = "max_tokens" if "max_tokens" in payload else ("max_completion_tokens" if "max_completion_tokens" in payload else "")
    mentions_output_limit = any(term in lower for term in (
        "max_tokens", "max_completion_tokens", "maximum output", "max output", "output tokens", "output length",
    ))
    unsupported_param = any(term in lower for term in (
        "unsupported parameter", "unknown parameter", "unrecognized parameter", "unexpected field",
        "unknown field", "unsupported field",
    ))
    output_param_unsupported = unsupported_param or (
        "max_tokens" in lower and "not supported" in lower
        and not any(term in lower for term in ("value", "range", "maximum", "at most", "between"))
    )

    if current_key and mentions_output_limit:
        requested = int(payload.get(current_key) or 0)
        next_payload = dict(payload)
        if current_key == "max_tokens" and output_param_unsupported:
            next_payload.pop("max_tokens", None)
            next_payload["max_completion_tokens"] = requested
            return next_payload, "max_tokens→max_completion_tokens"
        if output_param_unsupported and current_key == "max_completion_tokens":
            next_payload.pop("max_completion_tokens", None)
            return next_payload, "omit output token parameter"
        candidates = [n for n in _token_numbers(error_message) if MIN_OUTPUT_TOKENS <= n < requested]
        negotiated = max(candidates) if candidates else int(requested // 2)
        if MIN_OUTPUT_TOKENS <= negotiated < requested:
            next_payload[current_key] = negotiated
            return next_payload, f"output tokens {requested}→{negotiated}"

    if "temperature" in payload and "temperature" in lower:
        next_payload = dict(payload)
        fixed = re.search(r"(?:fixed at|must be|only supports?)\s*(\d+(?:\.\d+)?)", lower)
        if fixed:
            next_payload["temperature"] = float(fixed.group(1))
            return next_payload, f"temperature→{fixed.group(1)}"
        next_payload.pop("temperature", None)
        return next_payload, "omit temperature"

    if "stream_options" in payload and ("stream_options" in lower or not mentions_output_limit):
        next_payload = dict(payload)
        next_payload.pop("stream_options", None)
        return next_payload, "omit stream_options"
    return None, ""


def _normalize_tool_calls(raw_calls: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw_calls, list):
        return out
    for idx, item in enumerate(raw_calls):
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else {}
        name = str(fn.get("name") or item.get("name") or "").strip()
        if not name:
            continue
        raw_args = fn.get("arguments") if "arguments" in fn else item.get("arguments", "{}")
        args_str = raw_args if isinstance(raw_args, str) else json.dumps(raw_args if raw_args is not None else {}, ensure_ascii=False)
        out.append({
            "id": str(item.get("id") or f"call_{idx + 1}"),
            "type": "function",
            "function": {"name": name, "arguments": args_str},
        })
    return out


def stream_chat_completion(
    provider: dict[str, Any],
    messages: list[dict[str, Any]],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    stream: bool | None = None,
    timeout_sec: int | None = None,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: Any = None,
    on_delta: Callable[[str], None] | None = None,
    on_thought: Callable[[str], None] | None = None,
    on_usage: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Call an OpenAI-compatible /chat/completions endpoint with streaming and tool-calling support."""
    endpoint = normalize_chat_completions_url(str(provider.get("baseUrl") or ""))
    if not endpoint:
        raise ValueError("OpenAI API 配置缺少 Base URL")
    model = str(provider.get("model") or "").strip()
    if not model:
        raise ValueError("OpenAI API 配置缺少模型名")

    use_stream = provider.get("stream", True) is not False if stream is None else bool(stream)
    raw_temp = provider.get("temperature") if temperature is None else temperature
    temp = float(0.2 if raw_temp in (None, "") else raw_temp)
    requested_max_tok = _bounded_int(
        provider.get("maxTokens") if max_tokens is None else max_tokens,
        DEFAULT_OUTPUT_TOKENS,
        MIN_OUTPUT_TOKENS,
        MAX_OUTPUT_TOKENS,
    )
    max_tok = requested_max_tok
    context_tokens = _bounded_int(provider.get("contextTokens"), DEFAULT_CONTEXT_TOKENS, MIN_CONTEXT_TOKENS, MAX_CONTEXT_TOKENS)
    estimated_input_tokens = _estimate_messages_tokens(messages, tools=tools)
    available_output = context_tokens - estimated_input_tokens - 256
    if available_output < MIN_OUTPUT_TOKENS:
        raise ValueError(
            f"输入约 {estimated_input_tokens:,} tokens，已超过 {context_tokens:,} 上下文窗口的安全预算；请先压缩或拆分上下文"
        )
    max_tok = min(max_tok, available_output)
    timeout = int(provider.get("timeoutSec") or 120) if timeout_sec is None else int(timeout_sec)

    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if use_stream else "application/json",
        "User-Agent": "AllHarness/0.2",
    }
    api_key = str(provider.get("apiKey") or "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req_messages = list(messages or [])
    if (
        provider.get("promptCaching")
        and req_messages
        and isinstance(req_messages[0], dict)
        and req_messages[0].get("role") == "system"
        and isinstance(req_messages[0].get("content"), str)
        and len(req_messages[0]["content"]) >= 512
    ):
        req_messages[0] = {
            "role": "system",
            "content": [{"type": "text", "text": req_messages[0]["content"], "cache_control": {"type": "ephemeral"}}],
        }

    body_obj: dict[str, Any] = {
        "model": model,
        "messages": req_messages,
        "temperature": temp,
        "max_tokens": max_tok,
        "stream": use_stream,
    }
    if isinstance(tools, list) and tools:
        body_obj["tools"] = tools
        if tool_choice is not None:
            body_obj["tool_choice"] = tool_choice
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

    req_started = time.perf_counter()
    first_token_ms = 0
    compatibility_retries: list[str] = []
    resp = None
    for _attempt in range(4):
        try:
            resp = _open_request(body_obj)
            break
        except urllib.error.HTTPError as exc:
            message = _extract_error_message(exc)
            if exc.code not in (400, 422):
                raise RuntimeError(message) from exc
            retry_payload, note = _compatibility_retry_payload(body_obj, message)
            if retry_payload is None or not note or note in compatibility_retries:
                raise RuntimeError(message) from exc
            compatibility_retries.append(note)
            body_obj = retry_payload
        except Exception as exc:
            raise RuntimeError(f"请求 OpenAI API 失败: {exc}") from exc
    if resp is None:
        raise RuntimeError("请求 OpenAI API 失败：兼容性重试后仍无响应")

    text_parts: list[str] = []
    thought_parts: list[str] = []
    tool_calls_list: list[dict[str, Any]] = []
    tc_id_to_slot: dict[str, int] = {}
    tc_idx_to_slot: dict[int, int] = {}
    usage_data: dict[str, Any] = {}
    stop_reason = "end_turn"
    output_key = "max_tokens" if "max_tokens" in body_obj else ("max_completion_tokens" if "max_completion_tokens" in body_obj else "")
    max_tokens_used = int(body_obj.get(output_key) or 0) if output_key else 0

    with resp:
        ctype = str(resp.headers.get("Content-Type") or "").lower()
        if not use_stream or ("text/event-stream" not in ctype and "application/json" in ctype):
            raw_json = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw_json)
            choices = parsed.get("choices") or []
            parsed_tool_calls: list[dict[str, Any]] = []
            if choices and isinstance(choices[0], dict):
                msg = choices[0].get("message") or {}
                thought = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
                content = str(msg.get("content") or "")
                parsed_tool_calls = _normalize_tool_calls(msg.get("tool_calls"))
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
                usage_data = _normalize_usage(parsed["usage"])
                if on_usage:
                    on_usage(usage_data)
            dur_ms = int(round((time.perf_counter() - req_started) * 1000))
            return {
                "text": "".join(text_parts),
                "thought": "".join(thought_parts),
                "toolCalls": parsed_tool_calls,
                "usage": usage_data,
                "stopReason": stop_reason,
                "model": str(parsed.get("model") or model),
                "maxTokensRequested": requested_max_tok,
                "maxTokensUsed": max_tokens_used,
                "estimatedInputTokens": estimated_input_tokens,
                "contextTokens": context_tokens,
                "compatibilityRetries": compatibility_retries,
                "ttftMs": dur_ms if (text_parts or thought_parts or parsed_tool_calls) else 0,
                "durationMs": dur_ms,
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
                usage_data = _normalize_usage(chunk["usage"])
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
                    if not first_token_ms:
                        first_token_ms = max(1, int(round((time.perf_counter() - req_started) * 1000)))
                    thought_parts.append(r_delta)
                    if on_thought:
                        on_thought(r_delta)
                c_delta = delta.get("content")
                if isinstance(c_delta, str) and c_delta:
                    if not first_token_ms:
                        first_token_ms = max(1, int(round((time.perf_counter() - req_started) * 1000)))
                    text_parts.append(c_delta)
                    if on_delta:
                        on_delta(c_delta)
                tc_deltas = delta.get("tool_calls")
                if isinstance(tc_deltas, list):
                    if tc_deltas and not first_token_ms:
                        first_token_ms = max(1, int(round((time.perf_counter() - req_started) * 1000)))
                    for pos, tc in enumerate(tc_deltas):
                        if not isinstance(tc, dict):
                            continue
                        t_idx = int(tc.get("index")) if tc.get("index") is not None else pos
                        tc_id = str(tc.get("id") or "").strip()
                        fn = tc.get("function")
                        fn_name = str(fn.get("name") or "") if isinstance(fn, dict) else ""

                        slot_idx: int | None = None
                        if tc_id and tc_id in tc_id_to_slot:
                            slot_idx = tc_id_to_slot[tc_id]
                        elif tc_id:
                            existing_idx = tc_idx_to_slot.get(t_idx)
                            if existing_idx is not None and not tool_calls_list[existing_idx]["id"]:
                                slot_idx = existing_idx
                            else:
                                slot_idx = len(tool_calls_list)
                                tool_calls_list.append({"id": tc_id, "type": "function", "function": {"name": "", "arguments": ""}})
                            tc_id_to_slot[tc_id] = slot_idx
                            tc_idx_to_slot[t_idx] = slot_idx
                        else:
                            existing_idx = tc_idx_to_slot.get(t_idx)
                            if existing_idx is not None:
                                ex_slot = tool_calls_list[existing_idx]
                                ex_args = ex_slot["function"]["arguments"].strip()
                                ex_complete = False
                                if ex_slot["function"]["name"] and fn_name and ex_args.startswith("{") and ex_args.endswith("}"):
                                    try:
                                        json.loads(ex_args)
                                        ex_complete = True
                                    except Exception:
                                        ex_complete = False
                                if not ex_complete:
                                    slot_idx = existing_idx
                            if slot_idx is None:
                                slot_idx = len(tool_calls_list)
                                tool_calls_list.append({"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                                tc_idx_to_slot[t_idx] = slot_idx

                        slot = tool_calls_list[slot_idx]
                        if tc_id and not slot["id"]:
                            slot["id"] = tc_id
                            tc_id_to_slot[tc_id] = slot_idx
                        if tc.get("type"):
                            slot["type"] = str(tc["type"])
                        if isinstance(fn, dict):
                            if fn_name:
                                if not slot["function"]["name"]:
                                    slot["function"]["name"] = fn_name
                                elif not (len(fn_name) >= 3 and fn_name == slot["function"]["name"]):
                                    slot["function"]["name"] += fn_name
                            if fn.get("arguments"):
                                slot["function"]["arguments"] += str(fn["arguments"])
            if choice0.get("finish_reason"):
                stop_reason = str(choice0["finish_reason"])

    streamed_tool_calls = _normalize_tool_calls(tool_calls_list)
    dur_ms = int(round((time.perf_counter() - req_started) * 1000))
    return {
        "text": "".join(text_parts),
        "thought": "".join(thought_parts),
        "toolCalls": streamed_tool_calls,
        "usage": _normalize_usage(usage_data),
        "stopReason": stop_reason,
        "model": model,
        "maxTokensRequested": requested_max_tok,
        "maxTokensUsed": max_tokens_used,
        "estimatedInputTokens": estimated_input_tokens,
        "contextTokens": context_tokens,
        "compatibilityRetries": compatibility_retries,
        "ttftMs": first_token_ms,
        "durationMs": dur_ms,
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
