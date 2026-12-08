"""Async Self-Evolution Usage Telemetry & Curation Store for AllHarness Gateway (stdlib only).

Open-source design lineage (per DEVELOPMENT-SPEC.md §2 & §4.3):
- OpenTelemetry BatchSpanProcessor (Apache-2.0): bounded non-blocking queue (put_nowait),
  background batch flush, and drop/error counters so telemetry never blocks caller latency.
- Langfuse / Arize Phoenix (MIT): automatic quality scoring, signal tagging, human curation
  (manual tags, feedback, pinning, curator notes), evolution funnel, and eval dataset exports.
- Grafana Loki (Apache-2.0): bounded indexed facets + lightweight summary rows + lazy detail.
"""
from __future__ import annotations

import atexit
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import queue
import re
import sqlite3
import threading
import time
from typing import Any, Iterator
from urllib.parse import urlsplit
import uuid

from . import env_compat

MAX_QUEUE_SIZE = 2048
BATCH_SIZE = 64
FLUSH_INTERVAL_SEC = 0.35
AUTO_PRUNE_EVERY = 500
DEFAULT_RETENTION_DAYS = 30
DEFAULT_MAX_ROWS = 100_000
MAX_DETAIL_CHARS = 8192

_EVOLUTION_STATUSES = frozenset({"new", "triaged", "queued", "applied", "archived"})
_SIGNAL_KINDS = frozenset({"normal", "friction", "failure", "golden", "feedback"})
_PIN_TRIGGER_TAGS = frozenset({"golden", "eval_benchmark", "sft_candidate", "dpo_negative"})

_NOISY_GET_PREFIXES = (
    "/_board/api/brief",
    "/_board/api/events",
    "/_board/api/stream",
    "/_board/api/liveness",
    "/_board/api/session",
    "/_board/api/bootstrap",
    "/_board/api/board",
    "/_board/api/summary",
    "/_board/api/usage",
    "/_board/api/ops-logs",
    "/_board/api/notices",
)

_SECRET_PATTERNS = (
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.I), r"\1[REDACTED]"),
    (re.compile(r"\b(sk-[A-Za-z0-9_\-]{6})[A-Za-z0-9_\-]{6,}"), r"\1****"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9_]{6})[A-Za-z0-9_]{6,}"), r"\1****"),
    (
        re.compile(
            rf"([\"']?(?:password|passwd|secret|apiKey|api_key|token|access_token|refresh_token|x-maintenance-key|x-allharness-project-token|{re.escape(env_compat.LEGACY_PROJECT_TOKEN_HEADER.lower())})[\"']?\s*[:=]\s*[\"']?)([^\"'\s,}}]{{4,}})",
            re.I,
        ),
        r"\1[REDACTED]",
    ),
)

_SENSITIVE_KEYS = frozenset({
    "password", "passwd", "secret", "apikey", "api_key", "token",
    "access_token", "refresh_token", "authorization", "cookie",
    "x-maintenance-key", "x-allharness-project-token", env_compat.LEGACY_PROJECT_TOKEN_HEADER.lower(), "privatekey",
})

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS usage_telemetry_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_telemetry_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE,
    ts_epoch REAL NOT NULL,
    ts TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'gateway_api',
    category TEXT NOT NULL DEFAULT 'api',
    action TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    actor TEXT NOT NULL DEFAULT '',
    harness TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    trace_id TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL DEFAULT 'ok',
    http_status INTEGER NOT NULL DEFAULT 0,
    error_code TEXT NOT NULL DEFAULT '',
    duration_ms REAL NOT NULL DEFAULT 0,
    rounds INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    tool_failures INTEGER NOT NULL DEFAULT 0,
    repairs_count INTEGER NOT NULL DEFAULT 0,
    input_chars INTEGER NOT NULL DEFAULT 0,
    output_chars INTEGER NOT NULL DEFAULT 0,
    tokens_est INTEGER NOT NULL DEFAULT 0,
    quality_score INTEGER NOT NULL DEFAULT 100,
    signal_kind TEXT NOT NULL DEFAULT 'normal',
    auto_tags TEXT NOT NULL DEFAULT '[]',
    manual_tags TEXT NOT NULL DEFAULT '[]',
    evolution_status TEXT NOT NULL DEFAULT 'new',
    feedback INTEGER NOT NULL DEFAULT 0,
    pinned INTEGER NOT NULL DEFAULT 0,
    curator_note TEXT NOT NULL DEFAULT '',
    curated_by TEXT NOT NULL DEFAULT '',
    curated_at TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS usage_tag_index (
    log_id INTEGER NOT NULL,
    tag TEXT NOT NULL,
    origin TEXT NOT NULL DEFAULT 'auto',
    PRIMARY KEY(log_id, tag)
);

CREATE INDEX IF NOT EXISTS idx_utl_ts_id ON usage_telemetry_logs(ts_epoch DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_utl_ts_proj ON usage_telemetry_logs(ts_epoch DESC, project);
CREATE INDEX IF NOT EXISTS idx_utl_ts_out_q ON usage_telemetry_logs(ts_epoch DESC, outcome, quality_score);
CREATE INDEX IF NOT EXISTS idx_utl_proj_id ON usage_telemetry_logs(project, id DESC);
CREATE INDEX IF NOT EXISTS idx_utl_src_out_id ON usage_telemetry_logs(source, outcome, id DESC);
CREATE INDEX IF NOT EXISTS idx_utl_evo_id ON usage_telemetry_logs(evolution_status, id DESC);
CREATE INDEX IF NOT EXISTS idx_utl_sig_id ON usage_telemetry_logs(signal_kind, id DESC);
CREATE INDEX IF NOT EXISTS idx_utl_fp_ts ON usage_telemetry_logs(fingerprint, ts_epoch DESC);
CREATE INDEX IF NOT EXISTS idx_utl_pin_id ON usage_telemetry_logs(pinned, id DESC);
CREATE INDEX IF NOT EXISTS idx_utl_trace ON usage_telemetry_logs(trace_id);
CREATE INDEX IF NOT EXISTS idx_uti_tag_log ON usage_tag_index(tag, log_id DESC);
"""

_LIST_COLS = (
    "id, event_id, ts_epoch, ts, source, category, action, project, actor, harness, "
    "model, scope, session_id, trace_id, outcome, http_status, error_code, duration_ms, "
    "rounds, tool_calls, tool_failures, repairs_count, input_chars, output_chars, "
    "tokens_est, quality_score, signal_kind, auto_tags, manual_tags, evolution_status, "
    "feedback, pinned, curator_note, curated_by, curated_at, fingerprint, summary"
)


def _fmt_ts(epoch: float | None = None) -> str:
    t = float(epoch) if epoch else time.time()
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def _norm_project(raw: Any) -> str:
    s = str(raw or "").strip()
    return s[:64] if s else ""


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def redact_text(raw: Any, max_len: int = 512) -> str:
    s = str(raw or "")
    for pat, repl in _SECRET_PATTERNS:
        s = pat.sub(repl, s)
    if max_len > 0 and len(s) > max_len:
        return s[:max_len] + f"...<truncated:{len(s)}>"
    return s


def redact_obj(obj: Any, *, depth: int = 0) -> Any:
    if depth > 4:
        return redact_text(obj, 240)
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in list(obj.items())[:40]:
            ks = str(k)
            if ks.lower() in _SENSITIVE_KEYS:
                out[ks] = "[REDACTED]"
            else:
                out[ks] = redact_obj(v, depth=depth + 1)
        return out
    if isinstance(obj, list):
        return [redact_obj(v, depth=depth + 1) for v in obj[:30]]
    if isinstance(obj, str):
        return redact_text(obj, 1200)
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return redact_text(obj, 400)


def _parse_tags(raw: Any) -> list[str]:
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("["):
            try:
                raw = json.loads(s)
            except Exception:
                raw = [x.strip() for x in s.split(",") if x.strip()]
        else:
            raw = [x.strip() for x in s.split(",") if x.strip()]
    if not isinstance(raw, (list, tuple, set)):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        tag = re.sub(r"[^a-zA-Z0-9:_\-./\u4e00-\u9fff]", "", str(item or "").strip())[:48]
        if tag and tag not in seen:
            seen.add(tag)
            out.append(tag)
    return out[:24]


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 1)
    idx = (len(sorted_vals) - 1) * pct
    lo = int(idx)
    hi = min(len(sorted_vals) - 1, lo + 1)
    frac = idx - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 1)


def suggested_upgrade(action: str, error_code: str, auto_tags: list[str], avg_ms: float) -> str:
    tags = set(auto_tags)
    if "auto:retry_loop" in tags:
        return "Add circuit breaker or stricter schema hint to stop retry loops"
    if "auto:tool_failure" in tags:
        return "Harden tool argument validation, fallback path, or error hint"
    if "auto:error" in tags or error_code:
        return f"Investigate recurring failure ({error_code or action or 'error'}) and add guard"
    if "auto:very_slow" in tags or avg_ms >= 5000:
        return "Optimize slow path with async offload, cache, or bounded query"
    if "auto:user_regenerate" in tags or "auto:negative_feedback" in tags:
        return "Review prompt/tool context for low user satisfaction"
    if "auto:budget_cutoff" in tags:
        return "Tune round/token budget or condense system prompt segments"
    if "auto:self_repaired" in tags:
        return "Promote auto-repair pattern into primary schema/alias rule"
    return "Inspect clustered samples and queue targeted improvement"


def classify_and_score(raw: dict[str, Any]) -> dict[str, Any]:
    """Compute quality_score (0..100), signal_kind, auto_tags, and stable fingerprint."""
    source = str(raw.get("source") or "gateway_api").strip()[:48] or "gateway_api"
    category = str(raw.get("category") or "api").strip()[:48] or "api"
    action = str(raw.get("action") or "").strip()[:128]
    outcome = str(raw.get("outcome") or "ok").strip().lower()
    http_status = _safe_int(raw.get("httpStatus", raw.get("http_status", 0)), 0)
    error_code = str(raw.get("errorCode") or raw.get("error_code") or "").strip()[:64]
    duration_ms = max(0.0, _safe_float(raw.get("durationMs", raw.get("duration_ms", 0.0)), 0.0))
    rounds = max(0, _safe_int(raw.get("rounds", 0), 0))
    tool_calls = max(0, _safe_int(raw.get("toolCalls", raw.get("tool_calls", 0)), 0))
    tool_failures = max(0, _safe_int(raw.get("toolFailures", raw.get("tool_failures", 0)), 0))
    repairs = max(0, _safe_int(raw.get("repairsCount", raw.get("repairs_count", 0)), 0))
    input_chars = max(0, _safe_int(raw.get("inputChars", raw.get("input_chars", 0)), 0))
    output_chars = max(0, _safe_int(raw.get("outputChars", raw.get("output_chars", 0)), 0))
    tokens_est = max(0, _safe_int(raw.get("tokensEst", raw.get("tokens_est", 0)), 0))
    if tokens_est <= 0 and (input_chars > 0 or output_chars > 0):
        tokens_est = max(1, (input_chars + output_chars) // 4)
    feedback = max(-1, min(1, _safe_int(raw.get("feedback", 0), 0)))

    if outcome not in ("ok", "warn", "err", "aborted"):
        if http_status >= 500 or error_code:
            outcome = "err"
        elif http_status >= 400:
            outcome = "warn"
        else:
            outcome = "ok"

    score = 100
    auto_tags: list[str] = []

    if outcome == "err" or http_status >= 500:
        score -= 42
        auto_tags.append("auto:error")
    elif http_status >= 400 or outcome == "warn":
        score -= 18
        auto_tags.append("auto:client_error")

    if outcome == "aborted" or "abort" in action.lower():
        score -= 22
        auto_tags.append("auto:user_abort")

    if "regenerate" in action.lower():
        score -= 20
        auto_tags.append("auto:user_regenerate")

    if duration_ms >= 5000:
        score -= 20
        auto_tags.append("auto:very_slow")
    elif duration_ms >= 1500:
        score -= 10
        auto_tags.append("auto:slow")

    if tool_failures > 0:
        score -= min(30, tool_failures * 12)
        auto_tags.append("auto:tool_failure")
        if tool_failures >= 3:
            score -= 10
            auto_tags.append("auto:retry_loop")

    if repairs > 0:
        score -= min(12, repairs * 4)
        auto_tags.append("auto:self_repaired")

    if rounds >= 8:
        score -= 8
        auto_tags.append("auto:retry_loop")

    if str(raw.get("status") or "").lower() == "partial":
        score -= 15
        auto_tags.append("auto:budget_cutoff")

    if source in ("flow_agent", "agent_run") and output_chars == 0 and outcome == "ok":
        score -= 15
        auto_tags.append("auto:empty_output")

    if feedback > 0:
        score = min(100, score + 10)
        auto_tags.append("auto:positive_feedback")
    elif feedback < 0:
        score -= 25
        auto_tags.append("auto:negative_feedback")

    score = max(0, min(100, int(score)))

    if outcome == "err" or score < 55:
        signal_kind = "failure"
    elif feedback != 0:
        signal_kind = "feedback"
    elif score >= 95 and outcome == "ok" and (feedback > 0 or (tool_calls >= 1 and tool_failures == 0 and duration_ms < 3000)):
        signal_kind = "golden"
        auto_tags.append("auto:golden")
    elif score < 85 or auto_tags:
        signal_kind = "friction"
    else:
        signal_kind = "normal"

    # Deduplicate auto_tags preserving order
    dedup_tags = list(dict.fromkeys(auto_tags))
    fp_src = f"{source}|{category}|{action}|{error_code}"
    fingerprint = hashlib.sha1(fp_src.encode("utf-8", errors="ignore")).hexdigest()[:16]

    return {
        "source": source,
        "category": category,
        "action": action,
        "outcome": outcome,
        "http_status": http_status,
        "error_code": error_code,
        "duration_ms": round(duration_ms, 2),
        "rounds": rounds,
        "tool_calls": tool_calls,
        "tool_failures": tool_failures,
        "repairs_count": repairs,
        "input_chars": input_chars,
        "output_chars": output_chars,
        "tokens_est": tokens_est,
        "quality_score": score,
        "signal_kind": signal_kind,
        "auto_tags": dedup_tags,
        "feedback": feedback,
        "fingerprint": fingerprint,
    }


def _infer_category(route: str) -> str:
    r = route.lower()
    if r.startswith("/_board/api/tasks"):
        return "tasks"
    if r.startswith("/_board/api/chat"):
        return "chat"
    if r.startswith("/_board/api/collaboration"):
        return "collaboration"
    if r.startswith("/_board/api/kb"):
        return "kb"
    if r.startswith("/_board/api/traces"):
        return "traces"
    if r.startswith("/_board/api/skills"):
        return "skills"
    if r.startswith("/_board/api/projects"):
        return "projects"
    if r.startswith("/_board/api/worktrees"):
        return "worktree"
    if r.startswith("/_board/api/unlock") or r.startswith("/_board/api/auth") or r.startswith("/_board/api/logout"):
        return "auth"
    if r.startswith("/_board/api/settings") or r.startswith("/_board/api/openai"):
        return "settings"
    if r.startswith("/_board/api/release-intel") or r.startswith("/_board/api/deploy"):
        return "deploy"
    if r.startswith("/_board/mcp"):
        return "mcp"
    return "api"


def capture_http_dispatch(
    board: Any,
    method: str,
    path: str,
    headers: Any,
    status: int,
    duration_ms: float,
    is_local: bool,
) -> None:
    """Zero-overhead, non-blocking HTTP dispatch observer for Gateway APIs."""
    if board is None:
        return
    try:
        route = urlsplit(str(path or "")).path.rstrip("/") or "/"
        m = str(method or "GET").upper()
        st = int(status or 0)
        dur = float(duration_ms or 0.0)
        if m in ("GET", "HEAD") and st < 400 and dur < 1500.0:
            for prefix in _NOISY_GET_PREFIXES:
                if route == prefix or route.startswith(prefix + "/"):
                    return
        proj = ""
        actor = "local" if is_local else "remote"
        if hasattr(headers, "get"):
            proj = str(headers.get(env_compat.PROJECT_HEADER) or headers.get(env_compat.LEGACY_PROJECT_HEADER) or headers.get("X-Project") or "").strip()
            h_actor = str(headers.get("X-Agent-Name") or headers.get("X-Actor") or "").strip()
            if h_actor:
                actor = h_actor[:64]
        if not proj:
            proj = str(getattr(board, "default_project", "") or "")
        outcome = "err" if st >= 500 else ("warn" if st >= 400 else "ok")
        cat = _infer_category(route)
        store = get_store(board)
        store.enqueue({
            "source": "gateway_api",
            "category": cat,
            "action": f"{m} {route}",
            "project": proj,
            "actor": actor,
            "harness": "gateway",
            "outcome": outcome,
            "httpStatus": st,
            "errorCode": f"HTTP_{st}" if st >= 400 else "",
            "durationMs": round(dur, 2),
            "summary": f"{m} {route} -> {st} ({round(dur, 1)}ms)",
            "detail": {"method": m, "route": route, "status": st, "isLocal": bool(is_local)},
        })
    except Exception:
        pass


class UsageTelemetryStore:
    """Thread-safe, non-blocking async batch SQLite WAL store for usage telemetry."""

    def __init__(self, state_dir: Path | str) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "usage-telemetry.db"
        self._db_lock = threading.RLock()
        self._initialized = False
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=MAX_QUEUE_SIZE)
        self._stop_event = threading.Event()
        self._flush_event = threading.Event()
        self._flushed_cond = threading.Condition()
        self._enqueued = 0
        self._flushed = 0
        self._dropped = 0
        self._errors = 0
        self._last_flush_ms = 0.0
        self._since_prune = 0
        self._write_seq = 0
        self._ensure_schema()
        self._worker = threading.Thread(
            target=self._worker_loop,
            name="allharness-usage-writer",
            daemon=True,
        )
        self._worker.start()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=8.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            conn.execute("PRAGMA mmap_size=67108864;")
            conn.execute("PRAGMA cache_size=-16384;")
            conn.execute("PRAGMA busy_timeout=5000;")
            if not self._initialized:
                conn.executescript(_SCHEMA_SQL)
                conn.commit()
                self._initialized = True
            yield conn
        finally:
            conn.close()

    def _ensure_schema(self) -> None:
        with self._db_lock, self._conn():
            pass

    def enqueue(self, event: dict[str, Any]) -> bool:
        """Strictly non-blocking O(1) enqueue. Never blocks or raises."""
        if not isinstance(event, dict) or self._stop_event.is_set():
            return False
        try:
            self._queue.put_nowait(dict(event))
            self._enqueued += 1
            return True
        except queue.Full:
            self._dropped += 1
            return False
        except Exception:
            self._errors += 1
            return False

    def flush(self, timeout: float = 2.0) -> bool:
        """Wait for currently queued events to flush (used in tests & shutdown)."""
        target = self._enqueued - self._dropped
        deadline = time.monotonic() + max(0.05, float(timeout))
        self._flush_event.set()
        with self._flushed_cond:
            while (self._flushed + self._errors) < target and not self._queue.empty():
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._flushed_cond.wait(timeout=min(0.05, rem))
        # Drain check if queue emptied right after check
        return self._queue.empty()

    def close(self) -> None:
        if self._stop_event.is_set():
            return
        self._stop_event.set()
        self._flush_event.set()
        if self._worker.is_alive():
            self._worker.join(timeout=1.5)

    def health(self) -> dict[str, Any]:
        return {
            "enqueued": self._enqueued,
            "flushed": self._flushed,
            "dropped": self._dropped,
            "errors": self._errors,
            "queueDepth": self._queue.qsize(),
            "queueCapacity": MAX_QUEUE_SIZE,
            "lastFlushMs": round(self._last_flush_ms, 2),
        }

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set() or not self._queue.empty():
            batch: list[dict[str, Any]] = []
            try:
                first = self._queue.get(timeout=FLUSH_INTERVAL_SEC)
                batch.append(first)
            except queue.Empty:
                self._flush_event.clear()
                with self._flushed_cond:
                    self._flushed_cond.notify_all()
                continue

            while len(batch) < BATCH_SIZE:
                try:
                    batch.append(self._queue.get_nowait())
                except queue.Empty:
                    break

            t0 = time.perf_counter()
            try:
                self._write_batch(batch)
                self._flushed += len(batch)
                self._since_prune += len(batch)
            except Exception:
                self._errors += len(batch)
            finally:
                self._last_flush_ms = (time.perf_counter() - t0) * 1000.0
                self._flush_event.clear()
                with self._flushed_cond:
                    self._flushed_cond.notify_all()

            if self._since_prune >= AUTO_PRUNE_EVERY:
                self._since_prune = 0
                try:
                    self.prune(retention_days=DEFAULT_RETENTION_DAYS, max_rows=DEFAULT_MAX_ROWS, dry_run=False)
                except Exception:
                    pass

    def _write_batch(self, batch: list[dict[str, Any]]) -> None:
        rows: list[tuple[Any, ...]] = []
        tag_pairs: list[tuple[str, list[str], list[str]]] = []
        for raw in batch:
            ts_epoch = _safe_float(raw.get("tsEpoch", raw.get("ts_epoch", 0)), 0.0)
            if ts_epoch <= 0:
                ts_epoch = time.time()
            elif ts_epoch > 1e12:
                ts_epoch = ts_epoch / 1000.0
            ts_str = str(raw.get("ts") or _fmt_ts(ts_epoch))[:32]
            event_id = str(raw.get("eventId") or raw.get("event_id") or "").strip()[:80]
            if not event_id:
                event_id = f"ut_{uuid.uuid4().hex[:20]}"

            meta = classify_and_score(raw)
            manual_tags = _parse_tags(raw.get("manualTags", raw.get("manual_tags", [])))
            evo_status = str(raw.get("evolutionStatus") or raw.get("evolution_status") or "new").strip().lower()
            if evo_status not in _EVOLUTION_STATUSES:
                evo_status = "new"
            pinned = 1 if (bool(raw.get("pinned")) or evo_status in ("queued", "applied") or bool(set(manual_tags) & _PIN_TRIGGER_TAGS)) else 0

            detail_obj = redact_obj(raw.get("detail") if isinstance(raw.get("detail"), dict) else {})
            detail_json = json.dumps(detail_obj, ensure_ascii=False)
            if len(detail_json) > MAX_DETAIL_CHARS:
                detail_json = json.dumps({"truncated": True, "preview": detail_json[:MAX_DETAIL_CHARS - 64]}, ensure_ascii=False)

            summary = redact_text(raw.get("summary") or raw.get("message") or meta["action"] or meta["source"], 300)

            rows.append((
                event_id,
                ts_epoch,
                ts_str,
                meta["source"],
                meta["category"],
                meta["action"],
                _norm_project(raw.get("project")),
                redact_text(raw.get("actor") or "", 64),
                str(raw.get("harness") or "").strip()[:48],
                str(raw.get("model") or "").strip()[:96],
                str(raw.get("scope") or "").strip()[:48],
                str(raw.get("sessionId") or raw.get("session_id") or "").strip()[:80],
                str(raw.get("traceId") or raw.get("trace_id") or "").strip()[:80],
                meta["outcome"],
                meta["http_status"],
                meta["error_code"],
                meta["duration_ms"],
                meta["rounds"],
                meta["tool_calls"],
                meta["tool_failures"],
                meta["repairs_count"],
                meta["input_chars"],
                meta["output_chars"],
                meta["tokens_est"],
                meta["quality_score"],
                meta["signal_kind"],
                json.dumps(meta["auto_tags"], ensure_ascii=False),
                json.dumps(manual_tags, ensure_ascii=False),
                evo_status,
                meta["feedback"],
                pinned,
                redact_text(raw.get("curatorNote") or raw.get("curator_note") or "", 400),
                str(raw.get("curatedBy") or raw.get("curated_by") or "").strip()[:64],
                str(raw.get("curatedAt") or raw.get("curated_at") or "").strip()[:32],
                meta["fingerprint"],
                summary,
                detail_json,
            ))
            tag_pairs.append((event_id, meta["auto_tags"], manual_tags))

        with self._db_lock, self._conn() as conn:
            for idx, r in enumerate(rows):
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO usage_telemetry_logs (
                        event_id, ts_epoch, ts, source, category, action, project, actor,
                        harness, model, scope, session_id, trace_id, outcome, http_status,
                        error_code, duration_ms, rounds, tool_calls, tool_failures,
                        repairs_count, input_chars, output_chars, tokens_est, quality_score,
                        signal_kind, auto_tags, manual_tags, evolution_status, feedback,
                        pinned, curator_note, curated_by, curated_at, fingerprint, summary,
                        detail_json
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
                    )
                    """,
                    r,
                )
                if cur.rowcount and cur.lastrowid:
                    lid = int(cur.lastrowid)
                    _, a_tags, m_tags = tag_pairs[idx]
                    for t in a_tags:
                        conn.execute(
                            "INSERT OR IGNORE INTO usage_tag_index(log_id, tag, origin) VALUES (?, ?, 'auto')",
                            (lid, t),
                        )
                    for t in m_tags:
                        conn.execute(
                            "INSERT OR REPLACE INTO usage_tag_index(log_id, tag, origin) VALUES (?, ?, 'manual')",
                            (lid, t),
                        )
            conn.commit()
            self._write_seq += 1

    def _row_to_dict(self, row: sqlite3.Row, include_detail: bool = False) -> dict[str, Any]:
        def _load_list(val: Any) -> list[str]:
            if not val:
                return []
            try:
                parsed = json.loads(val)
                return [str(x) for x in parsed] if isinstance(parsed, list) else []
            except Exception:
                return []

        item: dict[str, Any] = {
            "id": int(row["id"]),
            "eventId": row["event_id"],
            "tsEpoch": float(row["ts_epoch"]),
            "ts": row["ts"],
            "source": row["source"],
            "category": row["category"],
            "action": row["action"],
            "project": row["project"],
            "actor": row["actor"],
            "harness": row["harness"],
            "model": row["model"],
            "scope": row["scope"],
            "sessionId": row["session_id"],
            "traceId": row["trace_id"],
            "outcome": row["outcome"],
            "httpStatus": int(row["http_status"]),
            "errorCode": row["error_code"],
            "durationMs": float(row["duration_ms"]),
            "rounds": int(row["rounds"]),
            "toolCalls": int(row["tool_calls"]),
            "toolFailures": int(row["tool_failures"]),
            "repairsCount": int(row["repairs_count"]),
            "inputChars": int(row["input_chars"]),
            "outputChars": int(row["output_chars"]),
            "tokensEst": int(row["tokens_est"]),
            "qualityScore": int(row["quality_score"]),
            "signalKind": row["signal_kind"],
            "autoTags": _load_list(row["auto_tags"]),
            "manualTags": _load_list(row["manual_tags"]),
            "evolutionStatus": row["evolution_status"],
            "feedback": int(row["feedback"]),
            "pinned": bool(row["pinned"]),
            "curatorNote": row["curator_note"],
            "curatedBy": row["curated_by"],
            "curatedAt": row["curated_at"],
            "fingerprint": row["fingerprint"],
            "summary": row["summary"],
        }
        if include_detail:
            try:
                item["detail"] = json.loads(row["detail_json"] or "{}")
            except Exception:
                item["detail"] = {}
        return item

    def _build_where(
        self,
        *,
        project: str = "",
        source: str = "",
        category: str = "",
        outcome: str = "",
        signal: str = "",
        evolution_status: str = "",
        tag: str = "",
        pinned_only: bool = False,
        actor: str = "",
        model: str = "",
        q: str = "",
        days: int = 0,
        before_id: int = 0,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if project and project.lower() != "all":
            clauses.append("project = ?")
            params.append(project)
        if source and source.lower() != "all":
            clauses.append("source = ?")
            params.append(source)
        if category and category.lower() != "all":
            clauses.append("category = ?")
            params.append(category)
        if outcome and outcome.lower() != "all":
            clauses.append("outcome = ?")
            params.append(outcome)
        if signal and signal.lower() != "all":
            clauses.append("signal_kind = ?")
            params.append(signal)
        if evolution_status and evolution_status.lower() != "all":
            clauses.append("evolution_status = ?")
            params.append(evolution_status)
        if pinned_only:
            clauses.append("pinned = 1")
        if actor and actor.lower() != "all":
            clauses.append("actor = ?")
            params.append(actor)
        if model and model.lower() != "all":
            clauses.append("model = ?")
            params.append(model)
        if days > 0:
            cutoff = time.time() - days * 86400
            clauses.append("ts_epoch >= ?")
            params.append(cutoff)
        if before_id > 0:
            clauses.append("id < ?")
            params.append(before_id)
        if tag and tag.lower() != "all":
            clauses.append("EXISTS (SELECT 1 FROM usage_tag_index uti WHERE uti.log_id = usage_telemetry_logs.id AND uti.tag = ?)")
            params.append(tag)
        if q:
            like = f"%{q.strip()}%"
            clauses.append("(summary LIKE ? OR action LIKE ? OR actor LIKE ? OR error_code LIKE ? OR curator_note LIKE ? OR model LIKE ?)")
            params.extend([like, like, like, like, like, like])
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return where_sql, params

    def query(
        self,
        *,
        project: str = "",
        source: str = "",
        category: str = "",
        outcome: str = "",
        signal: str = "",
        evolution_status: str = "",
        tag: str = "",
        pinned_only: bool = False,
        actor: str = "",
        model: str = "",
        q: str = "",
        days: int = 0,
        page: int = 1,
        page_size: int = 20,
        before_id: int = 0,
    ) -> dict[str, Any]:
        from . import gateway_turbo
        ckey = (
            "query", id(self), self._write_seq,
            project, source, category, outcome, signal, evolution_status,
            tag, bool(pinned_only), actor, model, q, int(days), int(page), int(page_size), int(before_id),
        )
        return gateway_turbo.GLOBAL_CACHE.get_or_compute(
            "usage",
            ckey,
            lambda: self._query_uncached(
                project=project, source=source, category=category, outcome=outcome,
                signal=signal, evolution_status=evolution_status, tag=tag,
                pinned_only=pinned_only, actor=actor, model=model, q=q,
                days=days, page=page, page_size=page_size, before_id=before_id,
            ),
            ttl=15.0,
            swr=20.0,
        )

    def _query_uncached(
        self,
        *,
        project: str = "",
        source: str = "",
        category: str = "",
        outcome: str = "",
        signal: str = "",
        evolution_status: str = "",
        tag: str = "",
        pinned_only: bool = False,
        actor: str = "",
        model: str = "",
        q: str = "",
        days: int = 0,
        page: int = 1,
        page_size: int = 20,
        before_id: int = 0,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        safe_page = max(1, int(page))
        safe_size = max(1, min(100, int(page_size)))
        where_sql, params = self._build_where(
            project=project, source=source, category=category, outcome=outcome,
            signal=signal, evolution_status=evolution_status, tag=tag,
            pinned_only=pinned_only, actor=actor, model=model, q=q,
            days=days, before_id=before_id,
        )
        offset = 0 if before_id > 0 else (safe_page - 1) * safe_size

        with self._db_lock, self._conn() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM usage_telemetry_logs{where_sql}",
                params,
            ).fetchone()
            total = int(total_row["cnt"]) if total_row else 0
            rows = conn.execute(
                f"SELECT {_LIST_COLS} FROM usage_telemetry_logs{where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
                [*params, safe_size, offset],
            ).fetchall()

            proj_rows = conn.execute(
                "SELECT DISTINCT project FROM usage_telemetry_logs WHERE project != '' ORDER BY project LIMIT 40"
            ).fetchall()
            src_rows = conn.execute(
                "SELECT DISTINCT source FROM usage_telemetry_logs WHERE source != '' ORDER BY source LIMIT 20"
            ).fetchall()
            act_rows = conn.execute(
                "SELECT DISTINCT actor FROM usage_telemetry_logs WHERE actor != '' ORDER BY actor LIMIT 40"
            ).fetchall()
            tag_rows = conn.execute(
                "SELECT tag, COUNT(*) AS cnt FROM usage_tag_index GROUP BY tag ORDER BY cnt DESC LIMIT 30"
            ).fetchall()

        pages = max(1, (total + safe_size - 1) // safe_size)
        items = [self._row_to_dict(r, include_detail=False) for r in rows]
        return {
            "ok": True,
            "items": items,
            "total": total,
            "page": safe_page,
            "pageSize": safe_size,
            "pages": pages,
            "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
            "facets": {
                "projects": [str(r["project"]) for r in proj_rows],
                "sources": [str(r["source"]) for r in src_rows],
                "actors": [str(r["actor"]) for r in act_rows],
                "tags": [{"tag": str(r["tag"]), "count": int(r["cnt"])} for r in tag_rows],
            },
            "health": self.health(),
        }

    def get_detail(self, log_id: int) -> dict[str, Any] | None:
        if log_id <= 0:
            return None
        with self._db_lock, self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM usage_telemetry_logs WHERE id = ?",
                (int(log_id),),
            ).fetchone()
        return self._row_to_dict(row, include_detail=True) if row else None

    def curate(
        self,
        log_id: int,
        *,
        manual_tags: Any = None,
        add_tags: Any = None,
        remove_tags: Any = None,
        evolution_status: str | None = None,
        feedback: int | None = None,
        pinned: bool | None = None,
        curator_note: str | None = None,
        curated_by: str = "operator",
    ) -> dict[str, Any]:
        if log_id <= 0:
            return {"ok": False, "error": "invalid log id"}
        now_str = _fmt_ts()
        with self._db_lock, self._conn() as conn:
            row = conn.execute(
                "SELECT id, manual_tags, evolution_status, feedback, pinned, curator_note FROM usage_telemetry_logs WHERE id = ?",
                (int(log_id),),
            ).fetchone()
            if not row:
                return {"ok": False, "error": f"log #{log_id} not found"}

            try:
                cur_tags = json.loads(row["manual_tags"] or "[]")
                if not isinstance(cur_tags, list):
                    cur_tags = []
            except Exception:
                cur_tags = []

            if manual_tags is not None:
                cur_tags = _parse_tags(manual_tags)
            if add_tags is not None:
                for t in _parse_tags(add_tags):
                    if t not in cur_tags:
                        cur_tags.append(t)
            if remove_tags is not None:
                rem = set(_parse_tags(remove_tags))
                cur_tags = [t for t in cur_tags if t not in rem]
            cur_tags = cur_tags[:24]

            new_evo = str(row["evolution_status"] or "new")
            if evolution_status is not None and evolution_status.strip().lower() in _EVOLUTION_STATUSES:
                new_evo = evolution_status.strip().lower()

            new_fb = int(row["feedback"] or 0)
            if feedback is not None:
                new_fb = max(-1, min(1, _safe_int(feedback, 0)))

            new_pin = int(row["pinned"] or 0)
            if pinned is not None:
                new_pin = 1 if pinned else 0
            elif new_evo in ("queued", "applied") or bool(set(cur_tags) & _PIN_TRIGGER_TAGS):
                new_pin = 1

            new_note = str(row["curator_note"] or "")
            if curator_note is not None:
                new_note = redact_text(curator_note, 600)

            conn.execute(
                """
                UPDATE usage_telemetry_logs
                SET manual_tags = ?, evolution_status = ?, feedback = ?, pinned = ?,
                    curator_note = ?, curated_by = ?, curated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(cur_tags, ensure_ascii=False),
                    new_evo,
                    new_fb,
                    new_pin,
                    new_note,
                    str(curated_by or "operator")[:64],
                    now_str,
                    int(log_id),
                ),
            )
            conn.execute(
                "DELETE FROM usage_tag_index WHERE log_id = ? AND origin = 'manual'",
                (int(log_id),),
            )
            for t in cur_tags:
                conn.execute(
                    "INSERT OR REPLACE INTO usage_tag_index(log_id, tag, origin) VALUES (?, ?, 'manual')",
                    (int(log_id), t),
                )
            conn.commit()
            self._write_seq += 1
            updated = conn.execute(
                f"SELECT {_LIST_COLS} FROM usage_telemetry_logs WHERE id = ?",
                (int(log_id),),
            ).fetchone()
        return {"ok": True, "item": self._row_to_dict(updated, include_detail=False) if updated else None}

    def batch_curate(
        self,
        ids: list[int],
        *,
        add_tags: Any = None,
        remove_tags: Any = None,
        evolution_status: str | None = None,
        feedback: int | None = None,
        pinned: bool | None = None,
        curator_note: str | None = None,
        curated_by: str = "operator",
    ) -> dict[str, Any]:
        clean_ids = [int(x) for x in ids if _safe_int(x, 0) > 0][:200]
        updated = 0
        for lid in clean_ids:
            res = self.curate(
                lid,
                add_tags=add_tags,
                remove_tags=remove_tags,
                evolution_status=evolution_status,
                feedback=feedback,
                pinned=pinned,
                curator_note=curator_note,
                curated_by=curated_by,
            )
            if res.get("ok"):
                updated += 1
        if updated:
            self._write_seq += 1
        return {"ok": True, "updated": updated, "requested": len(clean_ids)}

    def analytics(self, *, days: int = 14, project: str = "") -> dict[str, Any]:
        from . import gateway_turbo
        ckey = ("analytics", id(self), self._write_seq, int(days), str(project or ""))
        return gateway_turbo.GLOBAL_CACHE.get_or_compute(
            "usage",
            ckey,
            lambda: self._analytics_uncached(days=days, project=project),
            ttl=15.0,
            swr=20.0,
        )

    def _analytics_uncached(self, *, days: int = 14, project: str = "") -> dict[str, Any]:
        safe_days = max(1, min(90, int(days)))
        cutoff = time.time() - safe_days * 86400
        clauses = ["ts_epoch >= ?"]
        params: list[Any] = [cutoff]
        if project and project.lower() != "all":
            clauses.append("project = ?")
            params.append(project)
        where_sql = " WHERE " + " AND ".join(clauses)

        with self._db_lock, self._conn() as conn:
            agg = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total,
                    COALESCE(AVG(quality_score), 0) AS avg_q,
                    COALESCE(SUM(CASE WHEN outcome = 'err' THEN 1 ELSE 0 END), 0) AS err_cnt,
                    COALESCE(SUM(CASE WHEN signal_kind IN ('friction', 'failure') THEN 1 ELSE 0 END), 0) AS fric_cnt,
                    COALESCE(SUM(CASE WHEN pinned = 1 THEN 1 ELSE 0 END), 0) AS pin_cnt,
                    COALESCE(SUM(CASE WHEN evolution_status != 'new' OR manual_tags != '[]' OR feedback != 0 THEN 1 ELSE 0 END), 0) AS cur_cnt,
                    COALESCE(SUM(CASE WHEN evolution_status = 'queued' THEN 1 ELSE 0 END), 0) AS queued_cnt,
                    COALESCE(SUM(CASE WHEN feedback > 0 THEN 1 ELSE 0 END), 0) AS pos_cnt,
                    COALESCE(SUM(CASE WHEN feedback < 0 THEN 1 ELSE 0 END), 0) AS neg_cnt
                FROM usage_telemetry_logs{where_sql}
                """,
                params,
            ).fetchone()

            lat_rows = conn.execute(
                f"SELECT duration_ms FROM usage_telemetry_logs{where_sql} AND duration_ms > 0 ORDER BY id DESC LIMIT 1000",
                params,
            ).fetchall()

            fp_rows = conn.execute(
                f"""
                SELECT
                    fingerprint, source, category, action, error_code,
                    COUNT(*) AS cnt,
                    AVG(quality_score) AS avg_q,
                    AVG(duration_ms) AS avg_ms,
                    MAX(id) AS sample_id
                FROM usage_telemetry_logs{where_sql}
                    AND (outcome != 'ok' OR quality_score < 90 OR signal_kind IN ('friction', 'failure'))
                GROUP BY fingerprint, source, category, action, error_code
                ORDER BY (COUNT(*) * (105.0 - AVG(quality_score))) DESC
                LIMIT 15
                """,
                params,
            ).fetchall()

            sample_ids = [int(r["sample_id"]) for r in fp_rows if r["sample_id"]]
            samples_by_id: dict[int, sqlite3.Row] = {}
            if sample_ids:
                placeholders = ",".join("?" for _ in sample_ids)
                s_rows = conn.execute(
                    f"SELECT id, summary, auto_tags FROM usage_telemetry_logs WHERE id IN ({placeholders}) LIMIT 15",
                    sample_ids,
                ).fetchall()
                samples_by_id = {int(sr["id"]): sr for sr in s_rows}

            evo_rows = conn.execute(
                f"SELECT evolution_status, COUNT(*) AS cnt FROM usage_telemetry_logs{where_sql} GROUP BY evolution_status",
                params,
            ).fetchall()

            src_rows = conn.execute(
                f"SELECT source, COUNT(*) AS cnt, AVG(quality_score) AS avg_q, AVG(duration_ms) AS avg_ms FROM usage_telemetry_logs{where_sql} GROUP BY source ORDER BY cnt DESC LIMIT 20",
                params,
            ).fetchall()

            cat_rows = conn.execute(
                f"SELECT category, COUNT(*) AS cnt, AVG(quality_score) AS avg_q FROM usage_telemetry_logs{where_sql} GROUP BY category ORDER BY cnt DESC LIMIT 20",
                params,
            ).fetchall()

            mod_rows = conn.execute(
                f"SELECT model, COUNT(*) AS cnt, AVG(quality_score) AS avg_q, AVG(duration_ms) AS avg_ms, COALESCE(SUM(tokens_est), 0) AS toks FROM usage_telemetry_logs{where_sql} AND model != '' GROUP BY model ORDER BY cnt DESC LIMIT 15",
                params,
            ).fetchall()

            tag_rows = conn.execute(
                f"""
                SELECT uti.tag, uti.origin, COUNT(*) AS cnt
                FROM usage_tag_index uti
                JOIN usage_telemetry_logs utl ON utl.id = uti.log_id
                {where_sql.replace('ts_epoch', 'utl.ts_epoch').replace('project', 'utl.project')}
                GROUP BY uti.tag, uti.origin
                ORDER BY cnt DESC
                LIMIT 30
                """,
                params,
            ).fetchall()

            daily_rows = conn.execute(
                f"""
                SELECT substr(ts, 1, 10) AS day, COUNT(*) AS cnt,
                       AVG(quality_score) AS avg_q,
                       COALESCE(SUM(CASE WHEN outcome = 'err' THEN 1 ELSE 0 END), 0) AS err_cnt
                FROM usage_telemetry_logs{where_sql}
                GROUP BY day
                ORDER BY day DESC
                LIMIT 30
                """,
                params,
            ).fetchall()

        total = int(agg["total"] or 0) if agg else 0
        lats = sorted(float(r["duration_ms"]) for r in lat_rows)
        hotspots = []
        for r in fp_rows:
            cnt = int(r["cnt"] or 0)
            avg_q = round(float(r["avg_q"] or 0.0), 1)
            avg_ms = round(float(r["avg_ms"] or 0.0), 1)
            sid = int(r["sample_id"] or 0)
            sr = samples_by_id.get(sid)
            s_tags: list[str] = []
            if sr and sr["auto_tags"]:
                try:
                    s_tags = json.loads(sr["auto_tags"])
                except Exception:
                    s_tags = []
            impact = round(cnt * max(5.0, 105.0 - avg_q), 1)
            hotspots.append({
                "fingerprint": r["fingerprint"],
                "source": r["source"],
                "category": r["category"],
                "action": r["action"],
                "errorCode": r["error_code"],
                "count": cnt,
                "avgQuality": avg_q,
                "avgDurationMs": avg_ms,
                "impactScore": impact,
                "sampleId": sid,
                "sampleSummary": str(sr["summary"]) if sr else "",
                "suggestedUpgrade": suggested_upgrade(str(r["action"]), str(r["error_code"]), s_tags, avg_ms),
            })

        funnel = {st: 0 for st in _EVOLUTION_STATUSES}
        for r in evo_rows:
            funnel[str(r["evolution_status"])] = int(r["cnt"] or 0)

        return {
            "ok": True,
            "days": safe_days,
            "kpis": {
                "total": total,
                "avgQuality": round(float(agg["avg_q"] or 0.0), 1) if agg else 0.0,
                "errorRate": round((int(agg["err_cnt"] or 0) * 100.0 / total), 2) if total else 0.0,
                "frictionRate": round((int(agg["fric_cnt"] or 0) * 100.0 / total), 2) if total else 0.0,
                "p50Ms": _percentile(lats, 0.50),
                "p95Ms": _percentile(lats, 0.95),
                "pinnedCount": int(agg["pin_cnt"] or 0) if agg else 0,
                "curatedCount": int(agg["cur_cnt"] or 0) if agg else 0,
                "queuedCount": int(agg["queued_cnt"] or 0) if agg else 0,
                "positiveCount": int(agg["pos_cnt"] or 0) if agg else 0,
                "negativeCount": int(agg["neg_cnt"] or 0) if agg else 0,
            },
            "hotspots": hotspots,
            "evolutionFunnel": funnel,
            "bySource": [{"source": r["source"], "count": int(r["cnt"]), "avgQuality": round(float(r["avg_q"] or 0), 1), "avgMs": round(float(r["avg_ms"] or 0), 1)} for r in src_rows],
            "byCategory": [{"category": r["category"], "count": int(r["cnt"]), "avgQuality": round(float(r["avg_q"] or 0), 1)} for r in cat_rows],
            "byModel": [{"model": r["model"], "count": int(r["cnt"]), "avgQuality": round(float(r["avg_q"] or 0), 1), "avgMs": round(float(r["avg_ms"] or 0), 1), "tokensEst": int(r["toks"] or 0)} for r in mod_rows],
            "tagCounts": [{"tag": r["tag"], "origin": r["origin"], "count": int(r["cnt"])} for r in tag_rows],
            "dailyTrend": list(reversed([{"day": r["day"], "count": int(r["cnt"]), "avgQuality": round(float(r["avg_q"] or 0), 1), "errors": int(r["err_cnt"] or 0)} for r in daily_rows])),
            "health": self.health(),
        }

    def export_dataset(
        self,
        *,
        fmt: str = "jsonl",
        project: str = "",
        source: str = "",
        outcome: str = "",
        signal: str = "",
        evolution_status: str = "",
        tag: str = "",
        pinned_only: bool = False,
        days: int = 30,
        limit: int = 1000,
    ) -> dict[str, Any]:
        safe_fmt = str(fmt or "jsonl").strip().lower()
        safe_limit = max(1, min(5000, int(limit)))
        where_sql, params = self._build_where(
            project=project, source=source, outcome=outcome,
            signal=signal, evolution_status=evolution_status, tag=tag,
            pinned_only=pinned_only, days=days,
        )
        with self._db_lock, self._conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM usage_telemetry_logs{where_sql} ORDER BY id DESC LIMIT ?",
                [*params, safe_limit],
            ).fetchall()

        items = [self._row_to_dict(r, include_detail=True) for r in rows]
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())

        if safe_fmt == "eval_pack":
            eval_cases = []
            for it in items:
                eval_cases.append({
                    "id": it["id"],
                    "eventId": it["eventId"],
                    "source": it["source"],
                    "category": it["category"],
                    "action": it["action"],
                    "model": it["model"],
                    "qualityScore": it["qualityScore"],
                    "signalKind": it["signalKind"],
                    "autoTags": it["autoTags"],
                    "manualTags": it["manualTags"],
                    "evolutionStatus": it["evolutionStatus"],
                    "feedback": it["feedback"],
                    "curatorNote": it["curatorNote"],
                    "summary": it["summary"],
                    "detail": it.get("detail", {}),
                })
            content = json.dumps(
                {
                    "schema": "allharness.eval_pack.v1",
                    "generatedAt": _fmt_ts(),
                    "count": len(eval_cases),
                    "cases": eval_cases,
                },
                ensure_ascii=False,
                indent=2,
            )
            return {
                "ok": True,
                "format": "eval_pack",
                "filename": f"usage-eval-pack-{stamp}.json",
                "mime": "application/json; charset=utf-8",
                "count": len(eval_cases),
                "content": content,
            }

        if safe_fmt == "evolution_brief":
            ana = self.analytics(days=max(1, days), project=project)
            kpis = ana.get("kpis", {})
            lines = [
                f"# AllHarness Self-Evolution Brief ({_fmt_ts()})",
                "",
                f"- Window: last {ana.get('days', 30)} days | Project: {project or 'all'} | Exported Samples: {len(items)}",
                f"- Total Events: {kpis.get('total', 0)} | Avg Quality: {kpis.get('avgQuality', 0)} | P95: {kpis.get('p95Ms', 0)}ms | Error Rate: {kpis.get('errorRate', 0)}%",
                f"- Curated: {kpis.get('curatedCount', 0)} | Pinned: {kpis.get('pinnedCount', 0)} | Queued: {kpis.get('queuedCount', 0)}",
                "",
                "## Top Clustered Upgrade Hotspots",
            ]
            for idx, hp in enumerate(ana.get("hotspots", [])[:10], 1):
                lines.append(
                    f"{idx}. **{hp['action'] or hp['category']}** (`{hp['source']}` · fp `{hp['fingerprint']}`) — "
                    f"{hp['count']}x, avgQ {hp['avgQuality']}, impact {hp['impactScore']} -> {hp['suggestedUpgrade']}"
                )
            lines.append("")
            lines.append("## Curated / High-Signal Samples")
            for it in items[:25]:
                tags = ", ".join(it["manualTags"] + it["autoTags"]) or "none"
                lines.append(
                    f"- [#{it['id']}] ({it['ts']}) `{it['source']}` Q={it['qualityScore']} [{it['evolutionStatus']}] "
                    f"tags=[{tags}] — {it['summary']}"
                )
                if it.get("curatorNote"):
                    lines.append(f"  - Note: {it['curatorNote']}")
            return {
                "ok": True,
                "format": "evolution_brief",
                "filename": f"usage-evolution-brief-{stamp}.md",
                "mime": "text/markdown; charset=utf-8",
                "count": len(items),
                "content": "\n".join(lines),
            }

        # Default: jsonl
        lines = [json.dumps(it, ensure_ascii=False) for it in items]
        return {
            "ok": True,
            "format": "jsonl",
            "filename": f"usage-telemetry-{stamp}.jsonl",
            "mime": "application/x-ndjson; charset=utf-8",
            "count": len(items),
            "content": "\n".join(lines),
        }

    def prune(
        self,
        *,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        max_rows: int = DEFAULT_MAX_ROWS,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Delete only unpinned, uncurated old/excess logs. Marked/pinned records are NEVER pruned."""
        safe_days = max(1, int(retention_days))
        cutoff = time.time() - safe_days * 86400
        unprotected_cond = (
            "pinned = 0 AND evolution_status = 'new' "
            "AND manual_tags = '[]' AND feedback = 0"
        )
        with self._db_lock, self._conn() as conn:
            prot_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM usage_telemetry_logs WHERE NOT ({unprotected_cond})"
            ).fetchone()
            protected_cnt = int(prot_row["cnt"]) if prot_row else 0

            old_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM usage_telemetry_logs WHERE ({unprotected_cond}) AND ts_epoch < ?",
                (cutoff,),
            ).fetchone()
            old_cnt = int(old_row["cnt"]) if old_row else 0

            tot_row = conn.execute("SELECT COUNT(*) AS cnt FROM usage_telemetry_logs").fetchone()
            total_cnt = int(tot_row["cnt"]) if tot_row else 0
            excess_cnt = max(0, (total_cnt - old_cnt) - max(1000, int(max_rows)))

            if dry_run:
                return {
                    "ok": True,
                    "dryRun": True,
                    "wouldDelete": old_cnt + excess_cnt,
                    "wouldDeleteOld": old_cnt,
                    "wouldDeleteExcess": excess_cnt,
                    "preservedProtected": protected_cnt,
                }

            deleted = 0
            if old_cnt > 0:
                cur = conn.execute(
                    f"DELETE FROM usage_telemetry_logs WHERE ({unprotected_cond}) AND ts_epoch < ?",
                    (cutoff,),
                )
                deleted += int(cur.rowcount or 0)
            if excess_cnt > 0:
                cur = conn.execute(
                    f"""
                    DELETE FROM usage_telemetry_logs
                    WHERE id IN (
                        SELECT id FROM usage_telemetry_logs
                        WHERE {unprotected_cond}
                        ORDER BY id ASC
                        LIMIT ?
                    )
                    """,
                    (excess_cnt,),
                )
                deleted += int(cur.rowcount or 0)
            if deleted > 0:
                conn.execute(
                    "DELETE FROM usage_tag_index WHERE NOT EXISTS (SELECT 1 FROM usage_telemetry_logs u WHERE u.id = usage_tag_index.log_id LIMIT 1)"
                )
                conn.commit()
        return {
            "ok": True,
            "dryRun": False,
            "deleted": deleted,
            "preservedProtected": protected_cnt,
        }


_STORES: dict[str, UsageTelemetryStore] = {}
_STORES_LOCK = threading.Lock()


def get_store(board: Any) -> UsageTelemetryStore:
    state_dir = Path(board.storage.db_path).parent
    key = str(state_dir.resolve())
    with _STORES_LOCK:
        st = _STORES.get(key)
        if st is None:
            st = UsageTelemetryStore(state_dir)
            _STORES[key] = st
        return st


def _close_all_stores() -> None:
    with _STORES_LOCK:
        for st in list(_STORES.values()):
            try:
                st.close()
            except Exception:
                pass


atexit.register(_close_all_stores)
