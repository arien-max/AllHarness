"""Zero-dependency Circuit Breaker, Jittered Exponential Backoff & Equivalent Engine Router.

Protects multi-agent collaboration and Agent Mesh runs from cascading stalls when an upstream
API provider (429/502/503/timeout) or local CLI harness repeatedly fails, automatically routing
eligible read-only/review/consult workloads to capability-equivalent healthy engines.
"""
from __future__ import annotations

import random
import threading
import time
from typing import Any

TRANSIENT_ERROR_HINTS = (
    "429",
    "rate limit",
    "too many requests",
    "502",
    "503",
    "504",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "timed out",
    "timeout",
    "connection reset",
    "remote disconnected",
    "empty output",
    "overloaded",
    "interrupted",
    "disconnected",
    "broken pipe",
    "connection aborted",
    "session_locked",
    "session_missing",
    "进程已退出",
    "连接断开",
    "会话启动失败",
    "空闲超时",
    "无响应",
    "状态 interrupted",
)


def is_transient_failure(exc_or_msg: BaseException | str) -> bool:
    text = str(exc_or_msg or "").lower()
    return any(hint in text for hint in TRANSIENT_ERROR_HINTS)


def compute_backoff_sec(attempt: int, *, base_sec: float = 0.35, cap_sec: float = 6.0) -> float:
    """Full-jitter exponential backoff (`sleep = uniform(0, min(cap, base * 2^attempt))`)."""
    exp = min(float(cap_sec), float(base_sec) * (2.0 ** max(0, int(attempt))))
    return round(random.uniform(exp * 0.35, exp), 4)


class EngineCircuitBreaker:
    """Thread-safe 3-state (`closed` -> `open` -> `half_open`) circuit breaker per provider/harness."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        base_cooldown_sec: float = 25.0,
        max_cooldown_sec: float = 240.0,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.base_cooldown_sec = max(1.0, float(base_cooldown_sec))
        self.max_cooldown_sec = max(self.base_cooldown_sec, float(max_cooldown_sec))
        self._lock = threading.Lock()
        self._states: dict[str, dict[str, Any]] = {}

    def _entry(self, key: str) -> dict[str, Any]:
        ent = self._states.get(key)
        if ent is None:
            ent = {
                "state": "closed",
                "failures": 0,
                "trips": 0,
                "openedAt": 0.0,
                "openUntil": 0.0,
                "lastError": "",
            }
            self._states[key] = ent
        return ent

    def allow_request(self, key: str) -> tuple[bool, float]:
        """Return `(allowed, retry_after_sec)`."""
        k = str(key or "").strip().lower()
        if not k:
            return True, 0.0
        now = time.monotonic()
        with self._lock:
            ent = self._entry(k)
            if ent["state"] == "open":
                rem = float(ent["openUntil"]) - now
                if rem <= 0.0:
                    ent["state"] = "half_open"
                    return True, 0.0
                return False, round(rem, 2)
            return True, 0.0

    def record_success(self, key: str) -> None:
        k = str(key or "").strip().lower()
        if not k:
            return
        with self._lock:
            ent = self._entry(k)
            ent["state"] = "closed"
            ent["failures"] = 0
            ent["trips"] = 0
            ent["openUntil"] = 0.0
            ent["lastError"] = ""

    def record_failure(self, key: str, error: BaseException | str = "") -> dict[str, Any]:
        k = str(key or "").strip().lower()
        now = time.monotonic()
        with self._lock:
            ent = self._entry(k)
            ent["failures"] = int(ent["failures"]) + 1
            ent["lastError"] = str(error or "")[:240]
            if ent["state"] == "half_open" or ent["failures"] >= self.failure_threshold:
                ent["trips"] = int(ent["trips"]) + 1
                cooldown = min(
                    self.max_cooldown_sec,
                    self.base_cooldown_sec * (2.0 ** max(0, int(ent["trips"]) - 1)),
                )
                ent["state"] = "open"
                ent["openedAt"] = now
                ent["openUntil"] = now + cooldown
            return dict(ent)

    def snapshot(self) -> dict[str, dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            out: dict[str, dict[str, Any]] = {}
            for k, ent in self._states.items():
                rem = max(0.0, float(ent["openUntil"]) - now) if ent["state"] == "open" else 0.0
                out[k] = {
                    "state": "half_open" if (ent["state"] == "open" and rem <= 0.0) else ent["state"],
                    "failures": ent["failures"],
                    "trips": ent["trips"],
                    "retryAfterSec": round(rem, 2),
                    "lastError": ent["lastError"],
                }
            return out

    def reset(self, key: str = "") -> None:
        with self._lock:
            if key:
                self._states.pop(str(key).strip().lower(), None)
            else:
                self._states.clear()


GLOBAL_BREAKER = EngineCircuitBreaker()

# Capability-equivalent fallback rings ordered by verification fidelity.
_EQUIVALENT_HARNESS_RINGS: tuple[tuple[str, ...], ...] = (
    ("devin", "codex", "claude-code", "opencode"),
    ("gemini-cli", "codebuddy", "deepseek-harness", "minimax-code", "grok", "agy", "zcode"),
)


def select_fallback_harnesses(
    failed_harness: str,
    available_ids: list[str] | set[str],
    *,
    breaker: EngineCircuitBreaker | None = None,
    limit: int = 3,
) -> list[str]:
    """Pick up to `limit` highest-tier healthy available harnesses equivalent to `failed_harness`."""
    brk = breaker or GLOBAL_BREAKER
    cur = str(failed_harness or "").strip().lower()
    avail = {str(x).strip().lower() for x in (available_ids or ()) if str(x).strip()}
    avail.discard(cur)
    if not avail or limit <= 0:
        return []

    ordered_candidates: list[str] = []
    for ring in _EQUIVALENT_HARNESS_RINGS:
        if cur in ring:
            ordered_candidates.extend(x for x in ring if x != cur)
    for ring in _EQUIVALENT_HARNESS_RINGS:
        for x in ring:
            if x != cur and x not in ordered_candidates:
                ordered_candidates.append(x)

    picked: list[str] = []
    for cand in ordered_candidates:
        if cand in avail:
            allowed, _ = brk.allow_request(f"harness:{cand}")
            if allowed:
                picked.append(cand)
                if len(picked) >= int(limit):
                    break
    return picked


def select_fallback_harness(
    failed_harness: str,
    available_ids: list[str] | set[str],
    *,
    breaker: EngineCircuitBreaker | None = None,
) -> str:
    """Pick the highest-tier healthy available harness equivalent to `failed_harness`."""
    cands = select_fallback_harnesses(failed_harness, available_ids, breaker=breaker, limit=1)
    return cands[0] if cands else ""


def select_fallback_provider(
    failed_provider_id: str,
    providers: list[dict[str, Any]],
    *,
    purpose: str = "chat",
    breaker: EngineCircuitBreaker | None = None,
) -> dict[str, Any] | None:
    """Pick a healthy enabled backup OpenAI-compatible provider for `purpose`."""
    brk = breaker or GLOBAL_BREAKER
    cur = str(failed_provider_id or "").strip()
    flag = "useForCompression" if purpose == "compress" else "useForChat"
    for p in providers or ():
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "").strip()
        if not pid or pid == cur:
            continue
        if p.get("enabled", True) is False or p.get(flag, True) is False:
            continue
        allowed, _ = brk.allow_request(f"provider:{pid}")
        if allowed:
            return dict(p)
    return None
