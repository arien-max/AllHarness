"""AllHarness MCP Gateway Federation Hub, Local Agent Exposure & Self-Healing Watchdog.

Aggregates local/external MCP servers (stdio / Streamable HTTP / SSE / WS) and
integrated local AI agents (Claude Code, Codex, Gemini, Devin, OpenCode, etc.)
behind AllHarness Gateway's unified `/_board/mcp` endpoint with:
- Lock-free immutable CatalogSnapshot routing
- Deterministic collision-free namespacing (`mcp_<alias>__<tool>`, `agent_<alias>__ask`)
- Per-server & per-agent RBAC, remote isolation, and read-only enforcement
- Proactive background warm-up, health-check & circuit-breaker recovery watchdog
- Native multimodal MCP content passthrough & step-by-step audit telemetry
"""
from __future__ import annotations

import atexit
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import quote

from . import mcp_audit, mcp_runtime, mcp_settings, mcp_upstream_pool, notices_store, security

_CLEAN_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_ALIAS_RE = re.compile(r"[^a-z0-9_]+")
_MAX_TOOL_NAME_LEN = 64


def _make_alias(raw_alias: str, fallback_id: str) -> str:
    base = str(raw_alias or fallback_id or "mcp").strip().lower().replace("-", "_")
    base = _ALIAS_RE.sub("_", base).strip("_")
    if not base:
        base = "mcp"
    return base[:24]


def make_federated_tool_name(alias: str, raw_tool: str, taken: set[str]) -> str:
    clean_tool = _CLEAN_NAME_RE.sub("_", str(raw_tool or "tool")).strip("_") or "tool"
    prefix = f"mcp_{alias}__"
    candidate = f"{prefix}{clean_tool}"
    if len(candidate) > _MAX_TOOL_NAME_LEN:
        digest = hashlib.sha1(f"{alias}:{raw_tool}".encode("utf-8")).hexdigest()[:6]
        keep = max(4, _MAX_TOOL_NAME_LEN - len(prefix) - 7)
        candidate = f"{prefix}{clean_tool[:keep]}_{digest}"
    if candidate not in taken:
        return candidate
    idx = 2
    while True:
        suffix = f"_{idx}"
        cand2 = f"{candidate[:_MAX_TOOL_NAME_LEN - len(suffix)]}{suffix}"
        if cand2 not in taken:
            return cand2
        idx += 1


def make_federated_prompt_name(alias: str, raw_prompt: str, taken: set[str]) -> str:
    clean = _CLEAN_NAME_RE.sub("_", str(raw_prompt or "prompt")).strip("_") or "prompt"
    candidate = f"mcp_{alias}__{clean}"[:_MAX_TOOL_NAME_LEN]
    if candidate not in taken:
        return candidate
    idx = 2
    while True:
        cand2 = f"{candidate[:_MAX_TOOL_NAME_LEN - 3]}_{idx}"
        if cand2 not in taken:
            return cand2
        idx += 1


def make_federated_resource_uri(alias: str, upstream_uri: str) -> str:
    encoded = quote(str(upstream_uri or ""), safe="/:@!$&'()*+,;=-._~")
    return f"mcp://{alias}/{encoded.lstrip('/')}"


def make_agent_tool_name(alias: str, taken: set[str]) -> str:
    candidate = f"agent_{alias}__ask"[:_MAX_TOOL_NAME_LEN]
    if candidate not in taken:
        return candidate
    idx = 2
    while True:
        cand2 = f"agent_{alias}_{idx}__ask"[:_MAX_TOOL_NAME_LEN]
        if cand2 not in taken:
            return cand2
        idx += 1


def _board_key(board: Any) -> str:
    bdir = getattr(board, "dir", None)
    if bdir:
        try:
            return str(Path(bdir).resolve())
        except Exception:
            return str(bdir)
    return str(id(board))


class AgentExposureStore:
    """Persistent mtime-cached local agent gateway-exposure policy store."""

    def __init__(self, board_dir: Path | str) -> None:
        self.dir = Path(board_dir)
        self.path = self.dir / "mcp-exposed-agents.json"
        self._lock = threading.Lock()
        self._mtime_ns: int = -1
        self._agents: dict[str, dict[str, Any]] = {}

    def _stat_mtime_ns(self) -> int:
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return -1

    def _load_locked(self) -> None:
        mtime = self._stat_mtime_ns()
        if mtime == self._mtime_ns:
            return
        if mtime < 0:
            self._agents = {}
            self._mtime_ns = -1
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            rows = raw.get("agents") if isinstance(raw, dict) else {}
            if isinstance(rows, dict):
                self._agents = {str(k): dict(v) for k, v in rows.items() if isinstance(v, dict)}
            else:
                self._agents = {}
        except Exception:
            self._agents = {}
        self._mtime_ns = mtime

    def _save_locked(self) -> None:
        payload = json.dumps({"agents": self._agents}, ensure_ascii=False, indent=2) + "\n"
        security.write_private_text(self.path, payload, encoding="utf-8")
        self._mtime_ns = self._stat_mtime_ns()

    def all_policies(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._load_locked()
            return {k: dict(v) for k, v in self._agents.items()}

    def get_policy(self, harness_id: str) -> dict[str, Any]:
        hid = str(harness_id or "").strip()
        with self._lock:
            self._load_locked()
            cur = dict(self._agents.get(hid) or {})
        return {
            "id": hid,
            "exposed": bool(cur.get("exposed", False)),
            "exposeRemote": bool(cur.get("exposeRemote", False)),
            "alias": _make_alias(str(cur.get("alias") or ""), hid),
            "description": str(cur.get("description") or "").strip()[:300],
            "defaultIsolation": str(cur.get("defaultIsolation") or "worktree").strip().lower()
            if str(cur.get("defaultIsolation") or "worktree").strip().lower() in ("worktree", "shared")
            else "worktree",
            "allowWrite": cur.get("allowWrite", True) is not False,
            "maxConcurrency": max(1, min(6, int(cur.get("maxConcurrency") or 2))),
            "timeoutSec": max(15, min(600, int(cur.get("timeoutSec") or 180))),
            "updatedAt": str(cur.get("updatedAt") or ""),
        }

    def update_policy(self, harness_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        hid = str(harness_id or "").strip()
        if not hid:
            raise ValueError("缺少 harness / agent ID")
        with self._lock:
            self._load_locked()
            cur = dict(self._agents.get(hid) or {})
            if "exposed" in patch:
                cur["exposed"] = bool(patch["exposed"])
            if "exposeRemote" in patch:
                cur["exposeRemote"] = bool(patch["exposeRemote"])
            if not cur.get("exposed"):
                cur["exposeRemote"] = bool(patch.get("exposeRemote", False)) if patch.get("exposed") else False
            if "alias" in patch:
                cur["alias"] = _make_alias(str(patch.get("alias") or ""), hid)
            elif not cur.get("alias"):
                cur["alias"] = _make_alias("", hid)
            if "description" in patch:
                cur["description"] = str(patch.get("description") or "").strip()[:300]
            if "defaultIsolation" in patch:
                iso = str(patch.get("defaultIsolation") or "worktree").strip().lower()
                cur["defaultIsolation"] = iso if iso in ("worktree", "shared") else "worktree"
            if "allowWrite" in patch:
                cur["allowWrite"] = bool(patch["allowWrite"])
            if "maxConcurrency" in patch:
                cur["maxConcurrency"] = max(1, min(6, int(patch.get("maxConcurrency") or 2)))
            if "timeoutSec" in patch:
                cur["timeoutSec"] = max(15, min(600, int(patch.get("timeoutSec") or 180)))
            cur["updatedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._agents[hid] = cur
            self._save_locked()
            return dict(cur)


@dataclass(frozen=True)
class FederatedToolSpec:
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any]
    kind: str  # "mcp" | "agent"
    server_id: str
    server_name: str
    alias: str
    upstream_tool: str
    expose_remote: bool
    allow_write: bool
    read_only: bool


@dataclass(frozen=True)
class CatalogSnapshot:
    version: int
    built_at: float
    tools: tuple[FederatedToolSpec, ...]
    tools_by_name: dict[str, FederatedToolSpec]
    resources: tuple[dict[str, Any], ...]
    resources_by_uri: dict[str, tuple[str, str, bool]]
    prompts: tuple[dict[str, Any], ...]
    prompts_by_name: dict[str, tuple[str, str, bool]]


_EMPTY_SNAPSHOT = CatalogSnapshot(
    version=0,
    built_at=0.0,
    tools=(),
    tools_by_name={},
    resources=(),
    resources_by_uri={},
    prompts=(),
    prompts_by_name={},
)


class _AgentMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stats: dict[str, dict[str, Any]] = {}
        self._semaphores: dict[str, threading.BoundedSemaphore] = {}

    def semaphore_for(self, hid: str, limit: int) -> threading.BoundedSemaphore:
        lim = max(1, min(6, int(limit or 2)))
        with self._lock:
            sem = self._semaphores.get(hid)
            if sem is None:
                sem = threading.BoundedSemaphore(lim)
                self._semaphores[hid] = sem
            return sem

    def record(self, hid: str, elapsed_ms: float, ok: bool) -> None:
        with self._lock:
            row = self._stats.setdefault(hid, {"calls": 0, "errors": 0, "totalMs": 0.0})
            row["calls"] += 1
            if not ok:
                row["errors"] += 1
            row["totalMs"] += max(0.0, float(elapsed_ms))

    def get(self, hid: str) -> dict[str, Any]:
        with self._lock:
            row = dict(self._stats.get(hid) or {"calls": 0, "errors": 0, "totalMs": 0.0})
        calls = int(row["calls"])
        return {
            "calls": calls,
            "errors": int(row["errors"]),
            "avgMs": round(row["totalMs"] / calls, 1) if calls else 0.0,
        }


class FederationHub:
    """Per-board federation coordinator: snapshot builder, router, agent store & watchdog."""

    def __init__(self, board: Any) -> None:
        self.board = board
        self.board_dir = Path(getattr(board, "dir", "."))
        self.agent_store = AgentExposureStore(self.board_dir)
        self.agent_metrics = _AgentMetrics()
        self._snap_lock = threading.Lock()
        self._snapshot: CatalogSnapshot = _EMPTY_SNAPSHOT
        self._vis_cache_lock = threading.Lock()
        self._vis_cache: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        self._watchdog_lock = threading.Lock()
        self._watchdog_stop = threading.Event()
        self._watchdog_poke = threading.Event()
        self._watchdog_thread: threading.Thread | None = None
        self._bg_exec = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mcp-fed-bg")
        self._last_health_check: dict[str, float] = {}
        self._caps_meta: dict[str, dict[str, Any]] = {}  # sid -> {resources:[], prompts:[]}
        self._reg_mtime_ns: int = -1
        self._agent_mtime_ns: int = -1
        self._bind_pool_notifications()

    def _bind_pool_notifications(self) -> None:
        try:
            from . import collaboration_mcp
            reg = collaboration_mcp.get_mcp_registry(self.board)
            pool = mcp_upstream_pool.get_pool(reg)
            pool.set_notification_handler(self._on_upstream_notification)
        except Exception:
            pass

    def _on_upstream_notification(self, server_id: str, method: str, params: dict[str, Any]) -> None:
        del params
        if method in (
            "notifications/tools/list_changed",
            "notifications/resources/list_changed",
            "notifications/prompts/list_changed",
        ):
            self._bg_exec.submit(self._refresh_single_server_bg, server_id, True)

    def _refresh_single_server_bg(self, server_id: str, notify: bool = True) -> None:
        try:
            from . import collaboration_mcp
            reg = collaboration_mcp.get_mcp_registry(self.board)
            srv = reg.get_server(server_id, include_secrets=True)
            if not srv or not srv.get("enabled", True):
                return
            pool = mcp_upstream_pool.get_pool(reg)
            caps = pool.fetch_capabilities(
                srv,
                include_resources=srv.get("exposeResources", True) is not False,
                include_prompts=srv.get("exposePrompts", True) is not False,
                timeout_sec=min(20.0, float(srv.get("timeoutSec") or 20)),
            )
            reg._tool_cache[server_id] = {
                "status": "online",
                "tools": caps["tools"],
                "error": "",
                "latencyMs": 0,
                "at": time.time(),
            }
            self._caps_meta[server_id] = {
                "resources": caps.get("resources") or [],
                "prompts": caps.get("prompts") or [],
                "instructions": str(caps.get("instructions") or ""),
            }
            self.rebuild_snapshot(notify=notify)
        except Exception:
            pass

    def _raw_harnesses(self) -> list[dict[str, Any]]:
        try:
            runner = getattr(self.board, "runner", None) or getattr(self.board, "harnesses", None)
            if runner is None:
                return []
            res = runner.list_harnesses(force_probe=False)
            items = res.get("items") if isinstance(res, dict) else []
            return [dict(it) for it in (items or []) if isinstance(it, dict)]
        except Exception:
            return []

    def _has_exposed_local_agents(self) -> bool:
        return any(bool((p or {}).get("exposed")) for p in self.agent_store.all_policies().values())

    def _fast_total_agents_count(self) -> int:
        runner = getattr(self.board, "runner", None) or getattr(self.board, "harnesses", None)
        if runner is not None:
            cache = getattr(runner, "_probe_cache", None)
            data = cache.get("data") if isinstance(cache, dict) else None
            if isinstance(data, dict) and isinstance(data.get("items"), list) and data["items"]:
                return len(data["items"])
        pol_cnt = len(self.agent_store.all_policies())
        try:
            from . import harness
            return max(pol_cnt, len(getattr(harness, "DEFAULT_HARNESSES", ())))
        except Exception:
            return pol_cnt

    def list_local_agents(self) -> list[dict[str, Any]]:
        policies = self.agent_store.all_policies()
        out: list[dict[str, Any]] = []
        used_aliases: set[str] = set()
        for item in self._raw_harnesses():
            hid = str(item.get("id") or "").strip()
            if not hid:
                continue
            pol = self.agent_store.get_policy(hid) if hid in policies else {
                "id": hid,
                "exposed": False,
                "exposeRemote": False,
                "alias": _make_alias("", hid),
                "description": "",
                "defaultIsolation": "worktree",
                "allowWrite": True,
                "maxConcurrency": 2,
                "timeoutSec": 180,
                "updatedAt": "",
            }
            alias = pol["alias"]
            if alias in used_aliases:
                alias = _make_alias(f"{alias}_{len(used_aliases)}", hid)
            used_aliases.add(alias)
            met = self.agent_metrics.get(hid)
            out.append({
                "id": hid,
                "name": str(item.get("name") or item.get("label") or hid),
                "installed": bool(item.get("installed", False)),
                "available": bool(item.get("available", item.get("installed", False))),
                "defaultModel": str(item.get("defaultModel") or ""),
                "models": list(item.get("models") or [])[:12],
                "exposed": bool(pol["exposed"]),
                "exposeRemote": bool(pol["exposeRemote"]),
                "alias": alias,
                "toolName": f"agent_{alias}__ask",
                "description": pol["description"] or str(item.get("description") or f"Invoke local {item.get('name') or hid} agent"),
                "defaultIsolation": pol["defaultIsolation"],
                "allowWrite": bool(pol["allowWrite"]),
                "maxConcurrency": pol["maxConcurrency"],
                "timeoutSec": pol["timeoutSec"],
                "updatedAt": pol["updatedAt"],
                **met,
            })
        return out

    def rebuild_snapshot(self, *, notify: bool = False) -> CatalogSnapshot:
        from . import collaboration_mcp, mcp_catalog

        builtin_names = set(mcp_catalog.TOOLS_BY_NAME.keys())
        taken_tools = set(builtin_names)
        taken_prompts = {str(p.get("name") or "") for p in mcp_catalog.PROMPTS}
        tools: list[FederatedToolSpec] = []
        tools_by_name: dict[str, FederatedToolSpec] = {}
        resources: list[dict[str, Any]] = []
        resources_by_uri: dict[str, tuple[str, str, bool]] = {}
        prompts: list[dict[str, Any]] = []
        prompts_by_name: dict[str, tuple[str, str, bool]] = {}

        reg = collaboration_mcp.get_mcp_registry(self.board)
        servers = reg.list_servers(include_builtin=False, include_secrets=False)
        used_aliases: set[str] = set()

        for srv in servers:
            if not srv.get("enabled", True) or not srv.get("exposeInGateway", False):
                continue
            sid = str(srv.get("id") or "")
            sname = str(srv.get("name") or sid)
            alias = _make_alias(str(srv.get("gatewayAlias") or ""), sid)
            if alias in used_aliases:
                alias = _make_alias(f"{alias}_{hashlib.sha1(sid.encode()).hexdigest()[:4]}", sid)
            used_aliases.add(alias)

            expose_remote = bool(srv.get("exposeRemote", False))
            srv_allow_write = srv.get("allowWrite", True) is not False
            allow_list = [str(x) for x in (srv.get("exposedTools") or []) if str(x).strip()]
            block_set = {str(x) for x in (srv.get("blockedTools") or []) if str(x).strip()}
            allow_set = set(allow_list) if allow_list else None

            for t in (srv.get("tools") or []):
                raw_t = str(t.get("name") or "").strip()
                if not raw_t:
                    continue
                if allow_set is not None and raw_t not in allow_set:
                    continue
                if raw_t in block_set:
                    continue
                ann = dict(t.get("annotations") or {}) if isinstance(t.get("annotations"), dict) else {}
                ro = bool(ann.get("readOnlyHint", False))
                if not srv_allow_write and not ro and ann.get("readOnlyHint") is False:
                    continue
                fed_name = make_federated_tool_name(alias, raw_t, taken_tools)
                taken_tools.add(fed_name)
                schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {"type": "object", "properties": {}}
                desc_prefix = f"[{sname}] "
                desc = (desc_prefix + str(t.get("description") or raw_t))[:600]
                spec = FederatedToolSpec(
                    name=fed_name,
                    title=f"{sname}: {raw_t}",
                    description=desc,
                    input_schema=schema,
                    annotations=ann,
                    kind="mcp",
                    server_id=sid,
                    server_name=sname,
                    alias=alias,
                    upstream_tool=raw_t,
                    expose_remote=expose_remote,
                    allow_write=srv_allow_write,
                    read_only=ro,
                )
                tools.append(spec)
                tools_by_name[fed_name] = spec

            caps = self._caps_meta.get(sid) or {}
            if srv.get("exposeResources", True) is not False:
                for r in caps.get("resources") or []:
                    up_uri = str(r.get("uri") or "").strip()
                    if not up_uri:
                        continue
                    fed_uri = make_federated_resource_uri(alias, up_uri)
                    if fed_uri in resources_by_uri:
                        continue
                    resources_by_uri[fed_uri] = (sid, up_uri, expose_remote)
                    resources.append({
                        "uri": fed_uri,
                        "name": f"[{sname}] {r.get('name') or up_uri}",
                        "description": str(r.get("description") or "")[:300],
                        "mimeType": str(r.get("mimeType") or "text/plain"),
                        "federated": True,
                        "serverId": sid,
                        "exposeRemote": expose_remote,
                    })

            if srv.get("exposePrompts", True) is not False:
                for p in caps.get("prompts") or []:
                    up_name = str(p.get("name") or "").strip()
                    if not up_name:
                        continue
                    fed_pname = make_federated_prompt_name(alias, up_name, taken_prompts)
                    taken_prompts.add(fed_pname)
                    prompts_by_name[fed_pname] = (sid, up_name, expose_remote)
                    prompts.append({
                        "name": fed_pname,
                        "description": f"[{sname}] {p.get('description') or up_name}"[:300],
                        "arguments": list(p.get("arguments") or []),
                        "federated": True,
                        "serverId": sid,
                        "exposeRemote": expose_remote,
                    })

        # Exposed Local Agents
        for ag in (self.list_local_agents() if self._has_exposed_local_agents() else ()):
            if not ag.get("exposed"):
                continue
            hid = ag["id"]
            aname = ag["name"]
            alias = ag["alias"]
            fed_name = make_agent_tool_name(alias, taken_tools)
            taken_tools.add(fed_name)
            allow_write = bool(ag.get("allowWrite", True))
            ro = not allow_write
            schema = {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "minLength": 1, "maxLength": 16000, "description": "Task or question to delegate to this local agent."},
                    "project": {"type": "string", "maxLength": 80, "description": "Optional registered project key."},
                    "cwd": {"type": "string", "maxLength": 400, "description": "Optional working directory."},
                    "model": {"type": "string", "maxLength": 128, "description": "Optional model override."},
                    "effort": {"type": "string", "maxLength": 32, "description": "Reasoning effort (low/medium/high)."},
                    "isolation": {"type": "string", "enum": ["shared", "worktree"], "description": "Workspace isolation mode."},
                    "taskId": {"type": "integer", "minimum": 1, "description": "Optional Board task id (required when isolation=worktree)."},
                    "wait": {"type": "boolean", "description": "Wait for agent completion and return output (default true)."},
                    "timeoutSec": {"type": "integer", "minimum": 10, "maximum": 600, "description": "Wait timeout in seconds."},
                },
                "required": ["prompt"],
                "additionalProperties": False,
            }
            spec = FederatedToolSpec(
                name=fed_name,
                title=f"Local Agent: {aname}",
                description=f"[Local Agent: {aname}] {ag.get('description') or 'Delegate task to local integrated AI agent.'}"[:600],
                input_schema=schema,
                annotations={"readOnlyHint": ro, "openWorldHint": True},
                kind="agent",
                server_id=hid,
                server_name=aname,
                alias=alias,
                upstream_tool="ask",
                expose_remote=bool(ag.get("exposeRemote", False)),
                allow_write=allow_write,
                read_only=ro,
            )
            tools.append(spec)
            tools_by_name[fed_name] = spec

        with self._snap_lock:
            prev_snap = self._snapshot
            prev_tools_sig = tuple((s.name, s.expose_remote, s.allow_write, s.read_only, s.description) for s in prev_snap.tools)
            new_tools_sig = tuple((s.name, s.expose_remote, s.allow_write, s.read_only, s.description) for s in tools)
            prev_res_sig = tuple((r.get("uri"), r.get("exposeRemote")) for r in prev_snap.resources)
            new_res_sig = tuple((r.get("uri"), r.get("exposeRemote")) for r in resources)
            tools_changed = (prev_snap.version == 0) or (new_tools_sig != prev_tools_sig)
            res_changed = bool(resources) and ((prev_snap.version == 0) or (new_res_sig != prev_res_sig))
            next_ver = prev_snap.version + 1
            snap = CatalogSnapshot(
                version=next_ver,
                built_at=time.time(),
                tools=tuple(tools),
                tools_by_name=tools_by_name,
                resources=tuple(resources),
                resources_by_uri=resources_by_uri,
                prompts=tuple(prompts),
                prompts_by_name=prompts_by_name,
            )
            self._snapshot = snap
            try:
                self._reg_mtime_ns = reg._stat_mtime_ns()
            except Exception:
                pass
            try:
                self._agent_mtime_ns = self.agent_store._stat_mtime_ns()
            except Exception:
                pass
        with self._vis_cache_lock:
            self._vis_cache.clear()
        if notify:
            try:
                from . import mcp_http
                if tools_changed:
                    mcp_http.notify_tools_list_changed()
                if res_changed:
                    mcp_http.notify_resources_updated("allharness://gateway/overview")
            except Exception:
                pass
        return snap

    def get_snapshot(self) -> CatalogSnapshot:
        snap = self._snapshot
        if snap.version == 0:
            return self.rebuild_snapshot(notify=False)
        try:
            from . import collaboration_mcp
            reg = collaboration_mcp.get_mcp_registry(self.board)
            reg_mt = reg._stat_mtime_ns()
            ag_mt = self.agent_store._stat_mtime_ns()
            if reg_mt != self._reg_mtime_ns or ag_mt != self._agent_mtime_ns:
                return self.rebuild_snapshot(notify=False)
        except Exception:
            pass
        return snap

    def server_instructions_map(self, visible_server_ids: set[str] | None = None) -> dict[str, tuple[str, str]]:
        """Return `{server_id: (server_name, instructions)}` for cached upstream instructions."""
        from . import collaboration_mcp
        reg = collaboration_mcp.get_mcp_registry(self.board)
        names = {
            str(s.get("id") or ""): str(s.get("name") or s.get("id") or "")
            for s in reg.list_servers(include_builtin=False, include_secrets=False)
        }
        out: dict[str, tuple[str, str]] = {}
        for sid, meta in list(self._caps_meta.items()):
            if visible_server_ids is not None and sid not in visible_server_ids:
                continue
            instr = str((meta or {}).get("instructions") or "").strip()
            if instr:
                out[sid] = (names.get(sid) or sid, instr)
        return out

    def visible_tools(
        self,
        *,
        role: str,
        toolsets: set[str] | tuple[str, ...] | None,
        readonly: bool,
        is_local: bool,
        settings: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if toolsets is not None and "federation" not in toolsets:
            return []
        snap = self.get_snapshot()
        if not snap.tools:
            return []
        cfg = settings or {}
        allow_remote = bool(cfg.get("allowRemote", False))
        allow_remote_write = bool(cfg.get("allowRemoteWrite", False))
        cache_key = (snap.version, role, bool(readonly), bool(is_local), allow_remote, allow_remote_write)
        with self._vis_cache_lock:
            cached = self._vis_cache.get(cache_key)
            if cached is not None:
                return cached

        items: list[dict[str, Any]] = []
        for spec in snap.tools:
            if not is_local:
                if not allow_remote or not spec.expose_remote:
                    continue
                if spec.kind == "agent" and spec.allow_write and not allow_remote_write:
                    continue
            if role == "viewer" or readonly:
                if not spec.read_only:
                    continue
            if spec.kind == "agent" and role == "project" and spec.allow_write:
                continue
            items.append({
                "name": spec.name,
                "title": spec.title,
                "description": spec.description,
                "inputSchema": spec.input_schema,
                "annotations": spec.annotations,
            })
        with self._vis_cache_lock:
            self._vis_cache[cache_key] = items
        return items

    def execute_spec(
        self,
        spec: FederatedToolSpec,
        arguments: dict[str, Any],
        ctx: Any,
        *,
        timeout_override: float | None = None,
    ) -> tuple[dict[str, Any], bool, dict[str, Any] | None]:
        """Execute a federated MCP tool or local agent.

        Returns `(obj_for_audit_and_json, is_error, raw_mcp_result_or_None)`.
        """
        rec = getattr(ctx, "step_recorder", None)
        is_local = bool(getattr(ctx, "is_local", True))
        role = str(getattr(ctx, "role", "operator") or "operator")
        readonly = bool(getattr(ctx, "readonly", False))
        settings = mcp_settings.get_store(self.board).get() if getattr(self.board, "dir", None) else mcp_settings._default_config()

        if not is_local:
            if not settings.get("allowRemote", False) or not spec.expose_remote:
                err = f"工具 '{spec.name}' 未开放远程访问"
                if rec:
                    rec.add("auth_guard", "远程策略拦截", target=spec.name, status="err", detail=err)
                return {"ok": False, "error": err}, True, None

        if (role == "viewer" or readonly) and not spec.read_only:
            err = f"只读凭证禁止调用写入类聚合工具 '{spec.name}'"
            if rec:
                rec.add("auth_guard", "只读拦截", target=spec.name, status="err", detail=err)
            return {"ok": False, "error": err}, True, None

        if spec.kind == "mcp":
            from . import collaboration_mcp
            reg = collaboration_mcp.get_mcp_registry(self.board)
            server = reg.get_server(spec.server_id, include_secrets=True)
            if not server or not server.get("enabled", True):
                err = f"本地 MCP 服务器 '{spec.server_name}' 当前不可用或已停用"
                if rec:
                    rec.add("federation_route", "上游不可用", target=spec.server_id, status="err", detail=err)
                return {"ok": False, "error": err}, True, None

            pool = mcp_upstream_pool.get_pool(reg)
            t0 = time.perf_counter()
            if rec:
                rec.add("federation_route", f"路由到本地 MCP ({spec.server_name})", target=f"{spec.server_id}:{spec.upstream_tool}")
            try:
                call_timeout = (
                    max(5.0, min(300.0, float(timeout_override)))
                    if timeout_override is not None
                    else float(server.get("timeoutSec") or 45)
                )
                raw_res = pool.rpc(
                    server,
                    "tools/call",
                    {"name": spec.upstream_tool, "arguments": arguments if isinstance(arguments, dict) else {}},
                    timeout_sec=call_timeout,
                    cancel_event=getattr(ctx, "cancel_event", None),
                    idempotent_retry=bool(spec.annotations.get("idempotentHint") or spec.read_only),
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                is_err = bool(raw_res.get("isError", False)) if isinstance(raw_res, dict) else False
                if rec:
                    rec.add(
                        "upstream_rpc",
                        "上游执行完成" if not is_err else "上游返回业务错误",
                        target=spec.upstream_tool,
                        status="ok" if not is_err else "err",
                        duration_ms=elapsed_ms,
                    )
                if isinstance(raw_res, dict):
                    sc = raw_res.get("structuredContent")
                    summary_obj = sc if isinstance(sc, dict) else {"ok": not is_err, "content": raw_res.get("content") or []}
                    return summary_obj, is_err, raw_res
                return {"ok": True, "value": raw_res}, False, None
            except Exception as exc:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                err_msg = mcp_upstream_pool.redact_secrets(str(exc))
                if rec:
                    rec.add("upstream_rpc", "上游调用异常", target=spec.upstream_tool, status="err", duration_ms=elapsed_ms, detail=err_msg)
                return {"ok": False, "error": err_msg}, True, None

        # Local Agent execution via AgentMesh
        if role == "project" and spec.allow_write:
            return {"ok": False, "error": "project 角色无权调用可写本机 Agent"}, True, None
        if not is_local and spec.allow_write and not settings.get("allowRemoteWrite", False):
            return {"ok": False, "error": "远程写入未开启，禁止调用可写本机 Agent"}, True, None

        pol = self.agent_store.get_policy(spec.server_id)
        prompt = str((arguments or {}).get("prompt") or "").strip()
        if not prompt:
            return {"ok": False, "error": "缺少必填参数 prompt"}, True, None

        sem = self.agent_metrics.semaphore_for(spec.server_id, pol["maxConcurrency"])
        if not sem.acquire(timeout=3.0):
            return {"ok": False, "error": f"本机 Agent '{spec.server_name}' 并发已满 ({pol['maxConcurrency']})，请稍后重试"}, True, None

        t0 = time.perf_counter()
        try:
            from . import agent_mesh
            mgr = agent_mesh.mesh_manager(self.board)
            task_id = int((arguments or {}).get("taskId") or getattr(ctx, "task_id", 0) or 0)
            req_iso = str((arguments or {}).get("isolation") or pol["defaultIsolation"] or "worktree").strip().lower()
            if req_iso == "worktree" and task_id <= 0:
                req_iso = "shared"
            perm = "read-only" if (not spec.allow_write or readonly or role == "viewer") else "bypass"
            dispatch_payload: dict[str, Any] = {
                "harness": spec.server_id,
                "spec": prompt,
                "isolation": req_iso,
                "permissionMode": perm,
            }
            if task_id > 0:
                dispatch_payload["taskId"] = task_id
            for src_k, dst_k in (("cwd", "cwd"), ("model", "model"), ("effort", "effort")):
                if (arguments or {}).get(src_k):
                    dispatch_payload[dst_k] = str(arguments[src_k])
            if (arguments or {}).get("project") and not dispatch_payload.get("cwd"):
                for p in self.board.list_projects():
                    if str(p.get("key") or "") == str(arguments["project"]):
                        if p.get("rootPath"):
                            dispatch_payload["cwd"] = str(p["rootPath"])
                        break

            if rec:
                rec.add("agent_dispatch", f"派发本机 Agent ({spec.server_name})", target=spec.server_id)
            actor = str(getattr(ctx, "agent", "") or "mcp-federation")
            d_res = mgr.dispatch(dispatch_payload, actor=actor)
            d_ids = list(d_res.get("dispatchIds") or [])
            did = d_ids[0] if d_ids else ""
            wait_flag = (arguments or {}).get("wait", True) is not False
            if not wait_flag or not did:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.agent_metrics.record(spec.server_id, elapsed_ms, True)
                return {"ok": True, "dispatchId": did, "status": "queued", "agent": spec.server_name}, False, None

            to_sec = float((arguments or {}).get("timeoutSec") or pol["timeoutSec"] or 180)
            cancel_evt = getattr(ctx, "cancel_event", None)
            deadline = time.monotonic() + to_sec
            w_res: dict[str, Any] = {}
            while True:
                if cancel_evt is not None and cancel_evt.is_set():
                    try:
                        mgr.cancel_dispatch(did, actor=actor)
                    except Exception:
                        pass
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    self.agent_metrics.record(spec.server_id, elapsed_ms, False)
                    return {"ok": False, "error": "本机 Agent 调用已取消", "dispatchId": did}, True, None
                rem = max(0.1, min(1.0, deadline - time.monotonic()))
                w_res = mgr.wait({"dispatchIds": [did], "waitMode": "all", "timeoutSec": rem}, actor=actor)
                if w_res.get("settled") or time.monotonic() >= deadline:
                    break

            detail = mgr.get_dispatch(did) or {}
            status = str(detail.get("status") or "")
            ok_flag = status in ("done", "completed", "ok") or (bool(w_res.get("settled")) and not detail.get("error"))
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.agent_metrics.record(spec.server_id, elapsed_ms, ok_flag)
            if rec:
                rec.add("agent_complete", "本机 Agent 执行完成" if ok_flag else "本机 Agent 执行异常", target=did, status="ok" if ok_flag else "err", duration_ms=elapsed_ms)
            out_obj = {
                "ok": ok_flag,
                "agent": spec.server_name,
                "harness": spec.server_id,
                "dispatchId": did,
                "status": status or ("timeout" if w_res.get("timedOut") else "unknown"),
                "summary": str(detail.get("resultSummary") or ""),
                "error": str(detail.get("error") or ("执行超时" if w_res.get("timedOut") else "")),
                "chatId": detail.get("chatId") or 0,
            }
            return out_obj, (not ok_flag), None
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.agent_metrics.record(spec.server_id, elapsed_ms, False)
            return {"ok": False, "error": mcp_upstream_pool.redact_secrets(str(exc))}, True, None
        finally:
            sem.release()

    def list_resources(self, *, is_local: bool, settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        snap = self.get_snapshot()
        allow_remote = bool((settings or {}).get("allowRemote", False))
        out = []
        for r in snap.resources:
            if not is_local and (not allow_remote or not r.get("exposeRemote")):
                continue
            out.append({k: v for k, v in r.items() if k in ("uri", "name", "description", "mimeType")})
        return out

    def read_resource(self, uri: str, ctx: Any) -> dict[str, Any] | None:
        snap = self.get_snapshot()
        hit = snap.resources_by_uri.get(uri)
        if hit is None:
            return None
        sid, up_uri, expose_remote = hit
        is_local = bool(getattr(ctx, "is_local", True))
        settings = mcp_settings.get_store(self.board).get() if getattr(self.board, "dir", None) else {}
        if not is_local and (not settings.get("allowRemote", False) or not expose_remote):
            return None
        from . import collaboration_mcp
        reg = collaboration_mcp.get_mcp_registry(self.board)
        srv = reg.get_server(sid, include_secrets=True)
        if not srv or not srv.get("enabled", True):
            return None
        res = mcp_upstream_pool.get_pool(reg).rpc(srv, "resources/read", {"uri": up_uri}, idempotent_retry=True)
        contents = res.get("contents") if isinstance(res, dict) else None
        if isinstance(contents, list) and contents:
            item = dict(contents[0])
            item["uri"] = uri
            return item
        return {"uri": uri, "mimeType": "text/plain", "text": json.dumps(res, ensure_ascii=False)}

    def list_prompts(self, *, is_local: bool, settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        snap = self.get_snapshot()
        allow_remote = bool((settings or {}).get("allowRemote", False))
        out = []
        for p in snap.prompts:
            if not is_local and (not allow_remote or not p.get("exposeRemote")):
                continue
            out.append({k: v for k, v in p.items() if k in ("name", "description", "arguments")})
        return out

    def get_prompt(self, name: str, arguments: dict[str, Any], ctx: Any) -> dict[str, Any] | None:
        snap = self.get_snapshot()
        hit = snap.prompts_by_name.get(name)
        if hit is None:
            return None
        sid, up_name, expose_remote = hit
        is_local = bool(getattr(ctx, "is_local", True))
        settings = mcp_settings.get_store(self.board).get() if getattr(self.board, "dir", None) else {}
        if not is_local and (not settings.get("allowRemote", False) or not expose_remote):
            return None
        from . import collaboration_mcp
        reg = collaboration_mcp.get_mcp_registry(self.board)
        srv = reg.get_server(sid, include_secrets=True)
        if not srv or not srv.get("enabled", True):
            return None
        return mcp_upstream_pool.get_pool(reg).rpc(
            srv, "prompts/get", {"name": up_name, "arguments": arguments or {}}, idempotent_retry=True
        )

    def summary(
        self,
        *,
        is_local: bool = True,
        role: str = "operator",
        readonly: bool = False,
        settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from . import collaboration_mcp
        reg = collaboration_mcp.get_mcp_registry(self.board)
        servers = reg.list_servers(include_builtin=False, include_secrets=False)
        pool = mcp_upstream_pool.get_pool(reg)
        tel_map = pool.telemetry_all()
        agents = self.list_local_agents() if self._has_exposed_local_agents() else []
        snap = self.get_snapshot()

        cfg = settings if settings is not None else (
            mcp_settings.get_store(self.board).get() if getattr(self.board, "dir", None) else mcp_settings._default_config()
        )
        allow_remote = bool(cfg.get("allowRemote", False))
        allow_remote_write = bool(cfg.get("allowRemoteWrite", False))

        all_exposed_servers = [s for s in servers if s.get("enabled", True) and s.get("exposeInGateway")]
        all_exposed_agents = [a for a in agents if a.get("exposed")]

        if is_local:
            exposed_servers = all_exposed_servers
            exposed_agents = all_exposed_agents
            vis_tools_count = len(snap.tools)
            local_only_servers = 0
            local_only_agents = 0
        else:
            vis_tools = self.visible_tools(
                role=role,
                toolsets={"federation"},
                readonly=readonly,
                is_local=False,
                settings=cfg,
            )
            vis_tools_count = len(vis_tools)
            vis_srv_ids = {
                snap.tools_by_name[t["name"]].server_id
                for t in vis_tools
                if t.get("name") in snap.tools_by_name and snap.tools_by_name[t["name"]].kind == "mcp"
            }
            exposed_servers = [
                s for s in all_exposed_servers
                if allow_remote and (bool(s.get("exposeRemote", False)) or s["id"] in vis_srv_ids)
            ]
            exposed_agents = [
                a for a in all_exposed_agents
                if allow_remote
                and bool(a.get("exposeRemote", False))
                and not (bool(a.get("allowWrite", True)) and not allow_remote_write)
                and not ((role == "viewer" or readonly) and bool(a.get("allowWrite", True)))
            ]
            local_only_servers = max(0, len(all_exposed_servers) - len(exposed_servers))
            local_only_agents = max(0, len(all_exposed_agents) - len(exposed_agents))

        healthy = 0
        degraded = 0
        open_circuits = 0
        total_calls = 0
        total_errors = 0
        total_heals = 0
        p95_max = 0.0

        for s in exposed_servers:
            sid = s["id"]
            t = tel_map.get(sid) or pool.telemetry_for(sid)
            total_calls += int(t.get("calls") or 0)
            total_errors += int(t.get("errors") or 0)
            total_heals += int(t.get("heals") or 0)
            p95_max = max(p95_max, float(t.get("p95Ms") or 0.0))
            if t.get("circuit") == "open":
                open_circuits += 1
                degraded += 1
            elif s.get("probeStatus") == "error" or t.get("circuit") == "half_open":
                degraded += 1
            else:
                healthy += 1

        for a in exposed_agents:
            total_calls += int(a.get("calls") or 0)
            total_errors += int(a.get("errors") or 0)

        out: dict[str, Any] = {
            "exposedServers": len(exposed_servers),
            "totalServers": len(servers),
            "exposedAgents": len(exposed_agents),
            "totalAgents": len(agents) if self._has_exposed_local_agents() else self._fast_total_agents_count(),
            "federatedToolsCount": vis_tools_count,
            "federatedResourcesCount": len(snap.resources) if is_local else len(self.list_resources(is_local=False, settings=cfg)),
            "federatedPromptsCount": len(snap.prompts) if is_local else len(self.list_prompts(is_local=False, settings=cfg)),
            "healthyCount": healthy,
            "degradedCount": degraded,
            "openCircuits": open_circuits,
            "totalCalls": total_calls,
            "totalErrors": total_errors,
            "totalHeals": total_heals,
            "p95Ms": round(p95_max, 1),
            "snapshotVersion": snap.version,
        }
        if not is_local:
            out["localOnlyExposedServers"] = local_only_servers
            out["localOnlyExposedAgents"] = local_only_agents
        return out

    def start_watchdog(self) -> None:
        with self._watchdog_lock:
            if self._watchdog_thread is not None and self._watchdog_thread.is_alive():
                return
            self._watchdog_stop.clear()
            t = threading.Thread(target=self._watchdog_loop, daemon=True, name="mcp-fed-watchdog")
            self._watchdog_thread = t
            t.start()

    def poke_watchdog(self) -> None:
        self._watchdog_poke.set()

    def stop(self) -> None:
        self._watchdog_stop.set()
        self._watchdog_poke.set()
        t = self._watchdog_thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        try:
            self._bg_exec.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def _watchdog_loop(self) -> None:
        # Brief initial yield so gateway startup finishes cleanly before warm-up
        if self._watchdog_stop.wait(0.8):
            return
        while not self._watchdog_stop.is_set():
            self._watchdog_poke.clear()
            try:
                self._watchdog_tick()
            except Exception:
                pass
            self._watchdog_poke.wait(timeout=10.0)

    def _watchdog_tick(self) -> None:
        from . import collaboration_mcp
        reg = collaboration_mcp.get_mcp_registry(self.board)
        pool = mcp_upstream_pool.get_pool(reg)
        servers = reg.list_servers(include_builtin=False, include_secrets=False)
        active_ids: set[str] = set()
        now = time.monotonic()

        for srv_pub in servers:
            sid = srv_pub["id"]
            if not srv_pub.get("enabled", True) or not srv_pub.get("exposeInGateway", False):
                continue
            active_ids.add(sid)
            interval = max(10, min(300, int(srv_pub.get("healthCheckSec") or 30)))
            last_chk = self._last_health_check.get(sid, 0.0)
            needs_warm = bool(srv_pub.get("keepWarm", True)) and not (pool.telemetry_for(sid).get("connected"))
            needs_tools = not srv_pub.get("tools")
            if not needs_warm and not needs_tools and (now - last_chk) < interval:
                continue
            self._last_health_check[sid] = now
            srv_full = reg.get_server(sid, include_secrets=True)
            if not srv_full:
                continue
            if needs_tools or needs_warm:
                self._bg_exec.submit(self._refresh_single_server_bg, sid, True)
            else:
                def _ping_one(s_obj=srv_full, s_id=sid) -> None:
                    ok, lat, err = pool.ping(s_obj, timeout_sec=8.0)
                    cached = reg._tool_cache.get(s_id) or {}
                    reg._tool_cache[s_id] = {
                        "status": "online" if ok else "error",
                        "tools": cached.get("tools") or [],
                        "error": "" if ok else err,
                        "latencyMs": lat,
                        "at": time.time(),
                    }
                self._bg_exec.submit(_ping_one)

        pool.reap_idle(active_ids, idle_ttl_sec=300.0)


_HUBS_LOCK = threading.Lock()
_HUBS: dict[str, FederationHub] = {}


def get_hub(board: Any) -> FederationHub:
    key = _board_key(board)
    with _HUBS_LOCK:
        hub = _HUBS.get(key)
        if hub is None:
            hub = FederationHub(board)
            _HUBS[key] = hub
        return hub


def start_watchdog(board: Any) -> None:
    if board is None:
        return
    hub = get_hub(board)
    hub.rebuild_snapshot(notify=False)
    hub.start_watchdog()


def shutdown_all() -> None:
    with _HUBS_LOCK:
        hubs = list(_HUBS.values())
        _HUBS.clear()
    for hub in hubs:
        try:
            hub.stop()
        except Exception:
            pass
    mcp_upstream_pool.close_all_pools()


atexit.register(shutdown_all)


def on_registry_changed(board: Any, server_id: str = "", *, notify: bool = True) -> None:
    if board is None:
        return
    try:
        from . import collaboration_mcp
        reg = collaboration_mcp.get_mcp_registry(board)
        if server_id:
            mcp_upstream_pool.get_pool(reg).invalidate_server(server_id)
        hub = get_hub(board)
        hub.rebuild_snapshot(notify=notify)
        hub.poke_watchdog()
    except Exception:
        pass


def resolve_tool(board: Any, name: str) -> FederatedToolSpec | None:
    if board is None:
        return None
    return get_hub(board).get_snapshot().tools_by_name.get(str(name or ""))


def visible_federated_tools(
    board: Any,
    *,
    role: str,
    toolsets: set[str] | tuple[str, ...] | None,
    readonly: bool,
    is_local: bool,
    settings: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if board is None:
        return []
    return get_hub(board).visible_tools(
        role=role, toolsets=toolsets, readonly=readonly, is_local=is_local, settings=settings
    )


def list_federated_resources(board: Any, *, is_local: bool, settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if board is None:
        return []
    return get_hub(board).list_resources(is_local=is_local, settings=settings)


def read_federated_resource(board: Any, uri: str, ctx: Any) -> dict[str, Any] | None:
    if board is None:
        return None
    return get_hub(board).read_resource(uri, ctx)


def list_federated_prompts(board: Any, *, is_local: bool, settings: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if board is None:
        return []
    return get_hub(board).list_prompts(is_local=is_local, settings=settings)


def get_federated_prompt(board: Any, name: str, arguments: dict[str, Any], ctx: Any) -> dict[str, Any] | None:
    if board is None:
        return None
    return get_hub(board).get_prompt(name, arguments, ctx)


def summary(board: Any) -> dict[str, Any]:
    if board is None:
        return {
            "exposedServers": 0, "totalServers": 0, "exposedAgents": 0, "totalAgents": 0,
            "federatedToolsCount": 0, "federatedResourcesCount": 0, "federatedPromptsCount": 0,
            "healthyCount": 0, "degradedCount": 0, "openCircuits": 0,
            "totalCalls": 0, "totalErrors": 0, "totalHeals": 0, "p95Ms": 0.0, "snapshotVersion": 0,
        }
    return get_hub(board).summary()


def handle_federated_tool_call(
    *,
    spec: FederatedToolSpec,
    req_id: Any,
    name: str,
    arguments: dict[str, Any],
    params: dict[str, Any],
    ctx: Any,
    session: Any,
    version: str,
    auth: Any,
    cname: str,
    board: Any,
) -> dict[str, Any]:
    """Full JSON-RPC `tools/call` handler for federated MCP tools & local agents (audit, idempotency, cancel, native content)."""
    from . import liveness, mcp_catalog, mcp_fs_cache, mcp_http

    if "federation" not in getattr(ctx, "toolsets", set()):
        return mcp_http._rpc_error(req_id, -32602, f"Tool '{name}' is not enabled for current toolsets")

    rec = mcp_audit.StepRecorder(
        tool=name,
        toolset="federation",
        project=str(arguments.get("project") or getattr(ctx, "project", "") or "").strip(),
        path=f"{spec.kind}:{spec.server_id}",
        workspace_mode=str(arguments.get("isolation") or ""),
    )
    ctx.step_recorder = rec
    rec.add("validate", "聚合路由校验通过", target=f"{spec.server_id}:{spec.upstream_tool}")

    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    prog_token = meta.get("progressToken") if isinstance(meta.get("progressToken"), (str, int)) else None
    if prog_token is not None and session is not None:
        ctx.notify("notifications/progress", {"progressToken": prog_token, "progress": 0, "total": 1})

    idem_key = (
        getattr(ctx, "idempotency_key", "")
        or str(meta.get("idempotencyKey") or "").strip()
        or str(arguments.get("idempotencyKey") or "").strip()
    )[:120]
    ctx.idempotency_key = idem_key
    rt_store = mcp_runtime.get_runtime_store(board) if idem_key else None
    idem_scope = f"{auth.fingerprint}:{name}"
    if rt_store is not None and idem_key:
        state, cached_obj, cached_err = rt_store.check_or_begin_idempotency(idem_key, idem_scope, name)
        if state == "hit":
            res = mcp_catalog.format_tool_result(cached_obj, is_error=cached_err, protocol_version=version)
            return {"jsonrpc": "2.0", "id": req_id, "result": res}
        if state == "in_progress":
            return mcp_http._rpc_error(req_id, -32000, f"Idempotent request '{idem_key}' is currently in progress")

    sid_str = session.id if session else ""
    cancel_tok = mcp_runtime.CANCEL_REGISTRY.register(sid_str, req_id)
    ctx.cancel_token = cancel_tok
    ctx.cancel_event = cancel_tok.event

    _lv_cid = liveness.on_mcp_call_start(
        board, session_id=sid_str, agent=ctx.agent, client_name=cname, tool=name, arguments=arguments, project=rec.project or ctx.project
    )
    t0 = time.perf_counter()
    hub = get_hub(board)
    try:
        with mcp_http._ACTIVE_TOOL_LOCK:
            mcp_http._ACTIVE_TOOL_CALLS += 1
        try:
            obj, is_err, raw_mcp = hub.execute_spec(spec, arguments, ctx)
        finally:
            with mcp_http._ACTIVE_TOOL_LOCK:
                mcp_http._ACTIVE_TOOL_CALLS -= 1
        if rt_store is not None and idem_key:
            rt_store.complete_idempotency(idem_key, idem_scope, obj, is_err)
    except Exception:
        if rt_store is not None and idem_key:
            rt_store.abort_idempotency(idem_key, idem_scope)
        raise
    finally:
        mcp_runtime.CANCEL_REGISTRY.unregister(sid_str, req_id)

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    liveness.on_mcp_call_end(board, _lv_cid, ok=not is_err, duration_ms=elapsed_ms)
    mcp_http._record_metric(name, elapsed_ms, is_err, cname)
    if prog_token is not None and session is not None:
        ctx.notify("notifications/progress", {"progressToken": prog_token, "progress": 1, "total": 1})

    res_detail = str(obj.get("error") or obj.get("status") or "") if isinstance(obj, dict) else ""
    rec.add(
        "complete",
        "执行完成" if not is_err else "执行失败",
        target=f"{spec.server_id}:{spec.upstream_tool}",
        status="ok" if not is_err else "err",
        duration_ms=elapsed_ms,
        detail=res_detail or ("ok" if not is_err else "error"),
    )
    if board is not None and getattr(board, "dir", None):
        try:
            tmeta = ctx.token_meta or {}
            mcp_audit.get_store(board).record_operation(
                {
                    "opId": rec.op_id,
                    "tsEpoch": rec.started_at,
                    "ts": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(rec.started_at)),
                    "category": "federation",
                    "toolset": "federation",
                    "tool": name,
                    "action": f"{spec.kind}:{spec.alias}",
                    "project": rec.project or ctx.project or "",
                    "path": f"{spec.kind}:{spec.server_id}",
                    "workspaceMode": rec.workspace_mode,
                    "actor": ctx.agent or "",
                    "clientName": cname,
                    "sessionId": session.id[:12] if session is not None else "",
                    "tokenLabel": tmeta.get("label") or ctx.agent or "",
                    "tokenPrefix": tmeta.get("prefix") or "",
                    "role": ctx.role,
                    "isLocal": ctx.is_local,
                    "clientIp": ctx.client_ip,
                    "clientOrigin": ctx.client_origin,
                    "clientHost": ctx.client_host,
                    "ok": not is_err,
                    "durationMs": elapsed_ms,
                    "argsSummary": mcp_audit.summarize_args(arguments),
                    "detail": res_detail or ("ok" if not is_err else "error"),
                    "meta": rec.meta,
                },
                rec.snapshot_steps(),
            )
        except Exception:
            pass

    if raw_mcp is not None and isinstance(raw_mcp, dict) and "content" in raw_mcp:
        from . import mcp_media
        result_payload: dict[str, Any] = {
            "content": list(raw_mcp.get("content") or []),
            "isError": bool(is_err),
        }
        if version >= "2025-06-18" and isinstance(raw_mcp.get("structuredContent"), dict):
            result_payload["structuredContent"] = raw_mcp["structuredContent"]
        result_payload = mcp_media.enhance_federated_mcp_result(board, ctx, tool_name=name, result_payload=result_payload)
        return {"jsonrpc": "2.0", "id": req_id, "result": result_payload}

    if isinstance(obj, dict) and not is_err and "activeNotices" not in obj:
        try:
            active = mcp_fs_cache.BOARD_CACHE.get_active_notices(
                board, ctx.project, lambda: notices_store.list_active_notices(board.storage, project=ctx.project)
            )
            if active:
                obj = dict(obj)
                obj["activeNotices"] = notices_store.compact_notices(active)
        except Exception:
            pass
    res = mcp_catalog.format_tool_result(obj, is_error=is_err, protocol_version=version)
    return {"jsonrpc": "2.0", "id": req_id, "result": res}


# ── Federation Meta-Tools (Registered in mcp_catalog.py) ─────────────────────


def _resolve_visible_federation(hub: FederationHub, board: Any, ctx: Any) -> tuple[dict[str, Any], bool, bool, bool, str, bool, CatalogSnapshot, list[dict[str, Any]], dict[str, int], dict[str, str], set[str]]:
    settings = mcp_settings.get_store(board).get() if getattr(board, "dir", None) else mcp_settings._default_config()
    is_local = bool(getattr(ctx, "is_local", True))
    allow_remote = bool(settings.get("allowRemote", False))
    allow_remote_write = bool(settings.get("allowRemoteWrite", False))
    role = str(getattr(ctx, "role", "operator") or "operator")
    readonly = bool(getattr(ctx, "readonly", False))
    snap = hub.get_snapshot()
    vis_tools = hub.visible_tools(
        role=role,
        toolsets={"federation"},
        readonly=readonly,
        is_local=is_local,
        settings=settings,
    )
    vis_mcp_counts: dict[str, int] = {}
    vis_mcp_aliases: dict[str, str] = {}
    vis_agent_ids: set[str] = set()
    for item in vis_tools:
        spec = snap.tools_by_name.get(item["name"])
        if spec is None:
            continue
        if spec.kind == "mcp":
            vis_mcp_counts[spec.server_id] = vis_mcp_counts.get(spec.server_id, 0) + 1
            if spec.alias:
                vis_mcp_aliases[spec.server_id] = spec.alias
        elif spec.kind == "agent":
            vis_agent_ids.add(spec.server_id)
    for spec in snap.tools:
        if spec.kind == "mcp" and spec.server_id not in vis_mcp_aliases and spec.alias:
            vis_mcp_aliases[spec.server_id] = spec.alias
    return settings, is_local, allow_remote, allow_remote_write, role, readonly, snap, vis_tools, vis_mcp_counts, vis_mcp_aliases, vis_agent_ids


def exec_federated_servers_list(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    del args
    board = getattr(ctx, "board", None)
    if board is None:
        return {"ok": False, "error": "任务板未启动"}, True
    from . import collaboration_mcp
    hub = get_hub(board)
    reg = collaboration_mcp.get_mcp_registry(board)
    pool = mcp_upstream_pool.get_pool(reg)
    tel = pool.telemetry_all()
    (
        settings,
        is_local,
        allow_remote,
        allow_remote_write,
        role,
        readonly,
        _snap,
        _vis_tools,
        vis_mcp_counts,
        vis_mcp_aliases,
        _vis_agent_ids,
    ) = _resolve_visible_federation(hub, board, ctx)

    mcps = []
    local_only_mcps = []
    for s in reg.list_servers(include_builtin=False, include_secrets=False):
        if not s.get("enabled", True) or not s.get("exposeInGateway", False):
            continue
        sid = s["id"]
        alias = vis_mcp_aliases.get(sid) or _make_alias(str(s.get("gatewayAlias") or ""), sid)
        expose_rem = bool(s.get("exposeRemote", False))
        if not is_local and (not allow_remote or (not expose_rem and sid not in vis_mcp_counts)):
            local_only_mcps.append({
                "id": sid,
                "name": s["name"],
                "alias": alias,
                "timeoutSec": int(s.get("timeoutSec") or 45),
                "maxConcurrency": int(s.get("maxConcurrency") or 8),
                "exposeRemote": expose_rem,
                "callableRemotely": False,
                "blockedBy": "global_allow_remote_disabled" if not allow_remote else "server_expose_remote_disabled",
            })
            continue
        t = tel.get(sid) or {}
        instr = str((hub._caps_meta.get(sid) or {}).get("instructions") or "").strip()
        vis_cnt = vis_mcp_counts.get(sid, 0)
        row = {
            "id": sid,
            "name": s["name"],
            "alias": alias,
            "transport": s["transport"],
            "toolCount": max(int(s.get("toolCount") or 0), vis_cnt),
            "visibleToolCount": vis_cnt,
            "exposeRemote": expose_rem,
            "probeStatus": s.get("probeStatus", "idle"),
            "circuit": t.get("circuit", "closed"),
            "avgMs": t.get("avgMs", 0.0),
            "p95Ms": t.get("p95Ms", 0.0),
            "timeoutSec": int(s.get("timeoutSec") or 45),
            "maxConcurrency": int(s.get("maxConcurrency") or 8),
        }
        if instr:
            row["instructions"] = instr[:1200]
        mcps.append(row)

    agents = []
    for a in (hub.list_local_agents() if hub._has_exposed_local_agents() else ()):
        if not a.get("exposed"):
            continue
        ag_write = bool(a.get("allowWrite", True))
        if (role == "viewer" or readonly) and ag_write:
            continue
        if not is_local:
            if not allow_remote or not a.get("exposeRemote", False):
                continue
            if ag_write and not allow_remote_write:
                continue
        agents.append({
            "id": a["id"],
            "name": a["name"],
            "alias": a["alias"],
            "toolName": a["toolName"],
            "available": a["available"],
            "defaultModel": a["defaultModel"],
            "allowWrite": ag_write,
            "exposeRemote": bool(a.get("exposeRemote", False)),
        })

    scoped_summary = hub.summary(is_local=is_local, role=role, readonly=readonly, settings=settings)
    res: dict[str, Any] = {"ok": True, "mcps": mcps, "agents": agents, "summary": scoped_summary}
    if not is_local and role == "operator" and local_only_mcps:
        res["localOnlyMcps"] = local_only_mcps
        res["hint"] = (
            "网关全局开关「允许远程访问 (allowRemote)」未开启，外部 MCP 当前对远程会话不可调用；"
            "请在本机 Cockpit -> MCP 服务中开启 allowRemote=true。"
            if not allow_remote
            else "部分本地网关已开放服务未勾选「远程可调 (exposeRemote)」，因此对当前远程会话隐藏；"
            "如需远程调用，请在本机 Cockpit -> MCP 服务 -> 外部 MCP 中开启对应服务的 exposeRemote=true。"
        )
    return res, False


def exec_federated_tools_search(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    board = getattr(ctx, "board", None)
    if board is None:
        return {"ok": False, "error": "任务板未启动"}, True
    q = str(args.get("query") or "").strip().lower()
    srv_filter = str(args.get("server") or "").strip().lower()
    limit = max(1, min(60, int(args.get("limit") or 20)))
    hub = get_hub(board)
    _, _, _, _, _, _, snap, vis, _, _, _ = _resolve_visible_federation(hub, board, ctx)
    scored: list[tuple[int, dict[str, Any]]] = []
    tokens = [tok for tok in q.split() if tok]
    for item in vis:
        spec = snap.tools_by_name.get(item["name"])
        if spec is None:
            continue
        if srv_filter and srv_filter not in spec.server_id.lower() and srv_filter not in spec.alias.lower() and srv_filter not in spec.server_name.lower():
            continue
        hay = f"{spec.name} {spec.upstream_tool} {spec.server_name} {spec.description}".lower()
        if tokens:
            score = sum(3 if tok in spec.name.lower() else (1 if tok in hay else 0) for tok in tokens)
            if score <= 0:
                continue
        else:
            score = 1
        scored.append((score, {
            "name": spec.name,
            "kind": spec.kind,
            "server": spec.server_id,
            "serverName": spec.server_name,
            "upstreamTool": spec.upstream_tool,
            "readOnly": spec.read_only,
            "description": spec.description,
            "inputSchema": spec.input_schema,
        }))
    scored.sort(key=lambda x: (-x[0], x[1]["name"]))
    return {"ok": True, "total": len(scored), "items": [x[1] for x in scored[:limit]]}, False


def exec_federated_tool_call(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    board = getattr(ctx, "board", None)
    if board is None:
        return {"ok": False, "error": "任务板未启动"}, True
    srv_q = str(args.get("server") or "").strip().lower()
    tool_q = str(args.get("tool") or "").strip()
    targs = args.get("arguments") if isinstance(args.get("arguments"), dict) else {}
    timeout_override: float | None = None
    if args.get("timeoutSec") is not None:
        try:
            timeout_override = max(5.0, min(300.0, float(args.get("timeoutSec"))))
        except (TypeError, ValueError):
            timeout_override = None
    if not tool_q:
        return {"ok": False, "error": "缺少 tool 参数"}, True
    hub = get_hub(board)
    snap = hub.get_snapshot()
    spec = snap.tools_by_name.get(tool_q)
    if spec is None:
        for cand in snap.tools:
            if cand.upstream_tool == tool_q and (not srv_q or srv_q in (cand.server_id.lower(), cand.alias.lower(), cand.server_name.lower())):
                spec = cand
                break
    if spec is None:
        return {"ok": False, "error": f"未找到已开放的聚合工具: {tool_q}"}, True
    obj, is_err, raw_mcp = hub.execute_spec(spec, targs, ctx, timeout_override=timeout_override)
    if isinstance(raw_mcp, dict) and isinstance(raw_mcp.get("content"), list):
        images: list[dict[str, str]] = []
        for blk in raw_mcp["content"]:
            if (
                isinstance(blk, dict)
                and blk.get("type") == "image"
                and isinstance(blk.get("data"), str)
                and blk["data"]
            ):
                images.append({
                    "data": blk["data"],
                    "mimeType": str(blk.get("mimeType") or "image/png"),
                })
                if len(images) >= 8:
                    break
        if images:
            out_obj = dict(obj) if isinstance(obj, dict) else {"ok": not is_err}
            if isinstance(out_obj.get("content"), list):
                cleaned: list[Any] = []
                for blk in out_obj["content"]:
                    if isinstance(blk, dict) and blk.get("type") == "image" and isinstance(blk.get("data"), str):
                        cleaned.append({
                            "type": "image",
                            "mimeType": str(blk.get("mimeType") or "image/png"),
                            "bytes": len(blk["data"]),
                            "attached": True,
                        })
                    else:
                        cleaned.append(blk)
                out_obj["content"] = cleaned
            out_obj["_images"] = images
            return out_obj, is_err
    return obj, is_err


def exec_federated_agent_invoke(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    board = getattr(ctx, "board", None)
    if board is None:
        return {"ok": False, "error": "任务板未启动"}, True
    agent_q = str(args.get("agent") or "").strip().lower()
    if not agent_q:
        return {"ok": False, "error": "缺少 agent 参数"}, True
    hub = get_hub(board)
    snap = hub.get_snapshot()
    spec = None
    for cand in snap.tools:
        if cand.kind == "agent" and agent_q in (cand.server_id.lower(), cand.alias.lower(), cand.server_name.lower(), cand.name.lower()):
            spec = cand
            break
    if spec is None:
        return {"ok": False, "error": f"未找到已开放的本机 Agent: {agent_q}"}, True
    call_args = {k: v for k, v in args.items() if k != "agent"}
    obj, is_err, _ = hub.execute_spec(spec, call_args, ctx)
    return obj, is_err
