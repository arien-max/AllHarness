"""网关外部 MCP 统一管理 HTTP API（挂载在 `/_board/mcp/admin/external/*`）。

与多Agent协作、AI对话交接共用同一个 `CollabMcpRegistry` 注册中心，确保一次添加/适配、全局可用。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from . import api as board_api
from . import collaboration_mcp, gateway_turbo, mcp_auto_adapt, mcp_federation, mcp_upstream_pool


def _json_reply(status: int, data: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
    encoded = gateway_turbo.fast_json_bytes(data)
    return (
        status,
        {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "Content-Length": str(len(encoded)),
        },
        encoded,
    )


def _parse_body(body: bytes) -> dict[str, Any]:
    if len(body) > 262144:
        raise ValueError("请求体不能超过 256KB")
    obj = json.loads(body or b"{}")
    if not isinstance(obj, dict):
        raise ValueError("请求体必须为 JSON 对象")
    return obj


def _collect_discover_roots(board) -> tuple[Path | None, list[Path]]:
    repo_root = getattr(board, "repo_root", None)
    extra_roots: list[Path] = []
    try:
        for p in board.list_projects():
            rp = str((p or {}).get("rootPath") or "").strip()
            if rp:
                extra_roots.append(Path(rp))
    except Exception:
        pass
    return (Path(repo_root) if repo_root else None), extra_roots


def _enriched_servers(board, reg) -> list[dict[str, Any]]:
    servers = reg.list_servers(include_builtin=True, include_secrets=False)
    pool = mcp_upstream_pool.get_pool(reg)
    tel_map = pool.telemetry_all()
    hub = mcp_federation.get_hub(board)
    snap = hub.get_snapshot()
    fed_tools_by_srv: dict[str, list[str]] = {}
    for sp in snap.tools:
        if sp.kind == "mcp":
            fed_tools_by_srv.setdefault(sp.server_id, []).append(sp.name)
    for s in servers:
        sid = str(s.get("id") or "")
        if s.get("builtin"):
            continue
        t = tel_map.get(sid) or pool.telemetry_for(sid)
        caps_meta = hub._caps_meta.get(sid) or {}
        s["federation"] = {
            **t,
            "alias": s.get("gatewayAlias") or mcp_federation._make_alias("", sid),
            "exposedToolNames": fed_tools_by_srv.get(sid, []),
            "resourcesCount": len(caps_meta.get("resources") or []),
            "promptsCount": len(caps_meta.get("prompts") or []),
            "hasInstructions": bool(caps_meta.get("instructions")),
        }
    return servers


def handle_route(
    method: str,
    route: str,
    query: dict[str, list[str]],
    headers,
    body: bytes,
    is_local: bool,
    board,
) -> tuple[int, dict[str, str], bytes] | None:
    if not route.startswith("/_board/mcp/admin/external"):
        return None
    if board is None:
        return _json_reply(503, {"ok": False, "error": "任务板未启动"})

    auth = board_api.auth_context(headers, is_local, True, board=board)
    if not is_local or str((auth or {}).get("role") or "") != "operator":
        return _json_reply(403, {"ok": False, "error": "管理外部 MCP 服务器需要本机 operator 权限"})

    reg = collaboration_mcp.get_mcp_registry(board)

    try:
        if route == "/_board/mcp/admin/external/servers" and method in ("GET", "HEAD"):
            force = str((query.get("force") or ["0"])[0]).lower() in ("1", "true", "yes")
            payload_data = gateway_turbo.GLOBAL_CACHE.get_or_compute(
                "mcp_ext",
                ("servers", id(board)),
                lambda: {
                    "ok": True,
                    "servers": _enriched_servers(board, reg),
                    "federationSummary": mcp_federation.get_hub(board).summary(),
                    "localAgents": mcp_federation.get_hub(board).list_local_agents(),
                },
                ttl=5.0,
                swr=10.0,
                force=force,
            )
            return _json_reply(200, payload_data)

        if route == "/_board/mcp/admin/external/agents" and method in ("GET", "HEAD"):
            force = str((query.get("force") or ["0"])[0]).lower() in ("1", "true", "yes")
            payload_data = gateway_turbo.GLOBAL_CACHE.get_or_compute(
                "mcp_ext",
                ("agents", id(board)),
                lambda: {
                    "ok": True,
                    "agents": mcp_federation.get_hub(board).list_local_agents(),
                    "federationSummary": mcp_federation.get_hub(board).summary(),
                },
                ttl=5.0,
                swr=10.0,
                force=force,
            )
            return _json_reply(200, payload_data)

        if route == "/_board/mcp/admin/external/discover" and method in ("GET", "HEAD"):
            repo_root, extra_roots = _collect_discover_roots(board)
            discovered = reg.discover_local_configs(repo_root=repo_root, extra_roots=extra_roots)
            return _json_reply(200, {"ok": True, "discovered": discovered, "servers": _enriched_servers(board, reg)})

        if method != "POST":
            return _json_reply(405, {"ok": False, "error": "method not allowed"})

        gateway_turbo.DomainResponseCache.invalidate_for_write("/_board/mcp/admin/external")

        payload = _parse_body(body)

        if route == "/_board/mcp/admin/external/adapt":
            raw_input = str(payload.get("rawInput") or "").strip()
            overrides = {k: payload[k] for k in ("name", "transport", "url", "command", "args", "cwd", "headers", "env", "description", "autoAttach", "allowWrite", "timeoutSec") if k in payload}
            candidates = mcp_auto_adapt.parse_mcp_input(raw_input, overrides=overrides)
            do_probe = payload.get("probe", True) is not False
            do_save = bool(payload.get("save", False))
            timeout_sec = float(payload.get("timeoutSec") or 20.0)

            results: list[dict[str, Any]] = []
            saved: list[dict[str, Any]] = []
            for cand in candidates[:15]:
                ares = mcp_auto_adapt.auto_adapt_and_probe(cand, reg, probe=do_probe, timeout_sec=timeout_sec)
                results.append(ares)
                if do_save and (ares.get("ok") or not do_probe):
                    c = dict(ares.get("candidate") or cand)
                    c["adaptSteps"] = ares.get("adaptSteps") or []
                    saved_row = reg.save_server(c)
                    if ares.get("ok"):
                        reg._tool_cache[saved_row["id"]] = {
                            "status": "online",
                            "tools": list(ares.get("tools") or []),
                            "error": "",
                            "latencyMs": int(ares.get("latencyMs") or 0),
                            "at": time.time(),
                        }
                        saved_row = reg.get_server(saved_row["id"], include_secrets=False) or saved_row
                    saved.append(saved_row)

            any_ok = any(bool(r.get("ok")) for r in results)
            if saved:
                mcp_federation.on_registry_changed(board, "", notify=True)
            return _json_reply(200, {
                "ok": True,
                "probeOk": any_ok,
                "candidates": results,
                "saved": saved,
                "servers": _enriched_servers(board, reg),
                "federationSummary": mcp_federation.summary(board),
            })

        if route == "/_board/mcp/admin/external/save":
            saved_row = reg.save_server(payload)
            probe_res = None
            if payload.get("probe") and not payload.get("autoProbe"):
                probe_res = reg.probe_server(saved_row["id"], force=True, auto_adapt=True)
                saved_row = probe_res.get("server") or saved_row
            mcp_federation.on_registry_changed(board, saved_row["id"], notify=True)
            return _json_reply(200, {
                "ok": True,
                "server": saved_row,
                **({"probe": probe_res} if probe_res is not None else {}),
                "servers": _enriched_servers(board, reg),
                "federationSummary": mcp_federation.summary(board),
            })

        if route == "/_board/mcp/admin/external/delete":
            sid = str(payload.get("id") or payload.get("serverId") or "").strip()
            res = reg.delete_server(sid)
            mcp_federation.on_registry_changed(board, sid, notify=True)
            res["servers"] = _enriched_servers(board, reg)
            res["federationSummary"] = mcp_federation.summary(board)
            return _json_reply(200, {"ok": True, **res})

        if route == "/_board/mcp/admin/external/test":
            sid = str(payload.get("id") or payload.get("serverId") or "").strip()
            force = payload.get("force", True) is not False
            auto_adapt = payload.get("autoAdapt", True) is not False
            probe_res = reg.probe_server(sid, force=force, auto_adapt=auto_adapt)
            mcp_federation.on_registry_changed(board, "", notify=bool(probe_res.get("ok")))
            return _json_reply(200, {
                "ok": True,
                "probe": probe_res,
                "servers": _enriched_servers(board, reg),
                "federationSummary": mcp_federation.summary(board),
            })

        if route == "/_board/mcp/admin/external/expose":
            hub = mcp_federation.get_hub(board)
            target_ids: list[str] = []
            if payload.get("all"):
                target_ids = [s["id"] for s in reg.list_servers(include_builtin=False, include_secrets=False)]
            elif isinstance(payload.get("serverIds"), list):
                target_ids = [str(x).strip() for x in payload["serverIds"] if str(x).strip()]
            else:
                sid = str(payload.get("id") or payload.get("serverId") or "").strip()
                if not sid:
                    raise ValueError("缺少 serverId")
                target_ids = [sid]

            patch_keys = (
                "exposeInGateway", "exposeRemote", "gatewayAlias", "exposedTools", "blockedTools",
                "allowWrite", "keepWarm", "maxConcurrency", "healthCheckSec", "timeoutSec",
                "exposeResources", "exposePrompts",
            )
            updated_rows: list[dict[str, Any]] = []
            for tid in target_ids:
                existing = reg.get_server(tid, include_secrets=True)
                if not existing:
                    continue
                upd = dict(existing)
                for k in patch_keys:
                    if k in payload:
                        upd[k] = payload[k]
                saved_row = reg.save_server(upd)
                if saved_row.get("exposeInGateway") and saved_row.get("enabled", True) and (not saved_row.get("tools") or tid not in hub._caps_meta):
                    try:
                        full_srv = reg.get_server(tid, include_secrets=True)
                        if full_srv:
                            caps = mcp_upstream_pool.get_pool(reg).fetch_capabilities(
                                full_srv,
                                include_resources=full_srv.get("exposeResources", True) is not False,
                                include_prompts=full_srv.get("exposePrompts", True) is not False,
                                timeout_sec=12.0,
                            )
                            reg._tool_cache[tid] = {
                                "status": "online",
                                "tools": caps["tools"],
                                "error": "",
                                "latencyMs": 0,
                                "at": time.time(),
                            }
                            hub._caps_meta[tid] = {
                                "resources": caps.get("resources") or [],
                                "prompts": caps.get("prompts") or [],
                                "instructions": str(caps.get("instructions") or ""),
                            }
                    except Exception:
                        pass
                updated_rows.append(reg.get_server(tid, include_secrets=False) or saved_row)

            hub.rebuild_snapshot(notify=False)
            hub.poke_watchdog()
            from . import mcp_http
            notified = mcp_http.notify_tools_list_changed()
            return _json_reply(200, {
                "ok": True,
                "server": updated_rows[0] if len(updated_rows) == 1 else None,
                "updated": updated_rows,
                "notifiedSessions": notified,
                "servers": _enriched_servers(board, reg),
                "federationSummary": hub.summary(),
            })

        if route == "/_board/mcp/admin/external/heal":
            hub = mcp_federation.get_hub(board)
            pool = mcp_upstream_pool.get_pool(reg)
            target_ids = []
            if payload.get("all"):
                target_ids = [
                    s["id"] for s in reg.list_servers(include_builtin=False, include_secrets=False)
                    if s.get("enabled", True) and (s.get("exposeInGateway") or payload.get("includeUnexposed"))
                ]
            else:
                sid = str(payload.get("id") or payload.get("serverId") or "").strip()
                if not sid:
                    raise ValueError("缺少 serverId")
                target_ids = [sid]
            heal_results: list[dict[str, Any]] = []
            for tid in target_ids:
                srv_full = reg.get_server(tid, include_secrets=True)
                if not srv_full:
                    continue
                hres = pool.heal_server(srv_full, timeout_sec=min(20.0, float(srv_full.get("timeoutSec") or 20)))
                reg._tool_cache[tid] = {
                    "status": "online" if hres.get("ok") else "error",
                    "tools": hres.get("tools") or [],
                    "error": hres.get("error") or "",
                    "latencyMs": int(hres.get("latencyMs") or 0),
                    "at": time.time(),
                }
                if hres.get("ok"):
                    hub._caps_meta[tid] = {
                        "resources": hres.get("resources") or [],
                        "prompts": hres.get("prompts") or [],
                        "instructions": str(hres.get("instructions") or ""),
                    }
                heal_results.append(hres)
            hub.rebuild_snapshot(notify=False)
            from . import mcp_http
            notified = mcp_http.notify_tools_list_changed()
            return _json_reply(200, {
                "ok": True,
                "results": heal_results,
                "notifiedSessions": notified,
                "servers": _enriched_servers(board, reg),
                "federationSummary": hub.summary(),
            })

        if route == "/_board/mcp/admin/external/agents/expose":
            hub = mcp_federation.get_hub(board)
            hid = str(payload.get("id") or payload.get("harness") or "").strip()
            affected = 0
            if payload.get("all") and not hid:
                want_exposed = payload.get("exposed", True) is not False
                for ag in hub.list_local_agents():
                    if want_exposed:
                        if ag.get("installed") or ag.get("available"):
                            hub.agent_store.update_policy(ag["id"], payload)
                            affected += 1
                    elif ag.get("exposed"):
                        hub.agent_store.update_policy(ag["id"], payload)
                        affected += 1
            elif isinstance(payload.get("ids"), list) and not hid:
                seen_ids: set[str] = set()
                for raw_id in payload["ids"]:
                    tid = str(raw_id or "").strip()
                    if tid and tid not in seen_ids:
                        seen_ids.add(tid)
                        hub.agent_store.update_policy(tid, payload)
                        affected += 1
            else:
                hub.agent_store.update_policy(hid, payload)
                affected = 1
            hub.rebuild_snapshot(notify=False)
            from . import mcp_http
            notified = mcp_http.notify_tools_list_changed()
            return _json_reply(200, {
                "ok": True,
                "affectedCount": affected,
                "agents": hub.list_local_agents(),
                "notifiedSessions": notified,
                "federationSummary": hub.summary(),
            })

        if route == "/_board/mcp/admin/external/agents/test":
            hub = mcp_federation.get_hub(board)
            hid = str(payload.get("id") or payload.get("harness") or "").strip()
            prompt = str(payload.get("prompt") or "").strip()
            if not hid or not prompt:
                raise ValueError("缺少 id 或 prompt")
            from . import mcp_catalog, mcp_http
            ctx = mcp_http.ExecContext(
                board=board,
                queue=None,
                deploy_dispatch=None,
                internal_headers=mcp_http._internal_headers_for_role("operator"),
                is_local=True,
                role="operator",
                agent="mcp-hub-inspector",
                client_name="mcp-hub-inspector",
                version=mcp_http.SUPPORTED_PROTOCOLS[0],
                toolsets=set(mcp_catalog.ALL_TOOLSETS),
                readonly=False,
            )
            t0 = time.perf_counter()
            obj, is_err = mcp_federation.exec_federated_agent_invoke(
                {
                    "agent": hid,
                    "prompt": prompt,
                    "wait": payload.get("wait", True) is not False,
                    "timeoutSec": int(payload.get("timeoutSec") or 60),
                },
                ctx,
            )
            return _json_reply(200, {
                "ok": True,
                "result": obj,
                "isError": bool(is_err),
                "latencyMs": int((time.perf_counter() - t0) * 1000),
                "agents": hub.list_local_agents(),
            })

        if route == "/_board/mcp/admin/external/import":
            res = reg.import_servers(payload)
            imported = res.get("imported") or []
            should_probe = payload.get("probe") if "probe" in payload else (len(imported) == 1)
            if should_probe and imported:
                probes = []
                for row in imported[:5]:
                    sid = str((row or {}).get("id") or "")
                    if sid:
                        probes.append(reg.probe_server(sid, force=True, auto_adapt=True))
                res["probes"] = probes
            mcp_federation.on_registry_changed(board, "", notify=True)
            res["servers"] = _enriched_servers(board, reg)
            res["federationSummary"] = mcp_federation.summary(board)
            return _json_reply(200, {"ok": True, **res})

        if route == "/_board/mcp/admin/external/sniff-and-import":
            repo_root, extra_roots = _collect_discover_roots(board)
            res = reg.sniff_and_import_all(
                repo_root=repo_root,
                extra_roots=extra_roots,
                probe=payload.get("probe", True) is not False,
                update_existing=payload.get("updateExisting", True) is not False,
                probe_timeout_sec=float(payload.get("timeoutSec") or 10.0),
            )
            mcp_federation.on_registry_changed(board, "", notify=True)
            res["servers"] = _enriched_servers(board, reg)
            res["federationSummary"] = mcp_federation.summary(board)
            return _json_reply(200, {"ok": True, **res})

        if route == "/_board/mcp/admin/external/call":
            sid = str(payload.get("serverId") or payload.get("id") or "").strip()
            tool_name = str(payload.get("tool") or payload.get("name") or "").strip()
            arguments = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
            if not sid or not tool_name:
                raise ValueError("缺少 serverId 或 tool")
            t0 = time.perf_counter()
            if sid == collaboration_mcp.BUILTIN_SERVER_ID:
                from . import collaboration_tools, mcp_catalog
                t_obj = mcp_catalog.TOOLS_BY_NAME.get(tool_name)
                if t_obj is None:
                    raise ValueError(f"网关内置 MCP 不存在工具: {tool_name}")
                verr = mcp_catalog.validate_schema(arguments, t_obj.schema)
                if verr:
                    raise ValueError(f"参数校验失败: {verr}")
                ctx = collaboration_tools._CollabExecContext(
                    board,
                    agent="mcp-hub-inspector",
                    toolsets=set(mcp_catalog.ALL_TOOLSETS),
                    readonly=False,
                    collab_full_access=True,
                )
                res_obj, is_err = mcp_catalog.execute_tool(t_obj, arguments, ctx)
                text = json.dumps(res_obj, ensure_ascii=False, indent=2) if isinstance(res_obj, (dict, list)) else str(res_obj)
            else:
                text, is_err = reg.call_external_tool(sid, tool_name, arguments)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            return _json_reply(200, {
                "ok": True,
                "text": text,
                "isError": bool(is_err),
                "latencyMs": latency_ms,
            })

        return _json_reply(404, {"ok": False, "error": "unknown external MCP endpoint"})
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        return _json_reply(400, {"ok": False, "error": str(exc)})
    except RuntimeError as exc:
        return _json_reply(502, {"ok": False, "error": str(exc)})
