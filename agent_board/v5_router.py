"""HTTP route dispatcher for AllHarness v0.5.0 open-source competitiveness endpoints.

Mounts under ``/_board/api/v5/*`` and ``/_board/api/a2a/*`` while enforcing
strict direct-local ``operator`` authority on all state-mutating endpoints.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .api_auth import _json


def _parse_json(body: bytes) -> tuple[dict[str, Any] | None, tuple[int, dict, bytes] | None]:
    if not body:
        return {}, None
    try:
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            return None, _json(400, {"ok": False, "error": "JSON object required"})
        return data, None
    except Exception:
        return None, _json(400, {"ok": False, "error": "Invalid JSON body"})


def dispatch(
    method: str,
    route: str,
    query: dict[str, list[str]],
    headers: Any,
    body: bytes,
    auth: dict[str, Any],
    is_local: bool,
    board: Any,
) -> tuple[int, dict, bytes] | None:
    if not (route.startswith("/_board/api/v5/") or route.startswith("/_board/api/a2a/")):
        return None

    m = method.upper()
    role = str((auth or {}).get("role") or "")
    is_local_op = bool(is_local and role == "operator")
    repo_root = Path(getattr(board, "repo_root", ".") or ".").resolve()
    state_dir = Path(getattr(board, "dir", None) or (repo_root / "var" / "board")).resolve()

    if route == "/_board/api/v5/policy" and m in ("GET", "HEAD"):
        from . import project_policy
        pol = project_policy.load_project_policy(repo_root)
        return _json(200, {"ok": True, "policy": project_policy.serialize_policy(pol)})

    if route == "/_board/api/v5/cleanroom-check" and m in ("GET", "HEAD"):
        from . import project_policy
        return _json(200, project_policy.scan_host_coupling(Path(__file__).resolve().parent))

    if route == "/_board/api/v5/doctor" and m in ("GET", "HEAD"):
        from . import quickstart
        return _json(200, quickstart.run_doctor(repo_root))

    if route == "/_board/api/v5/sandbox/backends" and m in ("GET", "HEAD"):
        from . import sandbox_runner
        return _json(200, sandbox_runner.detect_backends())

    if route == "/_board/api/v5/otel/traces" and m in ("GET", "HEAD"):
        from . import otel_genai
        proj = str((query.get("project") or [""])[0] or "")
        try:
            lim = int((query.get("limit") or ["50"])[0] or 50)
        except ValueError:
            lim = 50
        return _json(200, otel_genai.build_otlp_traces_payload(board, project=proj, limit=lim))

    if route == "/_board/api/v5/routing/recommend" and m in ("GET", "HEAD"):
        from . import otel_genai
        kind = str((query.get("taskKind") or ["implement"])[0] or "implement")
        return _json(200, otel_genai.recommend_model_routing(kind, board=board))

    if route == "/_board/api/v5/provenance/verify" and m in ("GET", "HEAD"):
        from . import git_provenance
        rng = str((query.get("range") or ["HEAD"])[0] or "HEAD")
        res = git_provenance.verify_git_provenance(repo_root, commit_range=rng)
        return _json(200, res)

    if route == "/_board/api/v5/provenance/anchor" and m == "POST":
        if not is_local_op:
            return _json(403, {"ok": False, "error": "锚定 Git 证据需要本机 operator 权限"})
        payload, err = _parse_json(body)
        if err:
            return err
        assert payload is not None
        tid = payload.get("taskId") or payload.get("id")
        if not tid:
            return _json(400, {"ok": False, "error": "缺少 taskId"})
        from . import git_provenance
        res = git_provenance.anchor_attestation_to_git_notes(
            board.storage,
            int(tid),
            repo_root,
            target_commit=str(payload.get("commit") or "HEAD"),
            ssh_signing_key=str(payload.get("sshSigningKey") or ""),
        )
        return _json(200 if res.get("ok") else 400, res)

    if route == "/_board/api/v5/mcp-security/pins" and m in ("GET", "HEAD"):
        from . import mcp_security
        srv = str((query.get("server") or [""])[0] or "")
        return _json(200, {"ok": True, "pins": mcp_security.list_pins(state_dir, server_name=srv)})

    if route == "/_board/api/v5/mcp-security/scan" and m == "POST":
        if not is_local_op:
            return _json(403, {"ok": False, "error": "MCP 安全扫描需要本机 operator 权限"})
        payload, err = _parse_json(body)
        if err:
            return err
        assert payload is not None
        from . import mcp_security
        tools = payload.get("tools") if isinstance(payload.get("tools"), list) else []
        scan_res = mcp_security.scan_mcp_tools(tools)
        srv = str(payload.get("server") or "").strip()
        if srv and tools:
            pin_res = mcp_security.verify_or_pin_tools(state_dir, srv, tools)
            scan_res["pinCheck"] = pin_res
            if not pin_res.get("ok"):
                scan_res["ok"] = False
        return _json(200, scan_res)

    if route == "/_board/api/v5/mcp-security/virtual-token" and m == "POST":
        if not is_local_op:
            return _json(403, {"ok": False, "error": "签发虚拟凭据需要本机 operator 权限"})
        payload, err = _parse_json(body)
        if err:
            return err
        assert payload is not None
        from . import mcp_security
        res = mcp_security.CredentialBroker.issue_virtual_token(
            state_dir,
            provider_id=str(payload.get("providerId") or "default"),
            agent=str(payload.get("agent") or "agent"),
            task_id=int(payload.get("taskId") or 0),
            ttl_sec=int(payload.get("ttlSec") or 3600),
            max_calls=int(payload.get("maxCalls") or 200),
        )
        return _json(200, res)

    if route == "/_board/api/v5/benchmark/run" and m == "POST":
        if not is_local_op:
            return _json(403, {"ok": False, "error": "运行 MARB 基准测试需要本机 operator 权限"})
        payload, err = _parse_json(body)
        if err:
            return err
        assert payload is not None
        from . import marb_benchmark
        seed = int(payload.get("seed") or 42)
        return _json(200, marb_benchmark.run_marb_benchmark(seed=seed))

    if route == "/_board/api/a2a/agent-card" and m in ("GET", "HEAD"):
        from . import protocol_bridges
        host_hdr = headers.get("Host") if hasattr(headers, "get") else "127.0.0.1:8790"
        base_url = f"http://{host_hdr or '127.0.0.1:8790'}"
        return _json(200, protocol_bridges.build_a2a_agent_card(base_url=base_url, board=board))

    if route == "/_board/api/a2a/rpc" and m == "POST":
        payload, err = _parse_json(body)
        if err:
            return err
        assert payload is not None
        from . import protocol_bridges
        st, res = protocol_bridges.handle_a2a_rpc(payload, board=board, auth=auth, is_local=is_local)
        return _json(st, res)

    return _json(404, {"ok": False, "error": "unknown v5/a2a endpoint"})
