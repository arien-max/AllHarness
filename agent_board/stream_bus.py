"""Zero-polling multiplexed SSE & micro-batched streaming bus for AllHarness Gateway."""
from __future__ import annotations

from collections import deque
import json
import threading
import time
from typing import Any, Callable

from . import env_compat

COALESCE_WINDOW_SEC = 0.024
COALESCE_MAX_CHARS = 128
LIVE_STREAM_MAX_ITEMS = 1000
LIVE_STREAM_MAX_BYTES = 8 * 1024 * 1024


class LiveStreamBufferError(Exception):
    """Raised when a slow SSE subscriber exceeds its in-flight item or byte budget."""

    def __init__(self, reason: str, last_sequence: int) -> None:
        super().__init__(reason)
        self.reason = reason
        self.last_sequence = last_sequence


class LiveStreamBudget:
    """Bounded per-subscriber delivery budget (T3 Code LiveStreamBudget pattern)."""

    def __init__(self, *, max_items: int = LIVE_STREAM_MAX_ITEMS, max_bytes: int = LIVE_STREAM_MAX_BYTES) -> None:
        self.max_items = max(1, int(max_items))
        self.max_bytes = max(1024, int(max_bytes))
        self.items = 0
        self.bytes = 0

    def charge(self, frame_bytes: int, last_sequence: int) -> None:
        self.items += 1
        self.bytes += max(0, int(frame_bytes))
        if self.items > self.max_items:
            raise LiveStreamBufferError("item_budget_exceeded", last_sequence)
        if self.bytes > self.max_bytes:
            raise LiveStreamBufferError("byte_budget_exceeded", last_sequence)

    def reset_window(self) -> None:
        self.items = 0
        self.bytes = 0


def format_sse_frame(event_name: str, data: dict[str, Any], *, event_id: str | int | None = None) -> bytes:
    """Encode one SSE frame as UTF-8 bytes."""
    lines: list[str] = []
    if event_id is not None and str(event_id) != "":
        lines.append(f"id: {event_id}")
    if event_name:
        lines.append(f"event: {event_name}")
    payload = json.dumps(data, ensure_ascii=False)
    lines.append(f"data: {payload}")
    return ("\n".join(lines) + "\n\n").encode("utf-8")


class StreamBus:
    """In-memory bounded ring buffer with 24ms/128-char delta coalescing and Condition wakeup."""

    def __init__(self, *, maxlen: int | None = None, on_publish: Callable[[], None] | None = None) -> None:
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        if maxlen is None:
            eff_maxlen = env_compat.env_int(
                "ALLHARNESS_STREAM_BUS_MAXLEN",
                "FLOWOPS_STREAM_BUS_MAXLEN",
                default=8192,
                minimum=256,
                maximum=65536,
            )
        else:
            eff_maxlen = max(128, int(maxlen))
        self._events: deque[dict[str, Any]] = deque(maxlen=eff_maxlen)
        self._seq = 0
        self._pruned_through_seq = 0
        self._on_publish = on_publish
        self._pending: dict[tuple[str, str, str], dict[str, Any]] = {}
        self._flush_timer: threading.Timer | None = None

    @property
    def seq(self) -> int:
        with self._lock:
            return self._seq

    @property
    def pruned_through_seq(self) -> int:
        with self._lock:
            return self._pruned_through_seq

    def _emit_locked(self, event_type: str, channel: str, payload: dict[str, Any]) -> int:
        self._seq += 1
        seq = self._seq
        item = {
            "seq": seq,
            "type": str(event_type or "message"),
            "channel": str(channel or ""),
            "ts": round(time.time(), 4),
            "data": dict(payload or {}),
        }
        if self._events.maxlen is not None and len(self._events) >= self._events.maxlen:
            evicted_seq = int(self._events[0].get("seq") or 0)
            if evicted_seq > self._pruned_through_seq:
                self._pruned_through_seq = evicted_seq
        self._events.append(item)
        self._cond.notify_all()
        return seq

    def _cancel_timer_locked(self) -> None:
        t = self._flush_timer
        if t is not None:
            try:
                t.cancel()
            except Exception:
                pass
            self._flush_timer = None

    def _schedule_timer_locked(self) -> None:
        if self._flush_timer is not None:
            return
        t = threading.Timer(COALESCE_WINDOW_SEC, self.flush)
        t.daemon = True
        self._flush_timer = t
        t.start()

    def _flush_channel_locked(self, channel: str = "") -> int:
        emitted = 0
        keys = [
            k for k in list(self._pending.keys())
            if not channel or k[1] == channel
        ]
        for k in keys:
            buf = self._pending.pop(k, None)
            if not buf:
                continue
            payload = dict(buf["base"])
            delta_field = buf["deltaField"]
            payload[delta_field] = "".join(buf["chunks"])
            self._emit_locked(k[0], k[1], payload)
            emitted += 1
        if not self._pending:
            self._cancel_timer_locked()
        return emitted

    def flush(self, channel: str = "") -> int:
        """Flush pending coalesced delta frames (all or for one channel)."""
        notify = False
        with self._lock:
            emitted = self._flush_channel_locked(channel)
            notify = emitted > 0
        if notify and self._on_publish is not None:
            try:
                self._on_publish()
            except Exception:
                pass
        return emitted

    def publish(
        self,
        event_type: str,
        channel: str,
        payload: dict[str, Any],
        *,
        coalesce_key: str = "",
        delta_field: str = "delta",
    ) -> int:
        """Publish an event; coalesces high-frequency text/thought deltas."""
        et = str(event_type or "message")
        ch = str(channel or "")
        ck = str(coalesce_key or "")
        notify = False
        seq = 0
        with self._lock:
            if ck and isinstance(payload.get(delta_field), str) and payload.get(delta_field):
                key = (et, ch, ck)
                chunk = str(payload[delta_field])
                buf = self._pending.get(key)
                if buf is None:
                    base = {k: v for k, v in payload.items() if k != delta_field}
                    buf = {
                        "base": base,
                        "deltaField": delta_field,
                        "chunks": [chunk],
                        "chars": len(chunk),
                        "firstAt": time.monotonic(),
                    }
                    self._pending[key] = buf
                else:
                    buf["chunks"].append(chunk)
                    buf["chars"] += len(chunk)
                    # Keep latest metadata fields (e.g. status, elapsed) updated
                    for k, v in payload.items():
                        if k != delta_field:
                            buf["base"][k] = v
                age = time.monotonic() - float(buf["firstAt"])
                if buf["chars"] >= COALESCE_MAX_CHARS or age >= COALESCE_WINDOW_SEC:
                    merged = dict(buf["base"])
                    merged[delta_field] = "".join(buf["chunks"])
                    self._pending.pop(key, None)
                    if not self._pending:
                        self._cancel_timer_locked()
                    seq = self._emit_locked(et, ch, merged)
                    notify = True
                else:
                    self._schedule_timer_locked()
                    seq = self._seq
            else:
                if ch:
                    self._flush_channel_locked(ch)
                seq = self._emit_locked(et, ch, payload)
                notify = True
        if notify and self._on_publish is not None:
            try:
                self._on_publish()
            except Exception:
                pass
        return seq

    def since(
        self,
        since_seq: int = 0,
        *,
        channels: set[str] | None = None,
        limit: int = 200,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Return (latest_seq, matching_events) strictly after since_seq."""
        lim = max(1, min(500, int(limit or 200)))
        with self._lock:
            # Flush expired coalesced chunks opportunistically on read
            now = time.monotonic()
            expired = [
                k for k, buf in self._pending.items()
                if (not channels or k[1] in channels) and (now - float(buf["firstAt"])) >= COALESCE_WINDOW_SEC
            ]
            for k in expired:
                buf = self._pending.pop(k, None)
                if buf:
                    merged = dict(buf["base"])
                    merged[buf["deltaField"]] = "".join(buf["chunks"])
                    self._emit_locked(k[0], k[1], merged)
            if not self._pending:
                self._cancel_timer_locked()

            latest = self._seq
            out: list[dict[str, Any]] = []
            for ev in self._events:
                if ev["seq"] <= since_seq:
                    continue
                if channels is not None and ev["channel"] not in channels:
                    continue
                out.append(ev)
                if len(out) >= lim:
                    break
            return latest, out

    def since_checked(
        self,
        since_seq: int = 0,
        *,
        channels: set[str] | None = None,
        limit: int = 200,
        max_bytes: int = LIVE_STREAM_MAX_BYTES,
    ) -> tuple[int, list[dict[str, Any]], bool, str]:
        """Race-safe cursor replay with prunedThroughSequence double-check and byte cap.

        Returns ``(latest_seq, items, snapshot_required, reason)``.
        """
        want = max(0, int(since_seq or 0))
        with self._lock:
            latest_before = self._seq
            pruned_before = self._pruned_through_seq
            if want > latest_before:
                return latest_before, [], True, "cursor_ahead_of_high_water"
            if want > 0 and want < pruned_before:
                return latest_before, [], True, "cursor_pruned"

            latest, items = self.since(want, channels=channels, limit=limit)
            pruned_after = self._pruned_through_seq
            if want > 0 and want < pruned_after:
                return latest, [], True, "cursor_pruned_during_read"

            total_bytes = 0
            for ev in items:
                total_bytes += len(json.dumps(ev, ensure_ascii=False).encode("utf-8"))
                if total_bytes > max_bytes:
                    return latest, [], True, "replay_byte_budget_exceeded"
            return latest, items, False, ""

    def wait(
        self,
        since_seq: int = 0,
        *,
        channels: set[str] | None = None,
        timeout: float = 15.0,
        limit: int = 200,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Block until at least one matching event arrives after since_seq or timeout."""
        deadline = time.monotonic() + max(0.05, float(timeout or 15.0))
        with self._lock:
            while True:
                latest, items = self.since(since_seq, channels=channels, limit=limit)
                if items:
                    return latest, items
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return latest, []
                self._cond.wait(timeout=min(rem, 0.5 if self._pending else rem))


def stream_channel_sse(
    wfile,
    board,
    *,
    channels: set[str] | None = None,
    since_seq: int = 0,
    max_items: int = LIVE_STREAM_MAX_ITEMS,
    max_bytes: int = LIVE_STREAM_MAX_BYTES,
    allow_collab: bool = True,
) -> None:
    """Dedicated filtered SSE stream for /_board/api/stream?channel=..."""
    bus: StreamBus | None = getattr(board, "stream_bus", None) if board is not None else None
    last_seq = max(0, int(since_seq or 0))
    budget = LiveStreamBudget(max_items=max_items, max_bytes=max_bytes)
    try:
        if bus is not None and last_seq > 0:
            latest, missed, snap_req, reason = bus.since_checked(last_seq, channels=channels, max_bytes=max_bytes)
            if snap_req:
                wfile.write(format_sse_frame("snapshot_required", {"lastSequence": latest, "reason": reason}, event_id=latest))
                wfile.flush()
                return
            for ev in missed:
                last_seq = max(last_seq, int(ev["seq"]))
                if not allow_collab and ev.get("type") == "collab_delta":
                    continue
                frame = format_sse_frame(
                    ev["type"],
                    {"seq": ev["seq"], "channel": ev["channel"], "ts": ev["ts"], **ev["data"]},
                    event_id=ev["seq"],
                )
                budget.charge(len(frame), last_seq)
                wfile.write(frame)
            budget.reset_window()
        elif bus is not None and last_seq == 0:
            last_seq = bus.seq

        wfile.write(format_sse_frame("ready", {"seq": last_seq, "channels": sorted(channels) if channels else []}, event_id=last_seq))
        wfile.flush()
        while True:
            if bus is None:
                time.sleep(5)
                wfile.write(b": keepalive\n\n")
                wfile.flush()
                continue
            new_seq, items = bus.wait(last_seq, channels=channels, timeout=15.0)
            if items:
                budget.reset_window()
                for ev in items:
                    last_seq = max(last_seq, int(ev["seq"]))
                    if not allow_collab and ev.get("type") == "collab_delta":
                        continue
                    frame = format_sse_frame(
                        ev["type"],
                        {"seq": ev["seq"], "channel": ev["channel"], "ts": ev["ts"], **ev["data"]},
                        event_id=ev["seq"],
                    )
                    budget.charge(len(frame), last_seq)
                    wfile.write(frame)
                wfile.flush()
            else:
                last_seq = max(last_seq, new_seq)
                wfile.write(b": keepalive\n\n")
                wfile.flush()
    except LiveStreamBufferError as exc:
        try:
            wfile.write(format_sse_frame("snapshot_required", {"lastSequence": exc.last_sequence, "reason": exc.reason}, event_id=exc.last_sequence))
            wfile.flush()
        except OSError:
            pass
        return
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        return


def stream_compress(wfile, board, body: bytes) -> None:
    """Stream context compression progress and tokens over SSE."""
    from . import context_compressor
    try:
        payload = json.loads(body.decode("utf-8") or "{}") if body else {}
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    backend = str(payload.get("backend") or "api").strip().lower()
    pid = str(payload.get("providerId") or "")
    provider = board.runner.openai_store.get_provider(pid, purpose="compress", include_secret=True) if backend == "api" else None
    if backend == "api" and not provider:
        err = json.dumps({"ok": False, "error": "尚未配置 OpenAI 兼容压缩模型，请先添加 API 配置或改用极速压缩"}, ensure_ascii=False)
        try:
            wfile.write(f"event: error\ndata: {err}\n\n".encode("utf-8"))
            wfile.flush()
        except OSError:
            pass
        return
    lock = threading.Lock()
    cancel_event = threading.Event()

    def on_event(ev: str, data: dict) -> None:
        chunk = f"event: {ev}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
        with lock:
            try:
                wfile.write(chunk)
                wfile.flush()
            except OSError:
                cancel_event.set()

    context_compressor.compress_handoff_context(
        board.storage, provider,
        chat_id=int(payload.get("chatId") or 0),
        handoff_sources=payload.get("handoffSources") if isinstance(payload.get("handoffSources"), list) else [],
        user_intent=str(payload.get("userIntent") or ""),
        target_harness=str(payload.get("targetHarness") or ""),
        include_current_chat=payload.get("includeCurrentChat", True) is not False,
        mode=str(payload.get("mode") or "balanced"),
        backend=backend,
        raw_text_override=str(payload.get("rawText") or ""),
        on_event=on_event,
        cancel_event=cancel_event,
    )


def stream_bind_compress(wfile, board, body: bytes) -> None:
    """Stream per-card context compression & binding over SSE."""
    from . import context_compressor
    try:
        payload = json.loads(body.decode("utf-8") or "{}") if body else {}
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    backend = str(payload.get("backend") or "api").strip().lower()
    pid = str(payload.get("providerId") or "")
    provider = board.runner.openai_store.get_provider(pid, purpose="compress", include_secret=True) if backend == "api" else None
    lock = threading.Lock()
    cancel_event = threading.Event()

    def on_event(ev: str, data: dict) -> None:
        chunk = f"event: {ev}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode("utf-8")
        with lock:
            try:
                wfile.write(chunk)
                wfile.flush()
            except OSError:
                cancel_event.set()

    context_compressor.compress_and_bind(
        board.storage,
        source_key=str(payload.get("sourceKey") or ""),
        task_id=int(payload.get("taskId") or 0),
        compress_kind=str(payload.get("compressKind") or payload.get("kind") or "handoff"),
        backend=backend, provider=provider, runner=board.runner,
        cli_harness=str(payload.get("cliHarness") or ""),
        mode=str(payload.get("mode") or "balanced"),
        user_intent=str(payload.get("userIntent") or ""),
        target_harness=str(payload.get("targetHarness") or ""),
        cwd=str(payload.get("cwd") or ""),
        on_event=on_event, cancel_event=cancel_event,
    )


def stream_sse(wfile, board, *, since_rev: int = 0, allow_collab: bool = True) -> None:
    """Push revision snapshots, replays, and multiplexed StreamBus events over SSE."""
    from . import execution_recovery

    def _payload(rev: int, *, replay_truncated: bool = False) -> bytes:
        summary = board.summary() if board is not None else {}
        runs = board.storage.active_runs() if board is not None and hasattr(board, "storage") else []
        data = {
            "revision": rev,
            "asOf": summary.get("asOf"),
            "counts": {
                "active": summary.get("active", 0),
                "locked": summary.get("locked", 0),
                "waiting": summary.get("waiting", 0),
                "conflicts": summary.get("conflicts", 0),
                "stale": summary.get("stale", 0),
                "agents": len(summary.get("agents") or []),
            },
            "activeRuns": len(runs),
        }
        if replay_truncated:
            data["replayTruncated"] = True
        return json.dumps(data, ensure_ascii=False).encode("utf-8")

    resume_from = max(0, int(since_rev or 0))
    last_rev = getattr(board, "revision", 1) if board is not None else 1
    bus = getattr(board, "stream_bus", None) if board is not None else None
    last_stream_seq = bus.seq if bus is not None else 0
    try:
        replay_truncated = False
        if resume_from > 0 and board is not None and hasattr(board, "storage"):
            missed, replay_truncated = execution_recovery.replay_events_since(board.storage, resume_from, limit=200)
            for ev in missed:
                ev_rev = int(ev.get("revision") or last_rev)
                ev_bytes = json.dumps(ev, ensure_ascii=False).encode("utf-8")
                wfile.write(f"id: {ev_rev}\nevent: replay\ndata: ".encode("ascii") + ev_bytes + b"\n\n")
        wfile.write(
            f"id: {last_rev}\nevent: snapshot\ndata: ".encode("ascii")
            + _payload(last_rev, replay_truncated=replay_truncated)
            + b"\n\n"
        )
        wfile.flush()
        while True:
            if board is None:
                time.sleep(5)
                wfile.write(b": keepalive\n\n")
                wfile.flush()
                continue
            if hasattr(board, "wait_activity"):
                new_rev, new_seq, stream_items = board.wait_activity(last_rev, last_stream_seq, timeout=15.0)
            else:
                new_rev = board.wait_revision(last_rev, timeout=15.0)
                new_seq, stream_items = last_stream_seq, []
            wrote = False
            if new_rev != last_rev:
                last_rev = new_rev
                wfile.write(f"id: {last_rev}\nevent: change\ndata: ".encode("ascii") + _payload(last_rev) + b"\n\n")
                wrote = True
            if stream_items:
                for sev in stream_items:
                    last_stream_seq = max(last_stream_seq, int(sev.get("seq") or 0))
                    ev_name = str(sev.get("type") or "message")
                    if not allow_collab and ev_name == "collab_delta":
                        continue
                    ev_body = json.dumps(
                        {"seq": sev.get("seq"), "channel": sev.get("channel"), "ts": sev.get("ts"), **(sev.get("data") or {})},
                        ensure_ascii=False,
                    ).encode("utf-8")
                    wfile.write(f"event: {ev_name}\ndata: ".encode("ascii") + ev_body + b"\n\n")
                wrote = True
            else:
                last_stream_seq = max(last_stream_seq, new_seq)
            if wrote:
                wfile.flush()
            else:
                wfile.write(b": keepalive\n\n")
                wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        return
