"""AllHarness MCP Runtime Engine v2: parallel batching, cancellation, idempotency, DAG tasks, and boot recovery.

Pure stdlib module providing:
1. Shared bounded ThreadPoolExecutor & JSON-RPC 2.0 conflict-aware parallel batching.
2. `mcp_batch` meta-tool for single-RTT parallel fan-out across any MCP client.
3. `CancelRegistry` for real-time in-flight cancellation of tools and child processes.
4. `McpRuntimeStore` (`<board_dir>/mcp-runtime.db` SQLite WAL):
   - Persistent idempotency cache with in-flight coalescing (`X-Idempotency-Key` / `_meta.idempotencyKey`).
   - Persistent async tasks & 1..32-node topological DAG execution (`mcp_task`),
     with checkpointed resume/retry, Condition-based `wait`, and `reconcile_on_boot`.
5. `build_manifest_payload` advertising v2 engine capabilities.
"""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
import json
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from typing import Any, Callable

_SHARED_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="ah-mcp-rt")

_READONLY_TOOLS_HINT = frozenset({
    "gateway_overview", "gateway_guide", "gui_clients_status", "gateway_api_catalog",
    "gateway_notices", "board_summary", "task_list", "task_get", "task_check",
    "task_liveness", "locks_list", "events_query", "board_metrics", "workflow_get",
    "verifications_list", "evidence_chain_verify", "recovery_report", "harness_list",
    "harness_matrix", "run_list", "run_get", "run_log", "chat_list", "chat_get", "chain_list",
    "mesh_wait", "wait_agent", "mesh_status", "shared_context", "skills_search", "skill_get",
    "mcp_errors_list", "projects_list", "context_index", "context_pack",
    "worktree_list", "worktree_diff", "worktree_advise", "worktree_radar", "deploy_guide", "deploy_status", "deploy_job",
    "project_info", "fs_list", "fs_find", "fs_read", "fs_search", "fs_stat",
    "fs_read_batch", "fs_stream_read", "git_status", "git_diff", "git_log", "git_show",
    "code_symbols", "env_diagnose", "artifact_list", "artifact_image_read",
    "project_image_read", "local_http_probe", "mcp_task",
})


def _jdump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _jload(raw: Any, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


# ── Real-time In-Flight Cancellation Registry ────────────────────────────────


@dataclass
class CancelToken:
    session_id: str
    request_id: Any
    event: threading.Event = field(default_factory=threading.Event)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _cancellers: list[Callable[[], None]] = field(default_factory=list, repr=False)

    def add_canceller(self, fn: Callable[[], None]) -> None:
        if not callable(fn):
            return
        run_now = False
        with self._lock:
            if self.event.is_set():
                run_now = True
            else:
                self._cancellers.append(fn)
        if run_now:
            try:
                fn()
            except Exception:
                pass

    def cancel(self) -> None:
        self.event.set()
        with self._lock:
            fns = list(self._cancellers)
            self._cancellers.clear()
        for fn in fns:
            try:
                fn()
            except Exception:
                pass


class CancelRegistry:
    """Tracks active JSON-RPC requests and async tasks for instant cancellation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: dict[tuple[str, str], CancelToken] = {}

    @staticmethod
    def _key(session_id: str, req_id: Any) -> tuple[str, str]:
        return str(session_id or ""), repr(req_id)

    def register(self, session_id: str, req_id: Any) -> CancelToken:
        tok = CancelToken(session_id=str(session_id or ""), request_id=req_id)
        if req_id is None:
            return tok
        with self._lock:
            self._tokens[self._key(session_id, req_id)] = tok
        return tok

    def unregister(self, session_id: str, req_id: Any) -> None:
        if req_id is None:
            return
        with self._lock:
            self._tokens.pop(self._key(session_id, req_id), None)

    def cancel(self, session_id: str, req_id: Any) -> bool:
        with self._lock:
            tok = self._tokens.get(self._key(session_id, req_id))
        if tok is None:
            return False
        tok.cancel()
        return True


CANCEL_REGISTRY = CancelRegistry()


# ── Conflict-Aware Parallel JSON-RPC Batching ────────────────────────────────


def _conflict_key_for_call(tool_name: str, arguments: Any) -> str:
    if not tool_name or tool_name in _READONLY_TOOLS_HINT:
        return ""
    if not isinstance(arguments, dict):
        return f"mut:{tool_name}"
    proj = str(arguments.get("project") or "").strip()
    path = str(arguments.get("path") or arguments.get("fromPath") or "").strip().replace("\\", "/")
    if path:
        return f"path:{proj}:{path}"
    if tool_name in ("fs_tx_apply", "fs_patch"):
        return f"tx:{proj}"
    return f"mut:{tool_name}:{proj}"


def execute_rpc_batch(
    items: list[Any],
    *,
    auth,
    session,
    headers,
    query: dict,
    board,
    queue_obj,
    deploy_dispatch,
    protocol_hint: str,
    handle_rpc_item_fn,
) -> tuple[list[dict[str, Any]], str, Any]:
    """Execute a JSON-RPC 2.0 batch with ordered handshake/notifications and parallel tool calls."""
    n = len(items)
    results: list[dict[str, Any] | None] = [None] * n
    created_sid = ""
    cur_session = session

    # Pre-pass: execute initialize & notifications in strict order
    deferred: list[tuple[int, dict[str, Any], str]] = []
    for idx, item in enumerate(items):
        is_dict = isinstance(item, dict)
        method = str(item.get("method") or "") if is_dict else ""
        has_id = ("id" in item) if is_dict else False
        if not is_dict or not has_id or method == "initialize":
            resp, new_sess = handle_rpc_item_fn(
                item, auth=auth, session=cur_session, headers=headers, query=query,
                board=board, queue_obj=queue_obj, deploy_dispatch=deploy_dispatch,
                protocol_hint=protocol_hint,
            )
            if new_sess is not None:
                created_sid = new_sess.id
                cur_session = new_sess
            results[idx] = resp
        else:
            ckey = ""
            if method == "tools/call":
                params = item.get("params") if isinstance(item.get("params"), dict) else {}
                ckey = _conflict_key_for_call(str(params.get("name") or ""), params.get("arguments"))
            deferred.append((idx, item, ckey))

    if len(deferred) <= 1:
        for idx, item, _ in deferred:
            resp, new_sess = handle_rpc_item_fn(
                item, auth=auth, session=cur_session, headers=headers, query=query,
                board=board, queue_obj=queue_obj, deploy_dispatch=deploy_dispatch,
                protocol_hint=protocol_hint,
            )
            if new_sess is not None:
                created_sid = new_sess.id
                cur_session = new_sess
            results[idx] = resp
    else:
        # Group conflicting writes together in submission order; run independent groups in parallel
        independent: list[tuple[int, dict[str, Any]]] = []
        chains: dict[str, list[tuple[int, dict[str, Any]]]] = {}
        for idx, item, ckey in deferred:
            if not ckey:
                independent.append((idx, item))
            else:
                chains.setdefault(ckey, []).append((idx, item))

        def _run_one(pair: tuple[int, dict[str, Any]]) -> tuple[int, dict[str, Any] | None]:
            i, it = pair
            resp, _ = handle_rpc_item_fn(
                it, auth=auth, session=cur_session, headers=headers, query=query,
                board=board, queue_obj=queue_obj, deploy_dispatch=deploy_dispatch,
                protocol_hint=protocol_hint,
            )
            return i, resp

        def _run_chain(chain: list[tuple[int, dict[str, Any]]]) -> list[tuple[int, dict[str, Any] | None]]:
            out: list[tuple[int, dict[str, Any] | None]] = []
            for pair in chain:
                out.append(_run_one(pair))
            return out

        futures = [_SHARED_POOL.submit(_run_one, p) for p in independent]
        chain_futures = [_SHARED_POOL.submit(_run_chain, ch) for ch in chains.values()]
        for fut in as_completed(futures):
            i, resp = fut.result()
            results[i] = resp
        for cfut in as_completed(chain_futures):
            for i, resp in cfut.result():
                results[i] = resp

    final_responses = [r for r in results if r is not None]
    return final_responses, created_sid, cur_session


# ── Single-RTT Parallel Fan-Out Meta-Tool (`mcp_batch`) ──────────────────────


def _make_sub_ctx(ctx, *, step_recorder=None):
    from . import mcp_http
    return mcp_http.ExecContext(
        board=ctx.board,
        queue=ctx.queue,
        deploy_dispatch=ctx.deploy_dispatch,
        internal_headers=ctx.internal_headers,
        is_local=ctx.is_local,
        role=ctx.role,
        agent=ctx.agent,
        client_name=ctx.client_name,
        version=ctx.version,
        toolsets=ctx.toolsets,
        readonly=ctx.readonly,
        session=ctx.session,
        project=ctx.project,
        token_meta=dict(ctx.token_meta or {}),
        client_ip=ctx.client_ip,
        client_origin=ctx.client_origin,
        client_host=ctx.client_host,
        step_recorder=step_recorder,
        task_id=getattr(ctx, "task_id", 0),
        parent_agent=getattr(ctx, "parent_agent", ""),
        subagent_id=getattr(ctx, "subagent_id", ""),
        request_id=getattr(ctx, "request_id", None),
        cancel_event=getattr(ctx, "cancel_event", None),
        cancel_token=getattr(ctx, "cancel_token", None),
    )


def exec_mcp_batch(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Execute 1..32 heterogeneous MCP tool calls in parallel within one RTT."""
    from . import mcp_catalog, mcp_federation, mcp_http

    calls = args.get("calls")
    if not isinstance(calls, list) or not calls or len(calls) > 32:
        return {"ok": False, "error": "calls 必须为 1..32 项数组"}

    parallel = bool(args.get("parallel", True))
    max_conc = max(1, min(int(args.get("maxConcurrency") or 8), 16))
    stop_on_err = bool(args.get("stopOnError", False))
    timeout_sec = max(1.0, min(float(args.get("timeoutSec") or 60.0), 120.0))

    visible_names = mcp_http._cached_visible_names(ctx.role, ctx.toolsets, ctx.readonly)
    cancel_evt = getattr(ctx, "cancel_event", None)
    stop_flag = threading.Event()
    t_start = time.perf_counter()

    # Validate upfront
    prepared: list[tuple[int, str, str, dict[str, Any], Any, str]] = []
    early_errors: dict[int, dict[str, Any]] = {}
    for idx, raw_call in enumerate(calls):
        if not isinstance(raw_call, dict):
            early_errors[idx] = {"id": str(idx), "ok": False, "error": "call 必须是对象"}
            continue
        cid = str(raw_call.get("id") or idx)
        tname = str(raw_call.get("tool") or "").strip()
        targs = raw_call.get("arguments") if raw_call.get("arguments") is not None else {}
        if not tname or not isinstance(targs, dict):
            early_errors[idx] = {"id": cid, "tool": tname, "ok": False, "error": "tool 与 arguments 无效"}
            continue
        if tname == "mcp_batch":
            early_errors[idx] = {"id": cid, "tool": tname, "ok": False, "error": "禁止嵌套调用 mcp_batch"}
            continue
        tool = mcp_catalog.TOOLS_BY_NAME.get(tname)
        if tool is None:
            fed_spec = mcp_federation.resolve_tool(ctx.board, tname)
            if fed_spec is None:
                early_errors[idx] = {"id": cid, "tool": tname, "ok": False, "error": f"Unknown tool: {tname}"}
                continue
            if "federation" not in (ctx.toolsets or set()):
                early_errors[idx] = {"id": cid, "tool": tname, "ok": False, "error": f"Tool '{tname}' is not enabled for current toolsets"}
                continue
            prepared.append((idx, cid, tname, targs, fed_spec, ""))
            continue
        if tname not in visible_names:
            early_errors[idx] = {"id": cid, "tool": tname, "ok": False, "error": f"Tool '{tname}' is not enabled for role '{ctx.role}'"}
            continue
        schema_err = mcp_catalog.validate_schema(targs, tool.schema)
        if schema_err:
            early_errors[idx] = {"id": cid, "tool": tname, "ok": False, "error": f"Invalid arguments: {schema_err}"}
            continue
        ckey = _conflict_key_for_call(tname, targs)
        prepared.append((idx, cid, tname, targs, tool, ckey))

    results: list[dict[str, Any] | None] = [None] * len(calls)
    for idx, err_obj in early_errors.items():
        results[idx] = err_obj
    if stop_on_err and early_errors:
        early_list = [
            results[i] if results[i] is not None else {
                "id": str(calls[i].get("id") or f"c{i + 1}") if isinstance(calls[i], dict) else f"c{i + 1}",
                "tool": str(calls[i].get("tool") or calls[i].get("name") or "") if isinstance(calls[i], dict) else "",
                "ok": False,
                "skipped": True,
            }
            for i in range(len(calls))
        ]
        return {
            "ok": True,
            "allSucceeded": False,
            "partialFailure": False,
            "stoppedEarly": True,
            "status": "all_failed",
            "total": len(calls),
            "succeeded": 0,
            "failed": len(early_list),
            "skipped": len(early_list) - len(early_errors),
            "elapsedMs": round((time.perf_counter() - t_start) * 1000.0, 2),
            "results": early_list,
        }

    def _exec_one(item: tuple[int, str, str, dict[str, Any], Any, str]) -> tuple[int, dict[str, Any]]:
        idx, cid, tname, targs, tool, _ = item
        if (cancel_evt is not None and cancel_evt.is_set()) or stop_flag.is_set():
            return idx, {"id": cid, "tool": tname, "ok": False, "skipped": True, "error": "cancelled or stopped"}
        t0 = time.perf_counter()
        sub_ctx = _make_sub_ctx(ctx)
        if isinstance(tool, mcp_federation.FederatedToolSpec):
            obj, is_err, _ = mcp_federation.get_hub(ctx.board).execute_spec(tool, targs, sub_ctx)
        else:
            obj, is_err = mcp_http._execute_counted_tool(tool, targs, sub_ctx)
        ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if is_err and stop_flag is not None and stop_on_err:
            stop_flag.set()
        item_out: dict[str, Any] = {
            "id": cid,
            "tool": tname,
            "ok": not is_err,
            "durationMs": ms,
            "result": obj,
        }
        if is_err and isinstance(obj, dict) and obj.get("error"):
            item_out["error"] = str(obj.get("error"))
        return idx, item_out

    if not parallel or len(prepared) <= 1:
        for item in prepared:
            idx, res_obj = _exec_one(item)
            results[idx] = res_obj
            if not res_obj.get("ok") and stop_on_err:
                break
    else:
        independent: list[tuple[int, str, str, dict[str, Any], Any, str]] = []
        chains: dict[str, list[tuple[int, str, str, dict[str, Any], Any, str]]] = {}
        for item in prepared:
            ckey = item[5]
            if not ckey:
                independent.append(item)
            else:
                chains.setdefault(ckey, []).append(item)

        def _exec_chain(chain):
            out = []
            for it in chain:
                out.append(_exec_one(it))
            return out

        deadline = time.monotonic() + timeout_sec
        pool = ThreadPoolExecutor(max_workers=min(max_conc, max(1, len(independent) + len(chains))))
        timed_out = False
        try:
            futs = {pool.submit(_exec_one, it): it for it in independent}
            cfuts = {pool.submit(_exec_chain, ch): ch for ch in chains.values()}
            try:
                for fut in as_completed(futs, timeout=max(0.1, deadline - time.monotonic())):
                    it = futs[fut]
                    try:
                        idx, res_obj = fut.result()
                        results[idx] = res_obj
                    except Exception as exc:
                        results[it[0]] = {"id": it[1], "tool": it[2], "ok": False, "error": f"{type(exc).__name__}: {exc}"}
            except TimeoutError:
                timed_out = True
                for fut, it in futs.items():
                    if not fut.done():
                        fut.cancel()
                        results[it[0]] = {
                            "id": it[1],
                            "tool": it[2],
                            "ok": False,
                            "timedOut": True,
                            "error": f"batch timeout ({timeout_sec}s)",
                        }
            try:
                for cfut in as_completed(cfuts, timeout=max(0.1, deadline - time.monotonic())):
                    ch = cfuts[cfut]
                    try:
                        for idx, res_obj in cfut.result():
                            results[idx] = res_obj
                    except Exception as exc:
                        for it in ch:
                            if results[it[0]] is None:
                                results[it[0]] = {"id": it[1], "tool": it[2], "ok": False, "error": f"{type(exc).__name__}: {exc}"}
            except TimeoutError:
                timed_out = True
                for cfut, ch in cfuts.items():
                    if not cfut.done():
                        cfut.cancel()
                        for it in ch:
                            if results[it[0]] is None:
                                results[it[0]] = {
                                    "id": it[1],
                                    "tool": it[2],
                                    "ok": False,
                                    "timedOut": True,
                                    "error": f"batch timeout ({timeout_sec}s)",
                                }
        finally:
            pool.shutdown(wait=not timed_out, cancel_futures=True)

    final_list = [r if r is not None else {"ok": False, "skipped": True} for r in results]
    succeeded = sum(1 for r in final_list if r.get("ok"))
    failed = len(final_list) - succeeded
    first_err = next((str(r.get("error") or "") for r in final_list if not r.get("ok") and r.get("error")), "")
    failed_tools = [str(r.get("tool") or "") for r in final_list if not r.get("ok") and r.get("tool")][:4]
    out_batch: dict[str, Any] = {
        "ok": True,
        "allSucceeded": failed == 0,
        "partialFailure": failed > 0 and succeeded > 0,
        "status": "ok" if failed == 0 else ("partial" if succeeded > 0 else "all_failed"),
        "total": len(final_list),
        "succeeded": succeeded,
        "failed": failed,
        "elapsedMs": round((time.perf_counter() - t_start) * 1000.0, 2),
        "results": final_list,
    }
    if failed > 0:
        out_batch["summaryError"] = f"{failed}/{len(final_list)} failed ({', '.join(failed_tools)}): {first_err[:140]}"
    return out_batch


# ── Persistent Runtime Store: Idempotency + Async Tasks & DAG ────────────────


class McpRuntimeStore:
    """SQLite WAL store for idempotency keys and resumable async tasks / DAGs."""

    def __init__(self, board_dir: Path | str) -> None:
        self.dir = Path(board_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / "mcp-runtime.db"
        self._db_lock = threading.Lock()
        self._cond = threading.Condition()
        self._inflight_idem: dict[tuple[str, str], threading.Event] = {}
        self._task_cancels: dict[str, CancelToken] = {}
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=15.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._db_lock, self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS mcp_idempotency (
                    idem_key TEXT NOT NULL,
                    scope_fp TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    status TEXT NOT NULL,
                    response_json TEXT NOT NULL DEFAULT '{}',
                    is_error INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (idem_key, scope_fp)
                );
                CREATE INDEX IF NOT EXISTS idx_mcp_idem_exp ON mcp_idempotency(expires_at);

                CREATE TABLE IF NOT EXISTS mcp_tasks (
                    task_id TEXT PRIMARY KEY,
                    parent_task_id TEXT NOT NULL DEFAULT '',
                    session_id TEXT NOT NULL DEFAULT '',
                    agent TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL DEFAULT 'operator',
                    project TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL DEFAULT 'single',
                    tool TEXT NOT NULL DEFAULT '',
                    spec_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'queued',
                    progress INTEGER NOT NULL DEFAULT 0,
                    total INTEGER NOT NULL DEFAULT 1,
                    message TEXT NOT NULL DEFAULT '',
                    checkpoint_json TEXT NOT NULL DEFAULT '{}',
                    result_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT NOT NULL DEFAULT '',
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    max_retries INTEGER NOT NULL DEFAULT 0,
                    idempotency_key TEXT NOT NULL DEFAULT '',
                    resumable INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    heartbeat_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_mcp_tasks_status ON mcp_tasks(status, updated_at DESC);
                """
            )

    def close(self) -> None:
        with self._db_lock:
            try:
                self.conn.close()
            except Exception:
                pass

    # ── Idempotency ──

    def check_or_begin_idempotency(
        self,
        key: str,
        scope_fp: str,
        tool: str,
        *,
        ttl_sec: float = 3600.0,
        wait_sec: float = 15.0,
    ) -> tuple[str, dict[str, Any] | None, bool]:
        """Return (state, cached_obj, cached_is_err).

        state is 'hit', 'miss' (caller owns execution), or 'in_progress'.
        """
        if not key:
            return "miss", None, False
        now = time.time()
        pair = (key, scope_fp)
        wait_evt: threading.Event | None = None

        with self._db_lock:
            row = self.conn.execute(
                "SELECT * FROM mcp_idempotency WHERE idem_key = ? AND scope_fp = ?",
                pair,
            ).fetchone()
            if row is not None:
                if float(row["expires_at"]) <= now:
                    with self.conn:
                        self.conn.execute("DELETE FROM mcp_idempotency WHERE idem_key = ? AND scope_fp = ?", pair)
                elif row["status"] == "done":
                    obj = _jload(row["response_json"], {})
                    if isinstance(obj, dict):
                        obj = {**obj, "idempotentReplay": True}
                    return "hit", obj, bool(row["is_error"])
                else:
                    wait_evt = self._inflight_idem.get(pair)
                    if wait_evt is None:
                        return "in_progress", None, False

            if wait_evt is None:
                evt = threading.Event()
                self._inflight_idem[pair] = evt
                with self.conn:
                    self.conn.execute(
                        "INSERT OR REPLACE INTO mcp_idempotency(idem_key, scope_fp, tool, status, response_json, is_error, created_at, expires_at) "
                        "VALUES(?, ?, ?, 'running', '{}', 0, ?, ?)",
                        (key, scope_fp, tool, now, now + ttl_sec),
                    )
                return "miss", None, False

        # Wait for in-flight leader
        wait_evt.wait(timeout=wait_sec)
        with self._db_lock:
            row = self.conn.execute(
                "SELECT * FROM mcp_idempotency WHERE idem_key = ? AND scope_fp = ?",
                pair,
            ).fetchone()
            if row is not None and row["status"] == "done":
                obj = _jload(row["response_json"], {})
                if isinstance(obj, dict):
                    obj = {**obj, "idempotentReplay": True}
                return "hit", obj, bool(row["is_error"])
        return "in_progress", None, False

    def complete_idempotency(self, key: str, scope_fp: str, obj: Any, is_error: bool) -> None:
        if not key:
            return
        pair = (key, scope_fp)
        with self._db_lock:
            with self.conn:
                self.conn.execute(
                    "UPDATE mcp_idempotency SET status = 'done', response_json = ?, is_error = ? "
                    "WHERE idem_key = ? AND scope_fp = ?",
                    (_jdump(obj), 1 if is_error else 0, key, scope_fp),
                )
            evt = self._inflight_idem.pop(pair, None)
            if evt is not None:
                evt.set()

    def abort_idempotency(self, key: str, scope_fp: str) -> None:
        if not key:
            return
        pair = (key, scope_fp)
        with self._db_lock:
            with self.conn:
                self.conn.execute("DELETE FROM mcp_idempotency WHERE idem_key = ? AND scope_fp = ?", pair)
            evt = self._inflight_idem.pop(pair, None)
            if evt is not None:
                evt.set()

    # ── Async Tasks & DAG ──

    @staticmethod
    def _row_to_task(row: sqlite3.Row, *, include_result: bool = True) -> dict[str, Any]:
        item: dict[str, Any] = {
            "taskId": row["task_id"],
            "parentTaskId": row["parent_task_id"],
            "kind": row["kind"],
            "tool": row["tool"],
            "agent": row["agent"],
            "project": row["project"],
            "status": row["status"],
            "progress": int(row["progress"]),
            "total": int(row["total"]),
            "message": row["message"],
            "retryCount": int(row["retry_count"]),
            "maxRetries": int(row["max_retries"]),
            "resumable": bool(row["resumable"]),
            "error": row["error"],
            "createdAt": float(row["created_at"]),
            "updatedAt": float(row["updated_at"]),
        }
        cp = _jload(row["checkpoint_json"], {})
        if cp:
            item["checkpoint"] = cp
        if include_result:
            res = _jload(row["result_json"], None)
            if res is not None:
                item["result"] = res
        return item

    def create_task(
        self,
        *,
        kind: str,
        tool: str,
        spec: dict[str, Any],
        total: int,
        ctx,
        max_retries: int = 0,
        idempotency_key: str = "",
        resumable: bool = True,
    ) -> dict[str, Any]:
        tid = f"mcpt_{int(time.time() * 1000)}_{secrets.token_hex(4)}"
        now = time.time()
        sid = ctx.session.id[:12] if getattr(ctx, "session", None) is not None else ""
        with self._db_lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO mcp_tasks(
                    task_id, parent_task_id, session_id, agent, role, project, kind, tool,
                    spec_json, status, progress, total, message, checkpoint_json, result_json,
                    error, retry_count, max_retries, idempotency_key, resumable,
                    created_at, updated_at, heartbeat_at
                ) VALUES(?, '', ?, ?, ?, ?, ?, ?, ?, 'queued', 0, ?, 'queued', '{}', '{}', '', 0, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid, sid, str(getattr(ctx, "agent", "") or ""), str(getattr(ctx, "role", "operator") or "operator"),
                    str(getattr(ctx, "project", "") or ""), kind, tool, _jdump(spec), max(1, int(total)),
                    max(0, int(max_retries)), str(idempotency_key or ""), 1 if resumable else 0,
                    now, now, now,
                ),
            )
            row = self.conn.execute("SELECT * FROM mcp_tasks WHERE task_id = ?", (tid,)).fetchone()
        return self._row_to_task(row)

    def get_task(self, task_id: str, *, include_result: bool = True) -> dict[str, Any] | None:
        with self._db_lock:
            row = self.conn.execute("SELECT * FROM mcp_tasks WHERE task_id = ?", (task_id,)).fetchone()
        return self._row_to_task(row, include_result=include_result) if row is not None else None

    def get_task_spec(self, task_id: str) -> dict[str, Any] | None:
        with self._db_lock:
            row = self.conn.execute("SELECT * FROM mcp_tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            return None
        return {
            "row": self._row_to_task(row),
            "spec": _jload(row["spec_json"], {}),
            "checkpoint": _jload(row["checkpoint_json"], {}),
        }

    def list_tasks(self, *, status: str = "", limit: int = 30) -> list[dict[str, Any]]:
        lim = max(1, min(int(limit or 30), 100))
        with self._db_lock:
            if status:
                rows = self.conn.execute(
                    "SELECT * FROM mcp_tasks WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                    (status, lim),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM mcp_tasks ORDER BY updated_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        return [self._row_to_task(r, include_result=False) for r in rows]

    def update_task(
        self,
        task_id: str,
        *,
        status: str | None = None,
        progress: int | None = None,
        message: str | None = None,
        checkpoint: dict[str, Any] | None = None,
        result: Any = None,
        error: str | None = None,
        retry_count: int | None = None,
    ) -> None:
        fields: list[str] = ["updated_at = ?", "heartbeat_at = ?"]
        now = time.time()
        vals: list[Any] = [now, now]
        if status is not None:
            fields.append("status = ?")
            vals.append(status)
        if progress is not None:
            fields.append("progress = ?")
            vals.append(int(progress))
        if message is not None:
            fields.append("message = ?")
            vals.append(str(message)[:400])
        if checkpoint is not None:
            fields.append("checkpoint_json = ?")
            vals.append(_jdump(checkpoint))
        if result is not None:
            fields.append("result_json = ?")
            vals.append(_jdump(result))
        if error is not None:
            fields.append("error = ?")
            vals.append(str(error)[:1000])
        if retry_count is not None:
            fields.append("retry_count = ?")
            vals.append(int(retry_count))
        vals.append(task_id)
        with self._db_lock, self.conn:
            self.conn.execute(f"UPDATE mcp_tasks SET {', '.join(fields)} WHERE task_id = ?", vals)
        with self._cond:
            self._cond.notify_all()

    def wait_tasks(self, task_ids: list[str], *, wait_all: bool = True, timeout_sec: float = 30.0) -> list[dict[str, Any]]:
        terminal = {"completed", "failed", "cancelled", "interrupted"}
        deadline = time.monotonic() + max(0.2, min(float(timeout_sec), 60.0))
        with self._cond:
            while True:
                snaps = [self.get_task(tid) for tid in task_ids]
                valid = [s for s in snaps if s is not None]
                done_flags = [s["status"] in terminal for s in valid]
                if not valid or (all(done_flags) if wait_all else any(done_flags)):
                    return valid
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return valid
                self._cond.wait(timeout=min(rem, 1.0))

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        tok = self._task_cancels.get(task_id)
        if tok is not None:
            tok.cancel()
        cur = self.get_task(task_id, include_result=False)
        if cur is None:
            return {"ok": False, "error": f"未找到任务: {task_id}"}
        if cur["status"] in ("completed", "failed", "cancelled"):
            return {"ok": True, "task": cur, "alreadyTerminal": True}
        self.update_task(task_id, status="cancelled", message="cancelled by request")
        return {"ok": True, "task": self.get_task(task_id, include_result=False)}

    def cleanup_tasks(self, *, max_age_sec: float = 3600.0) -> int:
        cutoff = time.time() - max(60.0, float(max_age_sec))
        with self._db_lock, self.conn:
            cur = self.conn.execute(
                "DELETE FROM mcp_tasks WHERE status IN ('completed', 'failed', 'cancelled') AND updated_at < ?",
                (cutoff,),
            )
            self.conn.execute("DELETE FROM mcp_idempotency WHERE expires_at < ?", (time.time(),))
            return int(cur.rowcount or 0)

    def mark_orphaned_interrupted(self) -> dict[str, Any]:
        now = time.time()
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT task_id, kind, progress, total FROM mcp_tasks WHERE status IN ('queued', 'running')"
            ).fetchall()
            ids = [str(r["task_id"]) for r in rows]
            if ids:
                with self.conn:
                    self.conn.execute(
                        "UPDATE mcp_tasks SET status = 'interrupted', message = 'gateway restarted; ready to resume', updated_at = ? "
                        "WHERE status IN ('queued', 'running')",
                        (now,),
                    )
        return {"interruptedCount": len(ids), "taskIds": ids}

    def summary(self) -> dict[str, Any]:
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM mcp_tasks GROUP BY status"
            ).fetchall()
        counts = {str(r["status"]): int(r["cnt"]) for r in rows}
        return {
            "counts": counts,
            "resumableInterrupted": counts.get("interrupted", 0),
            "activeRunning": counts.get("queued", 0) + counts.get("running", 0),
        }


_RUNTIME_STORES_LOCK = threading.Lock()
_RUNTIME_STORES: dict[str, McpRuntimeStore] = {}


def get_runtime_store(board: Any) -> McpRuntimeStore | None:
    if board is None or not getattr(board, "dir", None):
        return None
    key = str(Path(board.dir).resolve())
    with _RUNTIME_STORES_LOCK:
        st = _RUNTIME_STORES.get(key)
        if st is None:
            st = McpRuntimeStore(board.dir)
            _RUNTIME_STORES[key] = st
        return st


def close_all_stores() -> None:
    with _RUNTIME_STORES_LOCK:
        stores = list(_RUNTIME_STORES.values())
        _RUNTIME_STORES.clear()
    for st in stores:
        st.close()


# ── Topological DAG Validator & Background Task Runner ───────────────────────


def _validate_dag_nodes(nodes: Any) -> tuple[list[dict[str, Any]], str]:
    if not isinstance(nodes, list) or not nodes or len(nodes) > 32:
        return [], "nodes 必须为 1..32 项数组"
    seen: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for idx, raw in enumerate(nodes):
        if not isinstance(raw, dict):
            return [], f"第 {idx + 1} 个节点必须是对象"
        nid = str(raw.get("id") or f"n{idx + 1}").strip()
        if not nid or nid in seen:
            return [], f"节点 id 重复或为空: {nid}"
        seen.add(nid)
        tname = str(raw.get("tool") or "").strip()
        if not tname or tname in ("mcp_task", "mcp_batch"):
            return [], f"节点 {nid} 的 tool 无效或不允许嵌套: {tname}"
        targs = raw.get("arguments") if raw.get("arguments") is not None else {}
        if not isinstance(targs, dict):
            return [], f"节点 {nid} 的 arguments 必须是对象"
        deps = [str(d).strip() for d in (raw.get("dependsOn") or []) if str(d).strip()]
        cleaned.append({
            "id": nid,
            "tool": tname,
            "arguments": targs,
            "dependsOn": deps,
            "maxRetries": max(0, min(int(raw.get("maxRetries") or 0), 3)),
            "continueOnError": bool(raw.get("continueOnError", False)),
        })

    # Cycle detection (Kahn's algorithm)
    indeg = {n["id"]: 0 for n in cleaned}
    adj: dict[str, list[str]] = {n["id"]: [] for n in cleaned}
    for n in cleaned:
        for d in n["dependsOn"]:
            if d not in seen:
                return [], f"节点 {n['id']} 依赖未知节点: {d}"
            indeg[n["id"]] += 1
            adj[d].append(n["id"])
    q = deque([k for k, v in indeg.items() if v == 0])
    visited = 0
    while q:
        cur = q.popleft()
        visited += 1
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                q.append(nxt)
    if visited != len(cleaned):
        return [], "DAG 存在循环依赖"
    return cleaned, ""


def _spawn_single_task(store: McpRuntimeStore, task_id: str, spec: dict[str, Any], ctx) -> None:
    from . import mcp_catalog, mcp_http

    tok = CancelToken(session_id="", request_id=task_id)
    store._task_cancels[task_id] = tok

    def _run() -> None:
        try:
            store.update_task(task_id, status="running", progress=0, message="running")
            tname = str(spec["tool"])
            targs = dict(spec.get("arguments") or {})
            tool = mcp_catalog.TOOLS_BY_NAME.get(tname)
            if tool is None:
                store.update_task(task_id, status="failed", error=f"Unknown tool: {tname}")
                return
            max_retries = max(0, int(spec.get("maxRetries") or 0))
            backoff_ms = max(50, min(int(spec.get("retryBackoffMs") or 200), 5000))
            last_obj: Any = {}
            for attempt in range(max_retries + 1):
                if tok.event.is_set():
                    store.update_task(task_id, status="cancelled", message="cancelled")
                    return
                sub_ctx = _make_sub_ctx(ctx)
                sub_ctx.cancel_event = tok.event
                sub_ctx.cancel_token = tok
                last_obj, is_err = mcp_http._execute_counted_tool(tool, targs, sub_ctx)
                if not is_err:
                    store.update_task(
                        task_id, status="completed", progress=1, message="completed",
                        result=last_obj, retry_count=attempt,
                    )
                    if getattr(ctx, "session", None) is not None:
                        ctx.notify("notifications/progress", {"progressToken": task_id, "progress": 1, "total": 1})
                    return
                if attempt < max_retries:
                    store.update_task(task_id, retry_count=attempt + 1, message=f"retrying ({attempt + 1}/{max_retries})")
                    tok.event.wait(timeout=(backoff_ms * (2 ** attempt)) / 1000.0)
            err_msg = str(last_obj.get("error") if isinstance(last_obj, dict) else "tool failed")
            store.update_task(task_id, status="failed", error=err_msg, result=last_obj, retry_count=max_retries)
        except Exception as exc:
            store.update_task(task_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            store._task_cancels.pop(task_id, None)

    _SHARED_POOL.submit(_run)


def _spawn_dag_task(
    store: McpRuntimeStore,
    task_id: str,
    spec: dict[str, Any],
    ctx,
    *,
    initial_checkpoint: dict[str, Any] | None = None,
) -> None:
    from . import mcp_catalog, mcp_http

    tok = CancelToken(session_id="", request_id=task_id)
    store._task_cancels[task_id] = tok
    nodes: list[dict[str, Any]] = list(spec.get("nodes") or [])
    max_conc = max(1, min(int(spec.get("maxConcurrency") or 6), 16))
    cp_lock = threading.Lock()
    checkpoint = dict(initial_checkpoint or {})
    completed_nodes: dict[str, Any] = dict(checkpoint.get("completedNodes") or {})
    failed_nodes: dict[str, Any] = {}

    def _run_dag() -> None:
        try:
            store.update_task(
                task_id, status="running", progress=len(completed_nodes),
                message=f"running ({len(completed_nodes)}/{len(nodes)})",
                checkpoint={"completedNodes": completed_nodes, "failedNodes": failed_nodes},
            )
            pending = {n["id"]: n for n in nodes if n["id"] not in completed_nodes}

            def _exec_node(node: dict[str, Any]) -> tuple[str, bool, Any]:
                nid = node["id"]
                tname = node["tool"]
                tool = mcp_catalog.TOOLS_BY_NAME.get(tname)
                if tool is None:
                    return nid, False, {"ok": False, "error": f"Unknown tool: {tname}"}
                last_obj: Any = {}
                for att in range(node["maxRetries"] + 1):
                    if tok.event.is_set():
                        return nid, False, {"ok": False, "error": "cancelled"}
                    sub_ctx = _make_sub_ctx(ctx)
                    sub_ctx.cancel_event = tok.event
                    sub_ctx.cancel_token = tok
                    last_obj, is_err = mcp_http._execute_counted_tool(tool, dict(node["arguments"]), sub_ctx)
                    if not is_err:
                        return nid, True, last_obj
                    if att < node["maxRetries"]:
                        tok.event.wait(timeout=0.15 * (2 ** att))
                return nid, False, last_obj

            with ThreadPoolExecutor(max_workers=min(max_conc, max(1, len(pending)))) as pool:
                running: dict[Any, dict[str, Any]] = {}
                abort_dag = False
                while pending or running:
                    if tok.event.is_set():
                        store.update_task(
                            task_id, status="cancelled", progress=len(completed_nodes),
                            message="cancelled",
                            checkpoint={"completedNodes": completed_nodes, "failedNodes": failed_nodes},
                        )
                        return
                    if not abort_dag:
                        ready = [
                            n for n in list(pending.values())
                            if all(d in completed_nodes for d in n["dependsOn"])
                        ]
                        for n in ready:
                            if len(running) >= max_conc:
                                break
                            pending.pop(n["id"], None)
                            fut = pool.submit(_exec_node, n)
                            running[fut] = n
                    if not running:
                        break
                    done_futs = []
                    for fut in as_completed(list(running.keys()), timeout=1.0):
                        done_futs.append(fut)
                        break
                    for fut in done_futs:
                        node = running.pop(fut)
                        nid, ok_flag, obj = fut.result()
                        with cp_lock:
                            if ok_flag:
                                completed_nodes[nid] = obj
                            else:
                                failed_nodes[nid] = obj
                                if not node.get("continueOnError"):
                                    abort_dag = True
                            cp_snap = {
                                "completedNodes": dict(completed_nodes),
                                "failedNodes": dict(failed_nodes),
                            }
                        store.update_task(
                            task_id,
                            progress=len(completed_nodes),
                            message=f"{nid} {'ok' if ok_flag else 'failed'} ({len(completed_nodes)}/{len(nodes)})",
                            checkpoint=cp_snap,
                        )
                        if getattr(ctx, "session", None) is not None:
                            ctx.notify("notifications/progress", {
                                "progressToken": task_id,
                                "progress": len(completed_nodes),
                                "total": len(nodes),
                            })
                    if abort_dag and not running:
                        break

            if failed_nodes and (abort_dag or len(completed_nodes) + len(failed_nodes) < len(nodes)):
                store.update_task(
                    task_id, status="failed", progress=len(completed_nodes),
                    error=f"DAG 节点失败: {', '.join(failed_nodes.keys())}",
                    checkpoint={"completedNodes": completed_nodes, "failedNodes": failed_nodes},
                    result={"completedNodes": completed_nodes, "failedNodes": failed_nodes},
                )
            else:
                store.update_task(
                    task_id, status="completed", progress=len(completed_nodes),
                    message="dag completed",
                    checkpoint={"completedNodes": completed_nodes, "failedNodes": failed_nodes},
                    result={"completedNodes": completed_nodes, "failedNodes": failed_nodes},
                )
        except Exception as exc:
            store.update_task(task_id, status="failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            store._task_cancels.pop(task_id, None)

    _SHARED_POOL.submit(_run_dag)


def exec_mcp_task(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Manage persistent async MCP tasks and multi-step DAGs with resume & wait."""
    from . import mcp_catalog, mcp_http

    store = get_runtime_store(getattr(ctx, "board", None))
    if store is None:
        return {"ok": False, "error": "mcp_task 需要活跃的 Gateway Board 状态目录"}

    action = str(args.get("action") or "").strip().lower()
    if action not in ("submit", "submit_dag", "status", "list", "result", "wait", "cancel", "resume", "retry", "cleanup"):
        return {"ok": False, "error": f"不支持的 mcp_task 动作: {action}"}

    visible_names = mcp_http._cached_visible_names(ctx.role, ctx.toolsets, ctx.readonly)

    if action == "submit":
        tname = str(args.get("tool") or "").strip()
        targs = args.get("arguments") if args.get("arguments") is not None else {}
        if not tname or tname in ("mcp_task", "mcp_batch"):
            return {"ok": False, "error": f"无效后台工具: {tname}"}
        tool = mcp_catalog.TOOLS_BY_NAME.get(tname)
        if tool is None or tname not in visible_names:
            return {"ok": False, "error": f"工具不可用或无权限: {tname}"}
        schema_err = mcp_catalog.validate_schema(targs if isinstance(targs, dict) else {}, tool.schema)
        if schema_err:
            return {"ok": False, "error": f"参数校验失败: {schema_err}"}
        spec = {
            "tool": tname,
            "arguments": targs,
            "maxRetries": max(0, min(int(args.get("maxRetries") or 0), 3)),
            "retryBackoffMs": max(50, min(int(args.get("retryBackoffMs") or 200), 5000)),
        }
        task = store.create_task(
            kind="single", tool=tname, spec=spec, total=1, ctx=ctx,
            max_retries=spec["maxRetries"],
            idempotency_key=str(args.get("idempotencyKey") or ""),
            resumable=bool(args.get("resumable", True)),
        )
        _spawn_single_task(store, task["taskId"], spec, ctx)
        return {"ok": True, "task": task}

    if action == "submit_dag":
        nodes, dag_err = _validate_dag_nodes(args.get("nodes"))
        if dag_err:
            return {"ok": False, "error": dag_err}
        for n in nodes:
            tool = mcp_catalog.TOOLS_BY_NAME.get(n["tool"])
            if tool is None or n["tool"] not in visible_names:
                return {"ok": False, "error": f"节点 {n['id']} 工具不可用或无权限: {n['tool']}"}
            serr = mcp_catalog.validate_schema(n["arguments"], tool.schema)
            if serr:
                return {"ok": False, "error": f"节点 {n['id']} 参数无效: {serr}"}
        spec = {
            "nodes": nodes,
            "maxConcurrency": max(1, min(int(args.get("maxConcurrency") or 6), 16)),
        }
        task = store.create_task(
            kind="dag", tool="dag", spec=spec, total=len(nodes), ctx=ctx,
            idempotency_key=str(args.get("idempotencyKey") or ""),
            resumable=True,
        )
        _spawn_dag_task(store, task["taskId"], spec, ctx)
        return {"ok": True, "task": task}

    if action == "list":
        tasks = store.list_tasks(status=str(args.get("status") or "").strip().lower(), limit=int(args.get("limit") or 30))
        return {"ok": True, "count": len(tasks), "tasks": tasks}

    if action == "cleanup":
        removed = store.cleanup_tasks(max_age_sec=float(args.get("maxAgeSec") or 3600.0))
        return {"ok": True, "removed": removed}

    if action == "wait":
        tids = [str(x).strip() for x in (args.get("taskIds") or []) if str(x).strip()]
        single_tid = str(args.get("taskId") or "").strip()
        if single_tid and single_tid not in tids:
            tids.insert(0, single_tid)
        if not tids:
            return {"ok": False, "error": "wait 需要 taskId 或 taskIds"}
        snaps = store.wait_tasks(tids, wait_all=bool(args.get("waitAll", True)), timeout_sec=float(args.get("timeoutSec") or 30.0))
        return {"ok": True, "tasks": snaps}

    tid = str(args.get("taskId") or "").strip()
    if not tid:
        return {"ok": False, "error": f"{action} 需要提供 taskId"}

    if action in ("status", "result"):
        t = store.get_task(tid, include_result=(action == "result"))
        if t is None:
            return {"ok": False, "error": f"未找到任务: {tid}"}
        return {"ok": True, "task": t}

    if action == "cancel":
        return store.cancel_task(tid)

    # resume / retry
    data = store.get_task_spec(tid)
    if data is None:
        return {"ok": False, "error": f"未找到任务: {tid}"}
    row = data["row"]
    if row["status"] in ("queued", "running"):
        return {"ok": False, "error": f"任务 {tid} 仍在运行中，无需恢复"}
    if row["status"] == "completed":
        return {"ok": True, "task": row, "alreadyCompleted": True}

    if row["kind"] == "dag":
        _spawn_dag_task(store, tid, data["spec"], ctx, initial_checkpoint=data["checkpoint"])
    else:
        _spawn_single_task(store, tid, data["spec"], ctx)
    return {"ok": True, "resumed": True, "task": store.get_task(tid, include_result=False)}


# ── Boot Reconciliation & Manifest ───────────────────────────────────────────


def reconcile_on_boot(board: Any) -> dict[str, Any]:
    """Reconcile interrupted MCP tasks, incomplete WAL transactions, and stale streams on boot."""
    from . import mcp_fs_io

    res: dict[str, Any] = {
        "tasks": {"interruptedCount": 0, "taskIds": []},
        "transactions": {"rolledBack": 0, "txIds": []},
        "streams": {"cleaned": 0},
    }
    store = get_runtime_store(board)
    if store is not None:
        try:
            res["tasks"] = store.mark_orphaned_interrupted()
        except Exception:
            pass
    try:
        res["transactions"] = mcp_fs_io.recover_incomplete_transactions(board)
    except Exception:
        pass
    try:
        res["streams"] = mcp_fs_io.reconcile_stale_streams(board)
    except Exception:
        pass
    return res


def get_recovery_summary(board_dir: Path | str | None) -> dict[str, Any]:
    if not board_dir:
        return {}
    p = Path(board_dir)
    key = str(p.resolve())
    with _RUNTIME_STORES_LOCK:
        st = _RUNTIME_STORES.get(key)
    out: dict[str, Any] = {}
    if st is not None:
        out["tasks"] = st.summary()
    jdir = p / "mcp-tx-journal"
    if jdir.is_dir():
        out["txJournalFiles"] = len(list(jdir.glob("tx_*.json")))
    sdir = p / "mcp-streams"
    if sdir.is_dir():
        out["activeStreams"] = len(list(sdir.glob("up_*.meta.json")))
    return out


def _get_session_store_const(name: str, default: int) -> int:
    try:
        from . import mcp_session_store
        return int(getattr(mcp_session_store, name, default))
    except Exception:
        return default


def build_manifest_payload(
    *,
    version: str,
    supported_protocols: tuple[str, ...],
    max_body_bytes: int,
    max_batch_items: int,
    max_sessions: int,
    session_ttl_sec: float,
    max_sse_clients: int,
) -> dict[str, Any]:
    from . import mcp_catalog, mcp_guide

    return {
        "name": "AllHarness Gateway",
        "version": version,
        "protocolVersions": list(supported_protocols),
        "transports": {
            "streamableHttp": "/_board/mcp",
            "legacySse": "/_board/mcp/sse",
            "legacyMessages": "/_board/mcp/messages",
            "binaryIoRead": "/_board/mcp/io/read",
            "binaryIoWrite": "/_board/mcp/io/write",
            "stdioProxy": "tools/agent_board/mcp_stdio_proxy.py",
        },
        "auth": {"type": "bearer"},
        "toolsets": list(mcp_catalog.ALL_TOOLSETS),
        "presets": {
            "full": list(mcp_catalog.ALL_TOOLSETS),
            "dev": list(mcp_catalog.DEV_TOOLSETS),
            "lite": list(mcp_catalog.LITE_TOOLSETS),
        },
        "capabilities": {
            "tools": {"listChanged": True},
            "resources": {"subscribe": True, "listChanged": False},
            "prompts": {"listChanged": False},
            "logging": {},
            "completions": {},
            "experimental": {
                "batch": {"maxCalls": 32, "conflictAware": True},
                "tasks": {"dag": True, "maxNodes": 32, "resumable": True},
                "streamingIo": {"maxBytes": 268435456, "httpRange": True, "resumable": True},
                "cancellation": {"inFlight": True},
                "idempotency": {"header": "X-Idempotency-Key", "persistent": True},
                "autoRebase": {"threeWayNonOverlapping": True},
            },
        },
        "oauthDiscovery": {
            "protectedResource": "/.well-known/oauth-protected-resource",
            "authorizationServer": "/.well-known/oauth-authorization-server",
        },
        "guide": {
            "tool": "gateway_guide",
            "resource": "allharness://guide/playbook",
            "topics": list(mcp_guide.PLAYBOOK_TOPICS),
        },
        "limits": {
            "maxBodyBytes": max_body_bytes,
            "maxBatchItems": max_batch_items,
            "maxSessions": max_sessions,
            "sessionTtlSec": session_ttl_sec,
            "maxSseClients": max_sse_clients,
        },
        "session": {
            "ttlSec": int(session_ttl_sec),
            "remoteIdleGraceSec": int(_get_session_store_const("REMOTE_SESSION_IDLE_GRACE_SEC", 900)),
            "sseKeepaliveSec": int(_get_session_store_const("SSE_KEEPALIVE_SEC", 10)),
        },
    }


class SlidingRateLimiter:
    """Thread-safe 60s sliding-window rate limiter with bounded key table."""

    def __init__(self, max_keys: int = 2048):
        self._lock = threading.Lock()
        self._max_keys = max_keys
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str, limit_per_min: int) -> tuple[bool, int]:
        if limit_per_min <= 0:
            return True, 0
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            if len(self._buckets) >= self._max_keys and key not in self._buckets:
                stale = [k for k, q in self._buckets.items() if not q or q[-1] < cutoff]
                for k in stale:
                    self._buckets.pop(k, None)
                if len(self._buckets) >= self._max_keys:
                    oldest_k = min(self._buckets.items(), key=lambda it: it[1][-1] if it[1] else 0.0)[0]
                    self._buckets.pop(oldest_k, None)
            q = self._buckets.get(key)
            if q is None:
                q = deque()
                self._buckets[key] = q
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit_per_min:
                retry_after = max(1, int(60.0 - (now - q[0])) + 1)
                return False, retry_after
            q.append(now)
            return True, 0


def build_admin_status(headers, is_local: bool, board) -> tuple[int, dict[str, str], bytes]:
    """Build `/_board/mcp/admin/status` payload."""
    from . import api as board_api
    from . import gui_client_bridge, mcp_catalog, mcp_federation, mcp_fs, mcp_guide, mcp_http, mcp_oauth, mcp_settings, mcp_tokens

    auth = board_api.auth_context(headers, is_local, False, board=board)
    role = str((auth or {}).get("role") or "")
    if role not in ("operator", "viewer"):
        return mcp_http._json_response(403, {"ok": False, "error": "需要看板 operator 或 viewer 凭证"})

    now = time.time()
    is_local_op = is_local and role == "operator"
    with mcp_http._SESSIONS_LOCK:
        mcp_http._evict_sessions_locked(now)
        sessions_list = []
        for s in sorted(mcp_http._SESSIONS.values(), key=lambda x: x.last_seen, reverse=True):
            row: dict[str, Any] = {
                "id": s.id[:8],
                "client": s.client_name,
                "clientVersion": s.client_version,
                "version": s.version,
                "role": s.role,
                "agent": s.agent,
                "toolsets": sorted(s.toolsets),
                "readonly": s.readonly,
                "subscriptions": len(s.subscriptions),
                "clientIp": s.client_ip,
                "ready": s.ready,
                "created": time.strftime("%H:%M:%S", time.localtime(s.created)),
                "lastSeen": time.strftime("%H:%M:%S", time.localtime(s.last_seen)),
                "calls": s.calls,
            }
            if is_local_op:
                row["fullId"] = s.id
            sessions_list.append(row)

    with mcp_http._METRICS_LOCK:
        by_tool = {}
        for k, v in mcp_http._METRICS_BY_TOOL.items():
            calls = v["calls"]
            durs = sorted(v.get("durations") or ())
            p95 = durs[min(len(durs) - 1, int(0.95 * (len(durs) - 1)))] if durs else 0.0
            by_tool[k] = {
                "calls": calls,
                "errors": v["errors"],
                "avgMs": round(v["totalMs"] / calls, 2) if calls else 0.0,
                "p95Ms": round(p95, 2),
                "maxMs": round(v["maxMs"], 2),
            }
        with mcp_http._SSE_LOCK:
            active_sse = mcp_http._ACTIVE_SSE
        metrics_data = {
            "totalCalls": mcp_http._METRICS_TOTAL,
            "errors": mcp_http._METRICS_ERRORS,
            "rateLimited": mcp_http._METRICS_RATE_LIMITED,
            "activeSse": active_sse,
            "byProtocol": dict(mcp_http._METRICS_BY_PROTOCOL),
            "byTool": by_tool,
        }
        recent_list = list(mcp_http._RECENT_CALLS)[:50]

    tools_meta = [
        {
            "name": t.name,
            "title": t.title,
            "toolset": t.toolset,
            "description": t.description,
            "inputSchema": t.schema,
            "readOnly": bool(t.annotations.get("readOnlyHint")),
            "destructive": bool(t.annotations.get("destructiveHint")),
            "idempotent": bool(t.annotations.get("idempotentHint")),
            "openWorld": bool(t.annotations.get("openWorldHint")),
            "roles": sorted(t.roles),
        }
        for t in mcp_catalog.TOOLS
    ]

    settings = mcp_http._load_settings(board)
    fed_summary = mcp_federation.summary(board)
    fed_snap = mcp_federation.get_hub(board).get_snapshot() if board is not None else None
    if fed_snap and fed_snap.tools:
        for sp in fed_snap.tools:
            tools_meta.append({
                "name": sp.name,
                "title": sp.title,
                "toolset": "federation",
                "description": sp.description,
                "inputSchema": sp.input_schema,
                "readOnly": sp.read_only,
                "destructive": bool(sp.annotations.get("destructiveHint")),
                "idempotent": bool(sp.annotations.get("idempotentHint")),
                "openWorld": bool(sp.annotations.get("openWorldHint", True)),
                "roles": ["operator", "viewer"] if sp.read_only else ["operator"],
                "federated": True,
                "kind": sp.kind,
                "serverId": sp.server_id,
                "serverName": sp.server_name,
                "alias": sp.alias,
            })
    fed_resources = mcp_federation.list_federated_resources(board, is_local=is_local, settings=settings)
    fed_prompts = mcp_federation.list_federated_prompts(board, is_local=is_local, settings=settings)
    payload: dict[str, Any] = {
        "ok": True,
        "role": role,
        "isLocal": is_local,
        "enabled": bool(settings.get("enabled", True)),
        "protocolVersions": list(mcp_http.SUPPORTED_PROTOCOLS),
        "toolsets": list(mcp_catalog.ALL_TOOLSETS),
        "endpoints": mcp_http._manifest_payload()["transports"],
        "sessions": sessions_list,
        "metrics": metrics_data,
        "recent": recent_list,
        "tools": tools_meta,
        "resources": mcp_catalog.list_resources(role) + fed_resources,
        "resourceTemplates": mcp_catalog.list_resource_templates(role),
        "prompts": mcp_catalog.list_prompts(role) + fed_prompts,
        "resourcesCount": len(mcp_catalog.RESOURCES) + len(mcp_catalog.RESOURCE_TEMPLATES) + len(fed_resources),
        "promptsCount": len(mcp_catalog.PROMPTS) + len(fed_prompts),
        "federation": fed_summary,
        "security": {
            "remoteWriteActive": bool(settings.get("allowRemote") and settings.get("allowRemoteWrite")),
            "rateLimitRpm": int(settings.get("rateLimitRpm", 1200) or 0),
            "authFailLimitPerMin": int(settings.get("authFailLimitPerMin", 30) or 0),
            "protectedPaths": [".keys", "secrets.local.env", ".git", "frontend/dist", "backups"],
        },
    }
    if is_local and role == "operator":
        try:
            payload["tokens"] = mcp_tokens.get_store(board).list()
        except Exception:
            payload["tokens"] = []
        payload["settings"] = settings
        try:
            st = mcp_settings.get_store(board)
            proj_rows = []
            for p in mcp_fs._list_registered_projects(board):
                pol = st.project_policy(p["key"])
                proj_rows.append({
                    "key": p["key"],
                    "name": p["name"],
                    "root": p["root"],
                    "enabled": bool(pol.get("enabled", True)),
                    "writable": bool(pol.get("writable", False)),
                    "updatedAt": str(pol.get("updatedAt") or ""),
                })
            payload["projects"] = proj_rows
            payload["audit"] = st.list_audit(20)
            payload["auditTotal"] = st.audit_total()
            payload["oauth"] = mcp_oauth.get_store(board).credentials()
        except Exception:
            payload["projects"] = []
            payload["audit"] = []
            payload["auditTotal"] = 0
            payload["oauth"] = {}
        try:
            port = getattr(board, "port", 8790) or 8790
            payload["guiClients"] = gui_client_bridge.list_gui_clients_overview(
                board,
                gateway_url=f"http://127.0.0.1:{port}/_board/mcp",
            )
        except Exception:
            payload["guiClients"] = []
        payload["repoRoot"] = str(Path(getattr(board, "repo_root", ".")).resolve())
        try:
            payload["instructionsPreview"] = mcp_guide.build_preview(board, settings)
        except Exception:
            pass
    return mcp_http._json_response(200, payload, accept_encoding=mcp_http._header(headers, "Accept-Encoding"))
