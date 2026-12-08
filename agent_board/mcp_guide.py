"""Dynamic role-aware instructions, quick-guide, and playbook builders for AllHarness MCP."""
from __future__ import annotations

from typing import Any

from . import mcp_fs, mcp_settings, notices_store

PLAYBOOK_TOPICS = ("all", "dev", "audit", "edit", "verify", "deploy", "multi_agent", "federation", "visual", "kb")

_MINIMAL_HEADER = (
    "AllHarness Gateway MCP. Call `gateway_overview` first; "
    "call `gateway_guide` or read `allharness://guide/playbook` for full workflow rules."
)


def _load_settings_safe(board: Any, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    if isinstance(settings, dict):
        return settings
    if board is not None and getattr(board, "dir", None):
        try:
            return mcp_settings.get_store(board).get()
        except Exception:
            pass
    return mcp_settings._default_config()


def _effective_mode(*, role: str, readonly: bool) -> str:
    if readonly or role == "viewer":
        return "read_only_audit"
    if role == "project":
        return "project_collaboration"
    return "read_write_dev"


def collect_session_projects(
    board: Any,
    *,
    role: str,
    is_local: bool,
    readonly: bool,
    token_meta: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return privacy-safe authorized projects (`key`, `name`, `writable`) without local root paths."""
    cfg = _load_settings_safe(board, settings)
    if board is None:
        return []
    try:
        raw_projects = mcp_fs._list_registered_projects(board)
    except Exception:
        return []

    allow_list: set[str] = set()
    if isinstance(token_meta, dict):
        projs = token_meta.get("projects")
        if isinstance(projs, list):
            allow_list = {str(p).strip() for p in projs if str(p).strip()}

    store = None
    if getattr(board, "dir", None):
        try:
            store = mcp_settings.get_store(board)
        except Exception:
            store = None

    remote_write_ok = bool(cfg.get("allowRemote")) and bool(cfg.get("allowRemoteWrite"))
    out: list[dict[str, Any]] = []
    for item in raw_projects:
        key = str(item.get("key") or "").strip()
        if not key:
            continue
        if allow_list and key not in allow_list:
            continue
        pol = store.project_policy(key) if store is not None else {"enabled": True, "writable": False}
        if not bool(pol.get("enabled", True)):
            continue
        writable = (
            (not readonly)
            and (role == "operator")
            and bool(pol.get("writable", False))
            and (bool(is_local) or remote_write_ok)
        )
        out.append({
            "key": key,
            "name": str(item.get("name") or key),
            "writable": writable,
        })
    return out


def _format_projects_line(projects: list[dict[str, Any]]) -> str:
    if not projects:
        return "none"
    head = [f"{p['key']}({'writable' if p['writable'] else 'read-only'})" for p in projects[:8]]
    if len(projects) > 8:
        head.append(f"+{len(projects) - 8} more")
    return ", ".join(head)


def _notices_block(board: Any, project: str = "") -> str:
    if board is None or getattr(board, "storage", None) is None:
        return ""
    try:
        active = notices_store.list_active_notices(board.storage, project=project)
        return notices_store.format_notices_prompt(active) or ""
    except Exception:
        return ""


def build_initialize_instructions(
    board: Any,
    *,
    role: str = "operator",
    is_local: bool = True,
    toolsets: set[str] | tuple[str, ...] | list[str] | None = None,
    readonly: bool = False,
    project: str = "",
    token_meta: dict[str, Any] | None = None,
    settings: dict[str, Any] | None = None,
) -> str:
    """Build role-aware, project-aware, session-tailored MCP initialize.instructions."""
    cfg = _load_settings_safe(board, settings)
    custom = mcp_settings._clean_custom_instructions(cfg.get("customInstructions"))
    notices = _notices_block(board, project=project)

    if not bool(cfg.get("autoInstructions", True)):
        parts = [_MINIMAL_HEADER]
        if custom:
            parts.append(f"## Custom Gateway Instructions\n{custom}")
        if notices:
            parts.append(notices)
        return "\n\n".join(parts)

    mode = _effective_mode(role=role, readonly=readonly)
    iso = str(cfg.get("isolationMode") or "smart").strip().lower()
    if iso not in ("smart", "always", "direct"):
        iso = "smart"
    projects = collect_session_projects(
        board, role=role, is_local=is_local, readonly=readonly, token_meta=token_meta, settings=cfg
    )
    ts_str = ", ".join(sorted(str(t) for t in toolsets)) if toolsets else "default"
    locality = "local" if is_local else "remote"
    mode_label = {
        "read_only_audit": "Read-Only Audit & Analysis",
        "project_collaboration": "Project Board Collaboration",
        "read_write_dev": "Read-Write Development",
    }[mode]

    lines = [
        "# AllHarness Gateway MCP — Session Guide",
        f"- **Session**: role=`{role}` ({locality}) | mode=`{mode_label}` | isolation=`{iso}` | toolsets=`{ts_str}` (adjust via `gateway_toolsets`)",
        f"- **Authorized Projects**: {_format_projects_line(projects)}",
        "- **First Step**: Call `gateway_overview` first (returns live Board, locks, notices, and structured `guide`). For detailed rules call `gateway_guide(topic=...)` or read `allharness://guide/playbook`.",
    ]

    if mode == "read_only_audit":
        lines.extend([
            "",
            "## Standardized Read-Only Audit Workflow",
            "1. **Orient**: `gateway_overview` -> `project_info` -> `context_pack` / `code_symbols(outline|definition|references)` / `fs_find` / `fs_search` / ranged `fs_read` (max 400 lines/call; never blind-read huge files).",
            "2. **Inspect**: `git_status`, `git_diff`, `git_log`, `git_show`, `env_diagnose`, `page_observe`, `local_http_probe`, and `quant_audit_code`/`quant_audit_metrics`/`quant_evidence_card`.",
            "3. **Evidence & Compatibility**: Cite exact `file:line` and tag conclusions by evidence tier (`实测 > 日志 > 代码推断 > 猜测`). Keep existing workflows backward-compatible. Do not invoke write or deploy tools in read-only mode.",
        ])
    else:
        iso_hint = {
            "smart": "low-impact single-file edits write directly; high-impact or overlapping edits auto-isolate into a worktree (`git_commit` -> `worktree_integrate(mode='auto', cleanup=True)` -> `task_close`). Call `worktree_advise` before broad edits; watch `worktree_radar` for early conflicts.",
            "always": "all file edits isolate into a task worktree; finish with `git_commit` -> `worktree_integrate(mode='auto', cleanup=True)` -> `task_close`.",
            "direct": "edits write in-place on the claimed scope; use `worktree_create` manually if parallel isolation is needed.",
        }[iso]
        lines.extend([
            "",
            "## Standardized Development Lifecycle",
            "1. **Orient**: `gateway_overview` -> `project_info` -> `context_pack` / `code_symbols` / `fs_find` / `fs_search` / ranged `fs_read` or parallel `fs_read_batch` / `fs_stat` (save `sha256`; never blind-read huge files).",
            "2. **Coordinate**: Run `task_check(scope=...)` then `task_claim(title, scope)` before editing; pass `taskId` when running concurrent subagents under the same task.",
            "3. **Surgical CAS & Atomic Edit**: Use `fs_edit` / `fs_multi_edit` (pass `expectedSha256`; supports `matchMode`, `dryRun`, `autoRebase=True` for disjoint concurrent edits), `fs_patch` (Unified/Codex patch), `fs_tx_apply` (multi-file WAL transaction), or `fs_stream_read`/`fs_stream_write` for large/binary files. Use `mcp_batch` for single-RTT parallel fan-out and `mcp_task(submit_dag)` for resumable multi-step pipelines. Keep single files <=2200 lines; never touch `.keys`, `secrets.local.env`, `.git`, `frontend/dist`, `backups`, or production DB DML.",
            f"4. **Isolation (`{iso}`)**: {iso_hint}",
            "5. **Verify**: Run `project_check` (`audit_gate`, `unittest`, `pytest`, `node_test`, `mvn_test`, `cockpit_selftest`; use `background=true` + `job_status` for long runs). Verify UI via `dev_service` + `page_observe`/`page_interact`/`visual_diff`/`local_http_probe` on isolated verification ports (never protected prod ports).",
            "6. **Visual Delivery to User**: For screenshots, 3D renders, or UI checks, use `screen_capture(mode='desktop'|'window'|'browser', preset='agent', format='auto')` (bypasses Sunlogin `OrayPrivacyWnd` black screens; auto-inlines sharp <=180KB images for verified CLI clients while publishing signed HTTPS `markdown` + `galleryUrl`).",
            "7. **High-Speed File Transfer & Multi-Project**: Use `project_use(project)` to switch active session project, `fs_search(projects=[...])` for 1-RTT cross-project search, `fs_stream_write(action='put')` for 1-RTT small files, and `fs_transfer` (`download_url`/`upload_url`/`sync_manifest`/`bundle_*`) for zero-token large file/bundle transfer.",
            "8. **Telemetry & Lean Preset**: Connect with `?preset=claude` (or `gateway_toolsets(preset='claude')`) to cut schema overhead ~75%; inspect bottlenecks via `mcp_tool_health(format='one_liner')`.",
            "9. **Commit & Deploy**: `git_status` -> `git_diff` -> `git_commit(paths=[ONLY yours])` or `git_ship` -> `task_verify` -> `task_release`/`task_close` (or `task_handoff`/`workflow_advance`). For builds/deploys always use `deploy_guide` -> `deploy_request` -> `deploy_request_status` -> `deploy_verify` (never bypass `audit_gate`).",
            "10. **Evidence & Troubleshooting**: Tag conclusions by evidence tier (`实测 > 日志 > 代码推断 > 猜测`). On MCP errors check `mcp_errors_list` and record reusable fixes via `mcp_error_report`.",
        ])

    try:
        from . import mcp_federation
        fed_tools = mcp_federation.visible_federated_tools(
            board, role=role, toolsets=toolsets, readonly=readonly, is_local=is_local, settings=cfg
        )
        if fed_tools:
            hub = mcp_federation.get_hub(board)
            snap = hub.get_snapshot()
            vis_names = {t["name"] for t in fed_tools}
            by_grp: dict[str, int] = {}
            vis_srv_ids: set[str] = set()
            for sp in snap.tools:
                if sp.name in vis_names:
                    lbl = f"{sp.server_name} (`{'agent_' + sp.alias + '__ask' if sp.kind == 'agent' else 'mcp_' + sp.alias + '__*'}`)"
                    by_grp[lbl] = by_grp.get(lbl, 0) + 1
                    if sp.kind == "mcp":
                        vis_srv_ids.add(sp.server_id)
            grp_str = ", ".join(f"{k} [{v}]" for k, v in list(by_grp.items())[:12])
            lines.extend([
                "",
                "## Federated Local MCPs & Local Agents",
                f"This gateway aggregates {len(fed_tools)} exposed local MCP / agent tool(s): {grp_str}.",
                "Use `federated_servers_list` or `federated_tools_search` to discover capabilities, or call `mcp_<alias>__*` / `agent_<alias>__ask` directly.",
            ])
            instr_map = hub.server_instructions_map(vis_srv_ids)
            if instr_map:
                lines.append("")
                lines.append("### Upstream MCP Guidance")
                for _, (sname, s_instr) in list(instr_map.items())[:4]:
                    snippet = " ".join(s_instr.split())[:600]
                    lines.append(f"- **{sname}**: {snippet}")
    except Exception:
        pass

    if custom:
        lines.extend(["", "## Custom Gateway Instructions", custom])
    if notices:
        lines.extend(["", notices])
    return "\n".join(lines)


def build_quick_guide(board: Any, ctx: Any) -> dict[str, Any]:
    """Compact structured quick-guide embedded in gateway_overview."""
    cfg = _load_settings_safe(board)
    role = str(getattr(ctx, "role", "operator") or "operator")
    is_local = bool(getattr(ctx, "is_local", False))
    readonly = bool(getattr(ctx, "readonly", False))
    mode = _effective_mode(role=role, readonly=readonly)
    iso = str(cfg.get("isolationMode") or "smart").strip().lower()
    projects = collect_session_projects(
        board,
        role=role,
        is_local=is_local,
        readonly=readonly,
        token_meta=getattr(ctx, "token_meta", None),
        settings=cfg,
    )
    can_write = (mode != "read_only_audit") and any(p["writable"] for p in projects)
    custom = mcp_settings._clean_custom_instructions(cfg.get("customInstructions"))

    if mode == "read_only_audit":
        workflow = [
            "1. Call project_info(project) to inspect stack, git branch, and writable policy.",
            "2. Locate code with context_pack, code_symbols, fs_find, and fs_search before reading.",
            "3. Read bounded ranges with fs_read(startLine, endLine) (<=400 lines per call).",
            "4. Inspect git/env/UI with git_status, git_diff, git_log, env_diagnose, page_observe, quant_audit_*.",
            "5. Report findings with exact file:line citations and evidence tier (实测 > 日志 > 代码推断 > 猜测).",
        ]
        tool_map = {
            "orient": ["gateway_overview", "project_info", "context_pack", "projects_list"],
            "search": ["code_symbols", "fs_find", "fs_search", "fs_read"],
            "inspect": ["git_status", "git_diff", "git_log", "git_show", "env_diagnose"],
            "observe": ["page_observe", "local_http_probe", "artifact_list", "e2e_diagnose"],
            "quant": ["quant_audit_code", "quant_audit_metrics", "quant_evidence_card"],
            "federation": ["federated_servers_list", "federated_tools_search", "federated_tool_call", "federated_agent_invoke"],
            "guide": ["gateway_guide", "shared_context", "mcp_errors_list"],
        }
    else:
        workflow = [
            "1. Orient: project_info + context_pack / code_symbols / fs_find / fs_search / fs_read_batch / fs_stat (save sha256).",
            "2. Coordinate: task_check(scope) -> task_claim(title, scope); pass taskId for concurrent subagents.",
            "3. Edit: fs_edit / fs_multi_edit (autoRebase=True), fs_patch, fs_tx_apply (WAL), or fs_stream_write; batch via mcp_batch / mcp_task(submit_dag).",
            "4. Verify: project_check(audit_gate / tests) + dev_service / page_observe on isolated verification ports.",
            "5. Ship: git_diff -> git_commit(paths=[yours]) -> worktree_integrate(if isolated) -> task_verify -> task_release.",
            "6. Deploy: deploy_guide -> deploy_request -> deploy_request_status -> deploy_verify.",
        ]
        tool_map = {
            "orient": ["gateway_overview", "project_info", "context_pack", "code_symbols", "fs_read"],
            "coordinate": ["task_check", "task_claim", "task_acquire_lock", "task_verify", "task_release", "task_close"],
            "edit": ["fs_edit", "fs_multi_edit", "fs_write", "code_rename_symbol"],
            "verify": ["project_check", "dev_service", "page_observe", "page_interact", "visual_diff", "local_http_probe"],
            "visual_and_media": ["screen_windows_list", "screen_capture", "media_publish", "media_inspect_crop", "media_gallery_feedback"],
            "git_and_worktree": ["git_status", "git_diff", "git_commit", "git_ship", "worktree_integrate"],
            "deploy": ["deploy_guide", "deploy_request", "deploy_request_status", "deploy_verify"],
            "multi_agent": ["mesh_dispatch", "mesh_send", "mesh_reply", "mesh_wait", "task_handoff", "workflow_advance"],
            "federation": ["federated_servers_list", "federated_tools_search", "federated_tool_call", "federated_agent_invoke"],
            "kb": ["kb_brief", "kb_search", "kb_get", "kb_health", "kb_contribute", "kb_feedback", "kb_govern"],
        }

    guide: dict[str, Any] = {
        "mode": mode,
        "isolationMode": iso,
        "canWrite": can_write,
        "authorizedProjects": projects,
        "goldenWorkflow": workflow,
        "toolMap": tool_map,
        "hardRules": [
            "Never edit without task_check + task_claim; never touch another active task's scope.",
            "Always pass expectedSha256 from fs_read to fs_edit/fs_multi_edit/fs_write.",
            "Keep single files <=2200 lines; never modify .keys, secrets.local.env, .git, frontend/dist, or backups.",
            "Never touch protected production ports or run production DB DML; verify on isolated verification ports.",
            "Always deploy via deploy_request (audit_gate enforced); tag conclusions by evidence tier (实测 > 日志 > 代码推断 > 猜测).",
            "Every MCP tool call auto-beats your active task; before >2m silent reasoning/wait, call task_heartbeat(id, phase='thinking', activity='...').",
        ],
        "moreHelp": "Call gateway_guide(topic='all'|'dev'|'audit'|'edit'|'verify'|'deploy'|'multi_agent'|'federation') or read resource allharness://guide/playbook",
    }
    if custom:
        guide["customInstructions"] = custom
    return guide


def _topic_sections(mode: str, iso: str) -> dict[str, str]:
    return {
        "dev": (
            "## Development Lifecycle (`dev`)\n"
            "1. **Orient**: `gateway_overview` -> `project_info(project)` -> `context_pack(q)` / `code_symbols` / `fs_find` / `fs_search`.\n"
            "2. **Read**: `fs_read(path, startLine, endLine)` (<=400 lines/call; record `sha256`).\n"
            "3. **Claim**: `task_check(scope)` -> `task_claim(title, scope)` (or `task_acquire_lock` for exclusive mutex).\n"
            f"4. **Edit & Isolate (`{iso}`)**: Use `fs_edit`/`fs_multi_edit`. In `smart`/`always` worktree mode, finish with `git_commit` -> `worktree_integrate(mode='auto', cleanup=True)` -> `task_close`.\n"
            "5. **Verify & Close**: `project_check` -> `git_diff` -> `git_commit(paths=[ONLY yours])` -> `task_verify` -> `task_release`."
        ),
        "audit": (
            "## Read-Only Audit & Benchmarking (`audit`)\n"
            "1. Call `project_info` to confirm stack and policy; call `context_pack` to locate entrypoints without blind-reading.\n"
            "2. Use `code_symbols(outline|definition|references)` and ranged `fs_read` (<=400 lines) to inspect exact lines.\n"
            "3. Use `git_log`, `git_show`, `git_diff`, `env_diagnose`, `page_observe`, `quant_audit_code`, `quant_audit_metrics` for evidence.\n"
            "4. Report gaps with `file:line`, risk level, backward-compatible design proposal, and evidence tier (`实测 > 日志 > 代码推断 > 猜测`)."
        ),
        "edit": (
            "## Safe File Editing & CAS (`edit`)\n"
            "- Always read first via `fs_read` to obtain `sha256`.\n"
            "- Pass `expectedSha256` to `fs_edit` / atomic `fs_multi_edit` (1..30 replacements) to prevent concurrent clobbering.\n"
            "- Use `fs_write(expectedSha256='absent', createOnly=True)` only for brand-new files.\n"
            "- Keep single files <=2200 lines. Protected paths (`.keys`, `secrets.local.env`, `.git`, `frontend/dist`, `backups`) are permanently blocked."
        ),
        "verify": (
            "## Verification & Visual Testing (`verify`)\n"
            "- Code checks: `project_check` with `audit_gate`, `unittest`, `pytest`, `node_test`, `mvn_test`, `go_test`, `cargo_test`, `cockpit_selftest`.\n"
            "- Long checks: pass `background=true` and poll `project_check(action='job_status', jobId=...)`.\n"
            "- Live UI/API: start isolated dev service via `dev_service` on isolated verification ports (never protected prod ports), then run `page_observe`, `page_interact`, `visual_diff`, `local_http_probe`."
        ),
        "deploy": (
            "## Safe Deploy Queue (`deploy`)\n"
            "- Never bypass `audit_gate` or invoke protected production deploy scripts directly.\n"
            "- Standard flow: `deploy_guide` -> `deploy_request(task, scope)` -> poll `deploy_request_status(jobId)` + `deploy_job` -> `deploy_verify(result='pass')`."
        ),
        "multi_agent": (
            "## Multi-Agent Mesh & Handoff (`multi_agent`)\n"
            "- Fan-out workers: `mesh_dispatch` (1..6 CLI/API workers with optional worktree isolation) -> `mesh_wait` (zero-polling) -> `mesh_send` / `mesh_reply`.\n"
            "- 3-stage task workflow: `task_verify` -> `task_handoff(id, to, stage)` -> `workflow_advance(implement -> independent_review -> rework -> accepted)`.\n"
            "- Troubleshooting: check `mcp_errors_list` and share reusable fixes via `mcp_error_report`."
        ),
        "federation": (
            "## Federated Local MCPs & Remote Control (`federation`)\n"
            "- **Discover**: Call `federated_servers_list` (shows `timeoutSec`, `maxConcurrency`, circuit status, and upstream `instructions`) or `federated_tools_search(query, server)`.\n"
            "- **Invoke**: Call `mcp_<alias>__*` / `agent_<alias>__ask` directly, or use `federated_tool_call(server, tool, arguments, timeoutSec)` (supports native multimodal image passthrough and per-call `timeoutSec` up to 300s).\n"
            "- **Remote Access Checklist**: Gateway `allowRemote=true` + server `exposeInGateway=true` + `exposeRemote=true`; write/modeling tools (e.g. Blender) also require `allowRemoteWrite=true` and a remote `operator` token.\n"
            "- **General Host Control (`?preset=computer`, `host` toolset)**: When `allowHostControl=true` + operator token `allowHostControl=true`, use `host_shell` / `host_terminal` / `host_fs` / `host_transfer` / `host_mouse` / `host_keyboard` / `host_window` / `host_uia` / `host_clipboard` / `host_sysinfo` / `host_process` / `host_service` / `host_network` / `host_registry` / `host_power` (`confirm=true` required for destructive/power actions).\n"
            "- **Desktop / 3D Modeling MCPs (e.g. Blender `mcp-for-blender`)**: Set `maxConcurrency=1` and `timeoutSec=180..300` for `generate_3d`/`generate_video`/renders; start with `get_addon_status` + `get_scene_info`, run small `execute_blender_code` steps, and visually verify via `look(max_size=768)`."
        ),
        "visual": (
            "## Screen Capture, Smart Compression & Visual Review (`visual`)\n"
            "- **Host Screen/Window Capture**: Call `screen_windows_list` to find monitors or window `hwnd`/`title`, then `screen_capture(mode='monitor'|'window'|'region', preset='review'|'chat'|'hd'|'thumb')`. When remote-desktop privacy screen (`OrayPrivacyWnd`/ToDesk) is active, avoid `mode='monitor'`: use `mode='window'` (`hwnd`) or internal app capture (e.g. Blender `bpy.ops.screen.screenshot`).\n"
            "- **Remote/Cloud Chat Stability**: On remote sessions (`isLocal=false`), pass `includeImage=False` to `screen_capture` and `media_publish` to skip bulky base64 `_image` blocks and stream signed HTTPS `markdown` + `galleryUrl` instantaneously.\n"
            "- **Batch Publish & Contact Sheet**: Call `media_publish(project, path|paths, contactSheet=True, gallery=True, includeImage=False)` to compress renders/screenshots cleanly (4:4:4 JPEG + LANCZOS + unsharp mask) and generate signed HTTPS `markdown` + an interactive HD review gallery.\n"
            "- **1:1 Detail Zoom**: Call `media_inspect_crop(mediaId=..., crop={x, y, width, height})` to inspect fine UI/3D details without re-sending full 4K images.\n"
            "- **Human-in-the-Loop Feedback**: Embed `markdownBundle` / `galleryUrl` in your chat reply; call `media_gallery_feedback(action='get'|'wait', galleryId=...)` to receive user approvals or change requests."
        ),
        "kb": (
            "## Self-Evolving Autonomous Knowledge Base (`kb`)\n"
            "- **Consult**: Call `kb_brief` (<=300 tok L0) -> `kb_search(q)` (L1 + graph-augmented + replacement redirect) -> `kb_get(ids)` (L2).\n"
            "- **Contribute & Feedback**: Call `kb_contribute` for reusable rules/pitfalls/workflows; call `kb_feedback(id, vote='useful'|'stale'|'contradicted')` whenever a card helps or is outdated.\n"
            "- **Autonomous Governance**: Call `kb_govern(action='inbox')` to inspect stale/dup/gap/distillable items, then run `verify`, `merge`, `link`, `gap_draft`/`gap_resolve`, `lint(apply=True)`, or `distill_episodes`."
        ),
    }


def build_playbook(board: Any, ctx: Any, topic: str = "all") -> dict[str, Any]:
    """Return full Markdown playbook for `all` or a specific topic."""
    norm_topic = str(topic or "all").strip().lower() or "all"
    if norm_topic not in PLAYBOOK_TOPICS:
        return {
            "ok": False,
            "error": f"Unknown guide topic '{norm_topic}'. Expected one of: {', '.join(PLAYBOOK_TOPICS)}",
            "availableTopics": list(PLAYBOOK_TOPICS),
        }

    cfg = _load_settings_safe(board)
    role = str(getattr(ctx, "role", "operator") or "operator")
    is_local = bool(getattr(ctx, "is_local", False))
    readonly = bool(getattr(ctx, "readonly", False))
    mode = _effective_mode(role=role, readonly=readonly)
    iso = str(cfg.get("isolationMode") or "smart").strip().lower()
    projects = collect_session_projects(
        board,
        role=role,
        is_local=is_local,
        readonly=readonly,
        token_meta=getattr(ctx, "token_meta", None),
        settings=cfg,
    )
    custom = mcp_settings._clean_custom_instructions(cfg.get("customInstructions"))
    sections = _topic_sections(mode, iso)

    header = (
        f"# AllHarness Gateway MCP Playbook (`topic={norm_topic}`)\n"
        f"- **Role**: `{role}` | **Mode**: `{mode}` | **Isolation**: `{iso}`\n"
        f"- **Authorized Projects**: {_format_projects_line(projects)}\n"
    )
    if norm_topic == "all":
        order = ("audit", "verify", "visual", "multi_agent", "federation") if mode == "read_only_audit" else ("dev", "edit", "verify", "visual", "deploy", "multi_agent", "federation", "audit")
        body = "\n\n".join(sections[k] for k in order)
    else:
        body = sections[norm_topic]

    parts = [header, body]
    if norm_topic in ("all", "federation") and board is not None:
        try:
            from . import mcp_federation
            vis_tools = mcp_federation.visible_federated_tools(
                board,
                role=role,
                toolsets=getattr(ctx, "toolsets", None),
                readonly=readonly,
                is_local=is_local,
                settings=cfg,
            )
            if vis_tools:
                hub = mcp_federation.get_hub(board)
                snap = hub.get_snapshot()
                vis_names = {t["name"] for t in vis_tools}
                vis_srv_ids = {sp.server_id for sp in snap.tools if sp.name in vis_names and sp.kind == "mcp"}
                instr_map = hub.server_instructions_map(vis_srv_ids)
                if instr_map:
                    blk = ["## Active Upstream MCP Instructions"]
                    for _, (sname, s_instr) in list(instr_map.items())[:8]:
                        blk.append(f"### {sname}\n{s_instr}")
                    parts.append("\n\n".join(blk))
        except Exception:
            pass
    if custom:
        parts.append(f"## Custom Gateway Instructions\n{custom}")

    return {
        "ok": True,
        "topic": norm_topic,
        "availableTopics": list(PLAYBOOK_TOPICS),
        "role": role,
        "mode": mode,
        "authorizedProjects": projects,
        "customInstructions": custom,
        "markdown": "\n\n".join(parts),
    }


def build_preview(board: Any, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build operator and viewer initialize.instructions previews for Cockpit MCP Hub."""
    cfg = _load_settings_safe(board, settings)
    return {
        "autoInstructions": bool(cfg.get("autoInstructions", True)),
        "customInstructions": mcp_settings._clean_custom_instructions(cfg.get("customInstructions")),
        "operator": build_initialize_instructions(
            board,
            role="operator",
            is_local=True,
            toolsets=("core", "board", "workflow", "fs", "context", "worktrees", "deploy"),
            readonly=False,
            settings=cfg,
        ),
        "viewer": build_initialize_instructions(
            board,
            role="viewer",
            is_local=False,
            toolsets=("core", "board", "workflow", "fs", "context"),
            readonly=True,
            settings=cfg,
        ),
    }
