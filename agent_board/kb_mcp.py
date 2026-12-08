"""MCP tool, resource, and prompt definitions for AllHarness Self-Evolving Knowledge Base."""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import unquote

from . import extensions, kb_api, mcp_fs, mcp_settings
from .kb_store import CATEGORIES, GLOBAL_PROJECT, norm_project_key

KB_ROUTES: list[tuple[str, str, str, str]] = [
    ("GET", "/_board/api/kb/brief", "R", "Compact L0 knowledge base brief (<=300 tokens)"),
    ("GET", "/_board/api/kb/search", "R", "Hybrid BM25+trigram+graph search over project & global KB"),
    ("GET", "/_board/api/kb/entry", "R", "Fetch full L2 knowledge card bodies, links, and events"),
    ("GET", "/_board/api/kb/health", "R", "KB health score, SNR, lint issues, and actionable inbox"),
    ("GET", "/_board/api/kb/autonomy", "R", "KB autonomous governance status, mode, and recent events"),
    ("GET", "/_board/api/kb/graph", "R", "KB knowledge graph nodes and bi-temporal edges"),
    ("GET", "/_board/api/kb/overview", "R", "Operator KB overview with entries, runs, and snapshots"),
    ("GET", "/_board/api/kb/timeline", "R", "KB self-evolution event and curation timeline"),
    ("GET", "/_board/api/kb/config", "R", "KB storage, schedule, and autonomy configuration"),
    ("GET", "/_board/api/kb/wiki/tree", "R", "Project Wiki folder tree, freshness health, and graph"),
    ("GET", "/_board/api/kb/wiki/note", "R", "Read full Markdown or HTML Project Wiki note"),
    ("POST", "/_board/api/kb/propose", "P", "Contribute or corroborate a KB card"),
    ("POST", "/_board/api/kb/feedback", "P", "Vote useful, stale, or contradicted on a KB card"),
    ("POST", "/_board/api/kb/govern", "P", "Policy-enforced autonomous KB governance action"),
    ("POST", "/_board/api/kb/wiki/note/status", "P", "Update Wiki note freshness status"),
    ("POST", "/_board/api/kb/wiki/note/save", "W", "Create, update, or delete a Project Wiki note"),
    ("POST", "/_board/api/kb/wiki/synthesize", "W", "Synthesize Project Wiki and architecture diagram"),
    ("POST", "/_board/api/kb/heal", "W", "Start background KB self-heal job"),
    ("POST", "/_board/api/kb/curate", "W", "Run sleep-time KB curation"),
]

KB_RESOURCE_TEMPLATES: list[dict[str, Any]] = [
    {
        "uriTemplate": "allharness://kb/brief/{project}",
        "name": "Project KB L0 Brief",
        "description": "Ultra-compact L0 project & global knowledge brief (<=300 tokens)",
        "mimeType": "text/markdown",
    },
    {
        "uriTemplate": "allharness://kb/health/{project}",
        "name": "Project KB Health & Inbox",
        "description": "KB health score, SNR, lint diagnostics, and autonomous maintenance inbox",
        "mimeType": "application/json",
    },
]

KB_PROMPTS: list[dict[str, Any]] = [
    {
        "name": "kb_autonomous_maintain",
        "description": "Autonomous Agent KB maintenance loop (health -> verify stale -> merge dups -> fill gaps -> distill episodes).",
        "arguments": [
            {"name": "project", "description": "Target project key (optional; defaults to workspace project)", "required": False},
        ],
    },
]


def _resolve_project(args: dict[str, Any], ctx: Any) -> str:
    req = norm_project_key(str(args.get("project") or ""))
    role = str(getattr(ctx, "role", "") or "")
    token_meta = getattr(ctx, "token_meta", None) or {}
    if role == "project":
        tproj = norm_project_key(str(token_meta.get("project") or ""))
        if req and tproj and req != tproj:
            raise PermissionError(f"项目令牌仅限操作 {tproj}")
        return tproj or req or GLOBAL_PROJECT
    allowed = mcp_fs._token_allowed_projects(ctx)
    if req and req != GLOBAL_PROJECT and allowed and req not in allowed:
        raise PermissionError(f"令牌无权访问项目 {req}")
    if req:
        return req
    if allowed and len(allowed) == 1:
        return norm_project_key(allowed[0]) or GLOBAL_PROJECT
    return norm_project_key(str(getattr(ctx.board, "default_project", "") or "")) or GLOBAL_PROJECT


def _check_kb_enabled(ctx: Any) -> tuple[dict[str, Any], bool] | None:
    if not extensions.is_enabled("kb"):
        _, payload = extensions.disabled_response("kb")
        return payload, True
    if getattr(ctx, "board", None) is None:
        return {"ok": False, "error": "Board 未就绪"}, True
    return None


def _check_write_allowed(ctx: Any) -> tuple[dict[str, Any], bool] | None:
    if getattr(ctx, "readonly", False) or str(getattr(ctx, "role", "")) == "viewer":
        return {"ok": False, "error": "只读会话禁止修改知识库"}, True
    if not getattr(ctx, "is_local", True):
        cfg = mcp_settings.get_store(ctx.board).get() if getattr(ctx.board, "dir", None) else {}
        if not (cfg.get("allowRemote") and cfg.get("allowRemoteWrite")):
            return {"ok": False, "error": "网关未开启「允许远程修改本地文件」，禁止远程写入知识库"}, True
    return None


def _dispatch_kb(method: str, route: str, query: dict[str, list[str]], body_obj: dict[str, Any] | None, ctx: Any) -> tuple[dict[str, Any], bool]:
    err_res = _check_kb_enabled(ctx)
    if err_res is not None:
        return err_res
    role = str(getattr(ctx, "role", "") or "operator")
    is_local = bool(getattr(ctx, "is_local", True))
    auth: dict[str, Any] = {"role": role}
    if role == "project":
        auth["project"] = str((getattr(ctx, "token_meta", None) or {}).get("project") or "")
    # For remote operator tokens, kb_api requires is_local=True on operator-only POSTs only when remote write is enabled
    effective_local = is_local
    if not is_local and role == "operator":
        cfg = mcp_settings.get_store(ctx.board).get() if getattr(ctx.board, "dir", None) else {}
        if cfg.get("allowRemote") and cfg.get("allowRemoteWrite"):
            effective_local = True
    raw_body = json.dumps(body_obj or {}, ensure_ascii=False).encode("utf-8") if method == "POST" else b""
    status, _hdrs, raw = kb_api.dispatch(method, route, query, raw_body, auth, effective_local, ctx.board)
    try:
        obj = json.loads(raw.decode("utf-8")) if raw else {"ok": status < 400}
    except Exception:
        obj = {"ok": False, "error": "Invalid JSON from KB dispatcher", "status": status}
    return obj, (status >= 400 or obj.get("ok") is False)


def _exec_kb_brief(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    try:
        proj = _resolve_project(args, ctx)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}, True
    q: dict[str, list[str]] = {"project": [proj]}
    if args.get("maxTokens") is not None:
        q["maxTokens"] = [str(args["maxTokens"])]
    return _dispatch_kb("GET", "/_board/api/kb/brief", q, None, ctx)


def _exec_kb_search(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    try:
        proj = _resolve_project(args, ctx)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}, True
    q: dict[str, list[str]] = {"project": [proj]}
    for k, qk in (
        ("q", "q"),
        ("category", "category"),
        ("includeGlobal", "includeGlobal"),
        ("includeCandidates", "includeCandidates"),
        ("includeEpisodes", "includeEpisodes"),
        ("expandGraph", "expandGraph"),
        ("limit", "limit"),
    ):
        if k in args and args[k] is not None:
            v = args[k]
            q[qk] = ["1" if v else "0"] if isinstance(v, bool) else [str(v)]
    return _dispatch_kb("GET", "/_board/api/kb/search", q, None, ctx)


def _exec_kb_get(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    try:
        proj = _resolve_project(args, ctx)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}, True
    ids = [str(x).strip() for x in (args.get("ids") or []) if str(x).strip()]
    if not ids:
        return {"ok": False, "error": "ids 不能为空"}, True
    return _dispatch_kb("GET", "/_board/api/kb/entry", {"project": [proj], "ids": [",".join(ids)]}, None, ctx)


def _exec_kb_health(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    try:
        proj = _resolve_project(args, ctx)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}, True
    return _dispatch_kb("GET", "/_board/api/kb/autonomy", {"project": [proj]}, None, ctx)


def _exec_kb_graph(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    err_res = _check_kb_enabled(ctx)
    if err_res is not None:
        return err_res
    try:
        proj = _resolve_project(args, ctx)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}, True
    obj, is_err = _dispatch_kb("GET", "/_board/api/kb/graph", {"project": [proj]}, None, ctx)
    if is_err:
        return obj, True
    entry_id = str(args.get("entryId") or "").strip()
    if entry_id:
        edges = [e for e in (obj.get("edges") or []) if e.get("from") == entry_id or e.get("to") == entry_id]
        nbr_ids = {entry_id} | {e["from"] for e in edges} | {e["to"] for e in edges}
        nodes = [n for n in (obj.get("nodes") or []) if n.get("id") in nbr_ids]
        obj["nodes"] = nodes
        obj["edges"] = edges
    return obj, False


def _exec_kb_contribute(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    w_err = _check_write_allowed(ctx)
    if w_err is not None:
        return w_err
    try:
        proj = _resolve_project(args, ctx)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}, True
    payload = {**args, "project": proj, "actor": str(getattr(ctx, "agent", "") or "mcp-agent"), "harness": str(args.get("harness") or "mcp")}
    return _dispatch_kb("POST", "/_board/api/kb/propose", {}, payload, ctx)


def _exec_kb_feedback(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    w_err = _check_write_allowed(ctx)
    if w_err is not None:
        return w_err
    try:
        proj = _resolve_project(args, ctx)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}, True
    payload = {**args, "project": proj, "actor": str(getattr(ctx, "agent", "") or "mcp-agent"), "harness": str(args.get("harness") or "mcp")}
    return _dispatch_kb("POST", "/_board/api/kb/feedback", {}, payload, ctx)


def _exec_kb_govern(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    act = str(args.get("action") or "inbox").strip().lower()
    if act not in ("inbox", "snapshots"):
        w_err = _check_write_allowed(ctx)
        if w_err is not None:
            return w_err
    try:
        proj = _resolve_project(args, ctx)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}, True
    payload = {**args, "project": proj, "actor": str(getattr(ctx, "agent", "") or "mcp-agent"), "harness": "mcp"}
    return _dispatch_kb("POST", "/_board/api/kb/govern", {}, payload, ctx)


def _exec_kb_wiki_tree(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    try:
        proj = _resolve_project(args, ctx)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}, True
    return _dispatch_kb("GET", "/_board/api/kb/wiki/tree", {"project": [proj]}, None, ctx)


def _exec_kb_wiki_read(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    try:
        proj = _resolve_project(args, ctx)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}, True
    nid = str(args.get("id") or "").strip()
    if not nid:
        return {"ok": False, "error": "缺少笔记 id"}, True
    return _dispatch_kb("GET", "/_board/api/kb/wiki/note", {"project": [proj], "id": [nid]}, None, ctx)


def _exec_kb_wiki_write(args: dict[str, Any], ctx: Any) -> tuple[dict[str, Any], bool]:
    w_err = _check_write_allowed(ctx)
    if w_err is not None:
        return w_err
    try:
        proj = _resolve_project(args, ctx)
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}, True
    act = str(args.get("action") or "status").strip().lower()
    actor = str(getattr(ctx, "agent", "") or "mcp-agent")
    payload = {**args, "project": proj, "actor": actor}
    if act == "status":
        return _dispatch_kb("POST", "/_board/api/kb/wiki/note/status", {}, payload, ctx)
    if act == "save":
        return _dispatch_kb("POST", "/_board/api/kb/wiki/note/save", {}, payload, ctx)
    if act == "synthesize":
        return _dispatch_kb("POST", "/_board/api/kb/wiki/synthesize", {}, payload, ctx)
    if act == "audit_freshness":
        return _dispatch_kb("POST", "/_board/api/kb/wiki/freshness", {}, payload, ctx)
    return {"ok": False, "error": f"未知 wiki 操作: {act}"}, True


def build_mcp_tools(Tool, R, P, W, _schema, _str, _int, _bool, _arr, _ann) -> list[Any]:
    """Build all Self-Evolving Knowledge Base MCP tools under the `kb` toolset."""
    return [
        Tool(
            "kb_brief", "KB L0 Compact Brief", "kb",
            "Fetch ultra-compact L0 project & global knowledge brief (<=300 tokens: habits, hotspots, backtest workflows, key rules).",
            _schema({"project": _str(max_len=80), "maxTokens": _int(minimum=120, maximum=600)}),
            R, _ann(read_only=True, idempotent=True), ("custom", _exec_kb_brief),
        ),
        Tool(
            "kb_search", "Search Knowledge Base", "kb",
            "Hybrid BM25+trigram+graph-augmented search over project & global KB (returns L1 summaries and replacement redirects).",
            _schema({
                "q": _str(max_len=200),
                "project": _str(max_len=80),
                "category": _str(enum=list(CATEGORIES)),
                "includeGlobal": _bool(),
                "includeCandidates": _bool(),
                "includeEpisodes": _bool(),
                "expandGraph": _bool(),
                "limit": _int(minimum=1, maximum=30),
            }),
            R, _ann(read_only=True, idempotent=True), ("custom", _exec_kb_search),
        ),
        Tool(
            "kb_get", "Get Full KB Cards (L2)", "kb",
            "Fetch full L2 card bodies, bi-temporal links, and audit events for specific IDs returned by kb_search.",
            _schema({"ids": _arr(_str(min_len=1, max_len=64), min_items=1, max_items=10), "project": _str(max_len=80)}, "ids"),
            R, _ann(read_only=True, idempotent=True), ("custom", _exec_kb_get),
        ),
        Tool(
            "kb_health", "KB Health, Autonomy & Inbox", "kb",
            "Inspect KB health score (0-100), SNR, lint diagnostics, autonomy mode, reactive scheduler state, and actionable inbox.",
            _schema({"project": _str(max_len=80)}),
            R, _ann(read_only=True, idempotent=True), ("custom", _exec_kb_health),
        ),
        Tool(
            "kb_graph", "Inspect KB Knowledge Graph", "kb",
            "Inspect KB nodes and bi-temporal edges (optionally filtered to 1-hop neighborhood of entryId).",
            _schema({"project": _str(max_len=80), "entryId": _str(max_len=64)}),
            R, _ann(read_only=True, idempotent=True), ("custom", _exec_kb_graph),
        ),
        Tool(
            "kb_contribute", "Contribute / Corroborate KB Card", "kb",
            "Contribute or corroborate a reusable user habit, hotspot, backtest workflow, architecture rule, or pitfall fix (auto-deduped & quality-gated).",
            _schema({
                "category": _str(enum=[c for c in CATEGORIES if c != "episode"]),
                "title": _str(min_len=2, max_len=120),
                "summary": _str(min_len=2, max_len=240),
                "body": _str(max_len=2400),
                "project": _str(max_len=80),
                "scope": _str(enum=["project", "global"]),
                "tags": _arr(_str(min_len=1, max_len=40), max_items=15),
                "fileRefs": _arr(_str(min_len=1, max_len=180), max_items=15),
                "evidence": _arr(_str(min_len=1, max_len=180), max_items=15),
                "fromGap": _str(max_len=200),
                "harness": _str(max_len=40),
            }, "category", "title", "summary"),
            P, _ann(), ("custom", _exec_kb_contribute),
        ),
        Tool(
            "kb_feedback", "Vote KB Card Usefulness or Staleness", "kb",
            "Vote useful, stale, or contradicted on a KB card to drive autonomous promotion and staleness detection.",
            _schema({
                "id": _str(min_len=1, max_len=64),
                "vote": _str(enum=["useful", "stale", "contradicted"]),
                "note": _str(max_len=180),
                "project": _str(max_len=80),
                "harness": _str(max_len=40),
            }, "id", "vote"),
            P, _ann(), ("custom", _exec_kb_feedback),
        ),
        Tool(
            "kb_govern", "Autonomous KB Governance", "kb",
            "Execute policy-enforced KB self-governance: inbox, verify, promote, archive, merge, link, unlink, gap_draft, gap_resolve, lint, trim_episodes, distill_episodes, snapshots (plus operator-only heal, curate, move_scope, prune_ghost_projects, rollback).",
            _schema({
                "action": _str(enum=[
                    "inbox", "verify", "promote", "archive", "merge", "link", "unlink",
                    "gap_draft", "gap_resolve", "lint", "heal", "curate",
                    "trim_episodes", "distill_episodes", "move_scope", "prune_ghost_projects",
                    "snapshots", "rollback",
                ]),
                "project": _str(max_len=80),
                "id": _str(max_len=64),
                "intoId": _str(max_len=64),
                "targetProject": _str(max_len=80),
                "verdict": _str(enum=["fresh", "update", "deprecate"]),
                "rel": _str(enum=["related", "shares_file", "supersedes", "depends_on", "contradicts", "fixes", "derived_from"]),
                "query": _str(max_len=200),
                "resolveAction": _str(enum=["dismiss", "fill", "reopen"]),
                "entryId": _str(max_len=64),
                "summary": _str(max_len=240),
                "body": _str(max_len=2400),
                "fileRefs": _arr(_str(min_len=1, max_len=180), max_items=15),
                "reason": _str(max_len=200),
                "snapshotId": _str(max_len=64),
                "apply": _bool(),
                "dryRun": _bool(),
                "all": _bool(),
            }, "action"),
            P, _ann(open_world=False), ("custom", _exec_kb_govern),
        ),
        Tool(
            "kb_wiki_tree", "List Project Wiki Tree", "kb",
            "Inspect Project Wiki folder tree, note freshness, git/KB drift status, and backlink graph.",
            _schema({"project": _str(max_len=80)}),
            R, _ann(read_only=True, idempotent=True), ("custom", _exec_kb_wiki_tree),
        ),
        Tool(
            "kb_wiki_read", "Read Project Wiki Note", "kb",
            "Read full Markdown or HTML content and backlinks of a Project Wiki note.",
            _schema({"id": _str(min_len=1, max_len=64), "project": _str(max_len=80)}, "id"),
            R, _ann(read_only=True, idempotent=True), ("custom", _exec_kb_wiki_read),
        ),
        Tool(
            "kb_wiki_write", "Update or Synthesize Project Wiki", "kb",
            "Flag Wiki note staleness (project token allowed for stale) or save/synthesize/audit Wiki notes (operator).",
            _schema({
                "action": _str(enum=["status", "save", "synthesize", "audit_freshness"]),
                "project": _str(max_len=80),
                "id": _str(max_len=64),
                "folder": _str(max_len=40),
                "title": _str(max_len=120),
                "summary": _str(max_len=240),
                "content": _str(max_len=64000),
                "format": _str(enum=["md", "html"]),
                "fileRefs": _arr(_str(min_len=1, max_len=180), max_items=20),
                "tags": _arr(_str(min_len=1, max_len=40), max_items=15),
                "freshness": _str(enum=["fresh", "aging", "stale", "deprecated"]),
                "reason": _str(max_len=200),
                "mode": _str(enum=["auto", "provider", "structural"]),
                "incremental": _bool(),
            }, "action"),
            P, _ann(), ("custom", _exec_kb_wiki_write),
        ),
    ]


def read_resource(uri: str, ctx: Any) -> dict[str, Any] | None:
    if uri.startswith("allharness://kb/brief/"):
        proj = unquote(uri[len("allharness://kb/brief/") :]).strip() or GLOBAL_PROJECT
        obj, is_err = _exec_kb_brief({"project": proj}, ctx)
        if is_err:
            return None
        return {"uri": uri, "mimeType": "text/markdown", "text": str(obj.get("markdown") or "")}
    if uri.startswith("allharness://kb/health/"):
        proj = unquote(uri[len("allharness://kb/health/") :]).strip() or GLOBAL_PROJECT
        obj, is_err = _exec_kb_health({"project": proj}, ctx)
        if is_err:
            return None
        return {"uri": uri, "mimeType": "application/json", "text": json.dumps(obj, ensure_ascii=False)}
    return None


def get_prompt(name: str, arguments: dict[str, Any], _role: str) -> dict[str, Any] | None:
    if name != "kb_autonomous_maintain":
        return None
    proj = str((arguments or {}).get("project") or "<project>")
    text = (
        f"Run the AllHarness Autonomous KB Maintenance Loop for project '{proj}':\n"
        "1. Call `kb_govern(action='inbox', project=...)` to inspect health score, SNR, stale cards, duplicates, gaps, and distillable episodes.\n"
        "2. For any `stale` card, read its `fileRefs` via `fs_read` or git diff, then call `kb_govern(action='verify', id=..., verdict='fresh|update|deprecate')`.\n"
        "3. For duplicate pairs, call `kb_govern(action='merge', id=..., intoId=...)` (creates automatic snapshot).\n"
        "4. For high-value zero-hit gaps, call `kb_govern(action='gap_draft', query=...)` and contribute a verified card via `kb_contribute(..., fromGap=...)`, or dismiss noise via `kb_govern(action='gap_resolve', ...)`.\n"
        "5. If `distillableEpisodes` is true, call `kb_govern(action='distill_episodes')` and review created candidates."
    )
    return {
        "description": "Autonomous Agent KB maintenance loop",
        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
    }
