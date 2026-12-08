"""Multi-Harness Registry & Async Execution Runner for Agent Board."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

try:
    from deploy_queue import identity as _identity
except Exception:  # pragma: no cover - 独立拷出文件时允许退化为无模型探测
    _identity = None
try:
    from .hub import CLIENT_INSTALL_HINTS
except Exception:  # pragma: no cover
    CLIENT_INSTALL_HINTS = {}

from . import acp_registry, chat_engine_registry, cli_setup, client_launcher, gui_client_bridge, openai_api, worktree_mgr

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

# Registry ids that represent the same product as an existing built-in harness.
# Exact matches are enriched rather than duplicated; unmapped registry agents are
# added as independent ACP harness rows.
EXISTING_REGISTRY_IDS = {
    "devin": "devin",
    "opencode": "opencode",
    "minimax-code": "minimax-code",
    "goose": "goose",
    "cline": "cline",
    "auggie": "auggie",
    "qwen-code": "qwen-code",
    "grok": "grok-build",
    "copilot-cli": "github-copilot-cli",
    "kilocode": "kilo",
    "droid": "factory-droid",
    "gemini-cli": "gemini",
}

DEFAULT_HARNESSES: tuple[dict[str, Any], ...] = (
    {
        "id": "codex",
        "label": "Codex / ChatGPT",
        "binary": "codex",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "gpt-5.3-codex",
        "description": "OpenAI Codex CLI / ChatGPT coding agent (non-interactive exec)",
    },
    {
        "id": "devin",
        "label": "Devin CLI",
        "binary": "devin",
        "kind": "cli",
        "supportsExec": True,
        "supportsAcp": True,
        "acpArgs": ["acp"],
        "defaultModel": "swe-2-max",
        # Devin Desktop 的 CLI 不在系统 PATH：网关进程 PATH 与交互终端不同，
        # 需要把已知安装位置作为回退探测点，否则面板上一直显示 N/A。
        "winPaths": [
            r"D:\app\Devin\resources\app\extensions\windsurf\devin\bin\devin.exe",
            r"%LOCALAPPDATA%\Programs\Devin\devin.exe",
            r"%ProgramFiles%\Devin\devin.exe",
        ],
        "description": "Devin autonomous engineering CLI",
    },
    {
        "id": "claude-code",
        "label": "Claude Code",
        "binary": "claude",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "claude-sonnet-4-5",
        "description": "Anthropic Claude Code CLI (-p print mode)",
    },
    {
        "id": "opencode",
        "label": "OpenCode",
        "binary": "opencode",
        "kind": "cli",
        "supportsExec": True,
        # v2 起原生支持 ACP：常驻进程多轮会话，模型/effort/mode 经 configOptions 暴露，
        # 权限请求可回传面板逐条批准；比逐轮冷启动 `opencode run` 快一个数量级。
        "supportsAcp": True,
        "acpArgs": ["acp"],
        "defaultModel": "",
        "description": "OpenCode CLI runner (ACP persistent session)",
    },
    {
        "id": "gemini-cli",
        "label": "Gemini CLI",
        "binary": "gemini",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "gemini-2.5-pro",
        "description": "Google Gemini CLI",
    },
    {
        "id": "agy",
        "label": "Antigravity CLI (agy)",
        "binary": "agy",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "gemini-4-neon-high",
        "winPaths": [
            r"%LOCALAPPDATA%\agy\bin\agy.exe",
        ],
        "description": "Google Antigravity CLI (agy -p print mode & stream-json chat)",
    },
    {
        "id": "aider",
        "label": "Aider",
        "binary": "aider",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "",
        "description": "Aider git-aware coding CLI",
    },
    {
        "id": "antigravity",
        "label": "Antigravity",
        "binary": "",
        "kind": "ide",
        "supportsExec": False,
        "defaultModel": "gemini-4-neon",
        "description": "Google Antigravity IDE / Agentic Workspace",
    },
    {
        "id": "cursor",
        "label": "Cursor",
        "binary": "",
        "kind": "ide",
        "supportsExec": False,
        "defaultModel": "",
        "description": "Cursor AI Editor",
    },
    {
        "id": "windsurf",
        "label": "Windsurf",
        "binary": "",
        "kind": "ide",
        "supportsExec": False,
        "defaultModel": "",
        "description": "Windsurf Cascade Editor",
    },
    {
        "id": "trae",
        "label": "Trae",
        "binary": "",
        "kind": "ide",
        "supportsExec": False,
        "defaultModel": "",
        "description": "Trae IDE Agent",
    },
    {
        "id": "workbuddy",
        "label": "WorkBuddy",
        "binary": "",
        "kind": "ide",
        "supportsExec": False,
        "defaultModel": "",
        "description": "WorkBuddy Agent",
    },
    {
        "id": "codebuddy",
        "label": "CodeBuddy CLI",
        "binary": "codebuddy",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "auto",
        "winPaths": [
            r"%APPDATA%\npm\codebuddy.cmd",
        ],
        "description": "Tencent CodeBuddy Code CLI (-p print mode & stream-json chat)",
    },
    {
        "id": "idea",
        "label": "IntelliJ IDEA",
        "binary": "",
        "kind": "ide",
        "supportsExec": False,
        "defaultModel": "",
        "description": "JetBrains IntelliJ IDEA (AI Assistant / Junie / MCP)",
    },
    {
        "id": "deepseek-harness",
        "label": "DeepSeek Harness (dsh)",
        "binary": "dsh",
        "kind": "cli",
        "supportsExec": True,
        "supportsAcp": True,
        "acpArgs": ["--profile", "acp"],
        "defaultModel": "deepseek-v4.1-flash",
        "winPaths": [
            r"%APPDATA%\npm\dsh.cmd",
            r"%APPDATA%\npm\dsh.ps1",
            r"%LOCALAPPDATA%\pnpm\dsh.cmd",
        ],
        "description": "DeepSeek Harness CLI (dsh --profile acp / headless)",
    },
    {
        "id": "mimo-harness",
        "label": "Mimo Harness",
        "binary": "",
        "kind": "api",
        "supportsExec": False,
        "defaultModel": "mimo-v2.6-flash",
        "description": "Mimo API / OpenCode-compatible Harness",
    },
    {
        "id": "openai-api",
        "label": "OpenAI API (流式)",
        "binary": "",
        "kind": "api",
        "supportsExec": False,
        "supportsApiStream": True,
        "defaultModel": "",
        "description": "OpenAI-compatible streaming API models (Chat & Context Compression)",
    },
    {
        "id": "copilot-cli",
        "label": "GitHub Copilot CLI",
        "binary": "copilot",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "",
        "description": "GitHub Copilot CLI coding agent",
    },
    {
        "id": "kilocode",
        "label": "Kilo Code CLI",
        "binary": "kilocode",
        "kind": "cli",
        "supportsExec": True,
        "supportsAcp": True,
        "acpArgs": ["acp"],
        "defaultModel": "",
        "description": "Kilo Code autonomous coding CLI",
    },
    {
        "id": "cline",
        "label": "Cline CLI",
        "binary": "cline",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "",
        "description": "Cline autonomous coding agent CLI",
    },
    {
        "id": "roo-code",
        "label": "Roo Code",
        "binary": "roo",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "",
        "description": "Roo Code AI coding agent",
    },
    {
        "id": "goose",
        "label": "Goose CLI",
        "binary": "goose",
        "kind": "cli",
        "supportsExec": True,
        "supportsAcp": True,
        "acpArgs": ["acp"],
        "defaultModel": "",
        "description": "Block Goose extensible AI agent CLI (ACP)",
    },
    {
        "id": "qwen-code",
        "label": "Qwen Code CLI",
        "binary": "qwen",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "qwen3-coder-plus",
        "description": "Alibaba Qwen Code terminal coding agent",
    },
    {
        "id": "amp",
        "label": "Amp CLI",
        "binary": "amp",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "",
        "description": "Sourcegraph Amp coding agent CLI",
    },
    {
        "id": "droid",
        "label": "Factory Droid",
        "binary": "droid",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "",
        "description": "Factory AI Droid engineering CLI",
    },
    {
        "id": "kiro",
        "label": "Kiro",
        "binary": "kiro",
        "kind": "cli",
        "supportsExec": True,
        "winPaths": [
            r"%LOCALAPPDATA%\Programs\Kiro\bin\kiro.cmd",
            r"%LOCALAPPDATA%\Programs\Kiro\Kiro.exe",
        ],
        "defaultModel": "",
        "description": "AWS Kiro spec-driven AI IDE / CLI",
    },
    {
        "id": "amazon-q",
        "label": "Amazon Q CLI",
        "binary": "q",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "",
        "description": "Amazon Q Developer CLI",
    },
    {
        "id": "continue-cli",
        "label": "Continue CLI",
        "binary": "cn",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "",
        "description": "Continue headless & TUI coding agent (cn)",
    },
    {
        "id": "auggie",
        "label": "Augment Auggie",
        "binary": "auggie",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "",
        "description": "Augment Code CLI agent",
    },
    {
        "id": "openhands",
        "label": "OpenHands",
        "binary": "openhands",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "",
        "description": "OpenHands AI software engineering CLI",
    },
    {
        "id": "zcode",
        "label": "ZCode / GLM",
        "binary": "zcode",
        "kind": "cli",
        "supportsExec": True,
        "defaultModel": "",
        "winPaths": [
            r"%APPDATA%\npm\zcode.cmd",
            r"%LOCALAPPDATA%\pnpm\zcode.cmd",
        ],
        "description": "Z.ai GLM ZCode terminal agent (zcode-app-cli compatible headless mode)",
    },
    {
        "id": "minimax-code",
        "label": "MiniMax Code (mcode)",
        "binary": "mcode",
        "kind": "cli",
        "supportsExec": True,
        "supportsAcp": True,
        "acpArgs": ["acp"],
        "defaultModel": "minimax/MiniMax-M3.1-Flash",
        "winPaths": [
            r"%APPDATA%\npm\mcode.cmd",
            r"%USERPROFILE%\.minimax-code\mcode.cmd",
        ],
        "description": "MiniMax Code CLI (mcode exec / ACP persistent session)",
    },
    {
        "id": "minimax-mmx",
        "label": "MiniMax CLI (mmx)",
        "binary": "mmx",
        "kind": "cli",
        "supportsExec": False,
        "defaultModel": "",
        "winPaths": [
            r"%APPDATA%\npm\mmx.cmd",
        ],
        "description": "MiniMax multimodal utility CLI (auth/quota/media/search tool; not a coding-agent runner)",
    },
    {
        "id": "grok",
        "label": "Grok Build",
        "binary": "grok",
        "kind": "cli",
        "supportsExec": True,
        "supportsAcp": True,
        "acpArgs": ["agent", "stdio"],
        "defaultModel": "",
        "winPaths": [
            r"%USERPROFILE%\.grok\bin\grok.exe",
        ],
        "description": "xAI Grok Build terminal coding agent (-p / streaming-json / ACP)",
    },
    {
        "id": "vscode",
        "label": "VS Code",
        "binary": "",
        "kind": "ide",
        "supportsExec": False,
        "defaultModel": "",
        "description": "Visual Studio Code / Copilot Workspace",
    },
    {
        "id": "zed",
        "label": "Zed",
        "binary": "",
        "kind": "ide",
        "supportsExec": False,
        "defaultModel": "",
        "description": "Zed Editor (ACP / Agent Panel)",
    },
)


def _format_cmd_preview(argv: list[str]) -> str:
    parts = []
    for i, arg in enumerate(argv):
        if i == len(argv) - 1 and len(arg) > 80:
            parts.append('"<handoff-prompt>"')
        elif " " in arg or "\t" in arg or not arg:
            parts.append(f'"{arg}"')
        else:
            parts.append(arg)
    return " ".join(parts)


def build_handoff_prompt(
    task: dict,
    messages: list[dict] | None = None,
    prev_run: dict | None = None,
    instruction: str = "",
    permission_mode: str = "default",
    effort: str = "",
    *,
    rich_context: str = "",
    kb_block: str = "",
) -> str:
    """Synthesize a structured Markdown handoff prompt for any target harness."""
    if rich_context and rich_context.strip():
        return rich_context.strip()
    scope = task.get("scope") or []
    acceptance = task.get("acceptance") or []
    msgs = (messages or [])[-8:]
    lines = [
        f"# Task #{task.get('id')}: {task.get('title') or 'Untitled'}",
        "",
        f"- **Project**: `{task.get('project') or 'default'}`",
        f"- **Owner**: `{task.get('agent') or 'unknown'}`"
        + (f" | **Assignee**: `{task.get('assignee')}`" if task.get("assignee") else ""),
        f"- **Mode**: `{task.get('mode') or 'advisory'}` | **Priority**: `P{task.get('priority') or 5}` | **Kind**: `{task.get('kind') or 'dev'}` | **Intent**: `{task.get('intent') or 'edit'}`",
    ]
    if task.get("lane") or task.get("worktree"):
        lines.append(f"- **Lane / Worktree**: `{task.get('lane') or ''}` `{task.get('worktree') or ''}`")
    if effort:
        lines.append(f"- **Model Tier / Effort**: `{effort}`")
    if permission_mode and permission_mode != "default":
        lines.append(f"- **Permission Boundary**: `{permission_mode}`")
    if prev_run:
        lines.append(
            f"- **Previous Harness Run**: `#{prev_run.get('id')}` `{prev_run.get('harness')}` "
            f"({prev_run.get('status')}, exit={prev_run.get('exitCode')})"
        )
    lines.extend(["", "## Scope"])
    if scope:
        for s in scope[:40]:
            lines.append(f"- `{s}`")
        if len(scope) > 40:
            lines.append(f"- ... ({len(scope)} total items)")
    else:
        lines.append("- (no explicit scope)")
    if task.get("note"):
        lines.extend(["", "## Notes", str(task.get("note"))])
    if kb_block and kb_block.strip():
        lines.extend(["", "## Project Knowledge Base (L0)", kb_block.strip()])
    if acceptance:
        lines.extend(["", "## Acceptance Criteria"])
        for idx, item in enumerate(acceptance, 1):
            lines.append(f"{idx}. {item}")
    if msgs:
        lines.extend(["", "## Recent Collaboration Thread"])
        for m in msgs:
            lines.append(f"- [{m.get('at') or ''}] **{m.get('from') or '?'}**: {m.get('text') or ''}")
    if instruction:
        lines.extend(["", "## Operator Instruction", instruction.strip()])
    return "\n".join(lines)


class HarnessRunner:
    """Manages multi-harness discovery, switching, and async background runs."""

    def __init__(self, board: Any, state_dir: Path, repo_root: Path) -> None:
        self.board = board
        self.state_dir = Path(state_dir)
        self.repo_root = Path(repo_root)
        self.runs_dir = self.state_dir / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.state_dir / "harnesses.json"
        self.probe_cache_path = self.state_dir / "harnesses_probe_cache.json"
        self.openai_store = openai_api.OpenAiProviderStore(self.state_dir / "openai_providers.json")
        self.max_concurrent = max(1, int(os.environ.get("FLOWOPS_BOARD_MAX_RUNS", "4") or 4))
        self._lock = threading.RLock()
        self._procs: dict[int, subprocess.Popen] = {}
        self._cancelled: set[int] = set()
        self._probe_cache: dict[str, Any] = self._load_probe_cache()
        self._install_jobs: dict[str, dict[str, str]] = {}
        self._update_jobs: dict[str, dict[str, str]] = {}
        self._update_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._catalogs: dict[tuple, tuple] = {}
        self._acp_registry_meta: dict[str, Any] = {"agentCount": 0, "source": "not-loaded"}

    def _load_specs(self, refresh_registry: bool = False) -> list[dict[str, Any]]:
        specs: dict[str, dict[str, Any]] = {}
        for item in DEFAULT_HARNESSES:
            spec = dict(item)
            spec["staticDefaultModel"] = str(item.get("defaultModel") or "")
            specs[item["id"]] = spec
        if self.config_path.exists():
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                items = raw.get("harnesses") if isinstance(raw, dict) else raw
                if isinstance(items, list):
                    for entry in items:
                        if not isinstance(entry, dict) or not entry.get("id"):
                            continue
                        hid = str(entry["id"]).strip()
                        merged = dict(specs.get(hid, {"id": hid, "kind": "cli", "supportsExec": True}))
                        static_default = str(merged.get("staticDefaultModel") or merged.get("defaultModel") or "")
                        merged.update(entry)
                        merged["id"] = hid
                        merged["staticDefaultModel"] = static_default
                        specs[hid] = merged
            except Exception:
                pass

        # ACP Registry is deliberately additive and failure-tolerant: curated
        # registry entries broaden connector coverage, but built-in verified
        # harnesses remain the source of truth for first-class behavior.
        try:
            registry = acp_registry.load_registry(self.state_dir / "acp-registry", refresh=refresh_registry)
            entries = acp_registry.agents(registry)
            self._acp_registry_meta = {**dict(registry.get("_meta") or {}), "agentCount": len(entries), "registryVersion": str(registry.get("version") or "")}
            by_registry_id = {str(x.get("id") or "").lower(): x for x in entries}
            mapped: set[str] = set()
            for hid, registry_id in EXISTING_REGISTRY_IDS.items():
                entry = by_registry_id.get(registry_id.lower())
                if not entry or hid not in specs:
                    continue
                dist = acp_registry.select_distribution(entry)
                if not dist:
                    continue
                spec = specs[hid]
                spec["acpRegistry"] = acp_registry.registry_summary(entry, dist)
                spec["registryEnhanced"] = True
                spec["supportsAcp"] = True
                if not spec.get("acpArgs"):
                    spec["acpArgs"] = [str(x) for x in (dist.get("args") or [])] or ["acp"]
                mapped.add(registry_id.lower())

            for entry in entries:
                rid = str(entry.get("id") or "").strip()
                rid_key = rid.lower()
                if not rid or rid_key in mapped:
                    continue
                if rid_key in ("cursor", "kiro"):
                    # `cursor`/`kiro` are already IDE discovery rows; registry
                    # entries are separately launchable agent CLI binaries.
                    hid = {"cursor": "cursor-agent", "kiro": "kiro-cli"}[rid_key]
                elif rid_key in specs:
                    continue
                else:
                    hid = rid_key
                if hid in specs:
                    hid = f"acp-{rid_key}"
                dyn = acp_registry.launch_spec(entry, self.state_dir, harness_id=hid)
                if dyn:
                    specs[hid] = dyn
        except Exception:
            pass
        return list(specs.values())

    def discover_worktrees(self, *, force_refresh: bool = False, project: str = "") -> list[dict[str, Any]]:
        from . import gateway_turbo
        return gateway_turbo.cached_discover_worktrees(self.board, project, force_refresh, lambda: self._discover_worktrees_uncached(force_refresh=force_refresh, project=project))

    def _discover_worktrees_uncached(self, *, force_refresh: bool = False, project: str = "") -> list[dict[str, Any]]:
        from . import worktree_auto
        target_root = worktree_auto.resolve_repo_root(self.board, project=project) if project else self.repo_root
        if force_refresh:
            try:
                worktree_mgr.invalidate_list_cache(target_root)
            except Exception:
                pass
        tasks_snap: list[dict[str, Any]] = []
        closed_ids: set[int] = set()
        try:
            with self.board.lock:
                for t in self.board.state.get("tasks", ()):
                    st = str(t.get("status") or "").strip().lower()
                    if st in ("active", "waiting", "queued", "running") and t.get("worktree"):
                        tasks_snap.append({
                            "id": t.get("id"),
                            "title": t.get("title") or "",
                            "status": t.get("status") or "",
                            "agent": t.get("agent") or "",
                            "worktree": t.get("worktree") or "",
                        })
                    elif t.get("id") is not None and st in ("done", "closed", "expired", "cancelled", "abandoned", "failed"):
                        try:
                            closed_ids.add(int(t["id"]))
                        except (TypeError, ValueError):
                            pass
        except Exception:
            tasks_snap = []
        if not tasks_snap:
            try:
                q_res = self.board.storage.query_tasks(page=1, page_size=200)
                tasks_snap = [
                    {
                        "id": t.get("id"),
                        "title": t.get("title") or "",
                        "status": t.get("status") or "",
                        "agent": t.get("agent") or "",
                        "worktree": t.get("worktree") or "",
                    }
                    for t in (q_res.get("items") or [])
                    if t.get("status") in ("active", "waiting") and t.get("worktree")
                ]
            except Exception:
                tasks_snap = []
        try:
            rows = worktree_mgr.list_worktrees(target_root, tasks=tasks_snap, include_stats=True)
            from . import worktree_heal
            return worktree_heal.enrich_worktree_rows(target_root, rows, tasks=tasks_snap, closed_task_ids=closed_ids)
        except Exception:
            out: list[dict[str, Any]] = [{"name": "repo-root", "path": str(target_root), "isMain": True, "source": "main"}]
            wt_dir = target_root / ".agents" / "worktrees"
            if wt_dir.is_dir():
                try:
                    for child in sorted(wt_dir.iterdir()):
                        if child.is_dir():
                            out.append({"name": f"worktree:{child.name}", "path": str(child), "isMain": False, "source": "board"})
                except OSError:
                    pass
            return out

    def _install_detected(self, harness_id: str) -> bool:
        home = Path.home()
        for rel in CLIENT_INSTALL_HINTS.get(harness_id) or ():
            try:
                if (home / rel).exists():
                    return True
            except OSError:
                continue
        return False

    def _model_state(self, sp: dict[str, Any], refresh: bool = False) -> dict[str, str]:
        detect_model = getattr(_identity, "detect_model", None)
        probe = detect_model(sp["id"], refresh=refresh) if callable(detect_model) else {}
        detected = str(probe.get("model") or "").strip()
        static_default = str(sp.get("staticDefaultModel") or sp.get("defaultModel") or "").strip()
        manual = str(sp.get("modelOverride") or sp.get("configuredModel") or "").strip()
        if not manual and static_default and str(sp.get("defaultModel") or "").strip() not in ("", static_default):
            manual = str(sp.get("defaultModel") or "").strip()
        # defaultModel 只是目录/厂商参考值，不能冒充当前接入模型；未知时让 CLI 自己用客户端默认。
        effective = manual or detected
        source = "manual" if manual else (str(probe.get("source") or "") if detected else "none")
        evidence = "harnesses.json#modelOverride" if manual else str(probe.get("evidence") or "")
        return {
            "staticDefaultModel": static_default, "configuredModel": manual,
            "detectedModel": detected, "effectiveModel": effective,
            "modelSource": source, "modelEvidence": evidence,
            "modelUpdatedAt": (str(sp.get("modelUpdatedAt") or "") if manual else str(probe.get("updatedAt") or "")),
            "modelConfidence": "explicit" if manual else str(probe.get("confidence") or "none"),
        }

    def _load_probe_cache(self) -> dict[str, Any]:
        """Load persisted harness probe snapshot so page loads do not re-scan every time."""
        try:
            if self.probe_cache_path.exists():
                raw = json.loads(self.probe_cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and isinstance(raw.get("data"), dict) and isinstance(raw["data"].get("items"), list):
                    return {"at": float(raw.get("at") or 0.0), "data": raw["data"]}
        except Exception:
            pass
        return {"at": 0.0, "data": None}

    def _save_probe_cache(self, probed_at: float, data: dict[str, Any]) -> None:
        try:
            tmp = self.probe_cache_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"at": probed_at, "data": data}, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, self.probe_cache_path)
        except Exception:
            pass

    def _invalidate_probe_cache(self) -> None:
        self._probe_cache = {"at": 0.0, "data": None}
        try:
            if self.probe_cache_path.exists():
                self.probe_cache_path.unlink()
        except Exception:
            pass

    def list_harnesses(self, force_probe: bool = False) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            cached = self._probe_cache.get("data")
        if not force_probe and cached is not None:
            return {**cached, "worktrees": self.discover_worktrees()}

        specs = self._load_specs(refresh_registry=force_probe)
        running_procs = client_launcher.running_process_names()
        items = []
        with self._lock:
            update_snap = {k: dict(v[1]) for k, v in self._update_cache.items()}
            install_jobs = {k: dict(v) for k, v in self._install_jobs.items()}
            update_jobs = {k: dict(v) for k, v in self._update_jobs.items()}
        for sp in specs:
            binary = str(sp.get("binary") or "").strip()
            resolved = self._resolve_binary(sp, binary) if binary else None
            ms = self._model_state(sp, refresh=force_probe)
            static_default = ms["staticDefaultModel"]
            manual = ms["configuredModel"]
            detected_model = ms["detectedModel"]
            install_hit = self._install_detected(sp["id"])
            kind = sp.get("kind") or ("cli" if binary else "ide")
            ide_st = (
                client_launcher.detect_ide_status(
                    sp["id"],
                    configured_path=str(sp.get("binaryPath") or ""),
                    running_procs=running_procs,
                )
                if (kind == "ide" or sp["id"] in client_launcher.IDE_SPECS)
                else {"running": False, "executable": ""}
            )
            is_api_stream = bool(sp.get("supportsApiStream") or sp["id"] == "openai-api")
            is_gui_bridge = bool(kind == "ide" and sp["id"] in chat_engine_registry.GUI_BRIDGE_HARNESSES)
            api_providers = [p for p in self.openai_store.list_providers() if p.get("useForChat", True)] if is_api_stream else []
            available = (
                bool(api_providers)
                if is_api_stream
                else (
                    bool(resolved)
                    if binary
                    else bool(install_hit or detected_model or manual or static_default or ide_st["executable"])
                )
            )
            eff_model = (api_providers[0]["model"] if (is_api_stream and api_providers and not manual) else ms["effectiveModel"])
            items.append({
                "id": sp["id"],
                "label": sp.get("label") or sp["id"],
                "kind": kind,
                "binary": binary,
                "resolvedPath": resolved or "",
                "configuredPath": sp.get("binaryPath") or "",
                "ideExecutable": ide_st.get("executable") or "",
                "ideRunning": bool(ide_st.get("running")),
                "companionCli": gui_client_bridge.COMPANION_CLI_MAP.get(sp["id"], ""),
                "guiActivity": gui_client_bridge.gui_activity_for(sp["id"], running_procs=running_procs) if kind == "ide" else None,
                "install": cli_setup.install_info(sp["id"]) or (acp_registry.install_hint(sp) if sp.get("acpRegistry") else {}),
                "login": (
                    cli_setup.login_info(sp["id"])
                    if cli_setup.login_info(sp["id"]).get("supported") or kind != "ide"
                    else (
                        {**cli_setup.login_info(gui_client_bridge.COMPANION_CLI_MAP[sp["id"]]), "viaCompanion": gui_client_bridge.COMPANION_CLI_MAP[sp["id"]]}
                        if sp["id"] in gui_client_bridge.COMPANION_CLI_MAP
                        else cli_setup.login_info(sp["id"])
                    )
                ),
                "capabilities": cli_setup.harness_capabilities(sp["id"], kind=kind),
                "available": available,
                "detected": bool(install_hit or resolved or ide_st.get("executable") or api_providers),
                "supportsExec": bool(sp.get("supportsExec") and binary),
                "supportsAcp": bool(sp.get("supportsAcp") and binary),
                "supportsApiStream": is_api_stream,
                "guiBridge": is_gui_bridge,
                "supportsChat": bool(is_api_stream or is_gui_bridge or ((sp.get("supportsAcp") or (sp.get("supportsExec") and sp["id"] in ("codex", "devin", "claude-code", "codebuddy", "opencode", "gemini-cli", "agy", "aider", "zcode", "minimax-code", "grok"))) and binary)),
                "chatEngine": "openai-api" if is_api_stream else ("acp" if (sp.get("supportsAcp") and binary) else ("cli-turn" if (sp.get("supportsExec") and binary and sp["id"] in ("codex", "claude-code", "codebuddy", "opencode", "gemini-cli", "agy", "aider", "zcode", "minimax-code", "grok")) else ("gui-bridge" if is_gui_bridge else "none"))),
                "acpArgs": sp.get("acpArgs") or [],
                "defaultModel": static_default,
                "configuredModel": manual,
                "configuredEffort": str(sp.get("effortOverride") or "").strip(),
                "configuredPermission": str(sp.get("permissionOverride") or "default").strip() or "default",
                "detectedModel": detected_model,
                "effectiveModel": eff_model,
                "modelSource": "openai-api" if (is_api_stream and api_providers and not manual) else ms["modelSource"],
                "modelEvidence": ms["modelEvidence"],
                "modelUpdatedAt": ms["modelUpdatedAt"],
                "modelConfidence": ms["modelConfidence"],
                "modelIsFallback": bool(static_default and not manual and not detected_model),
                "update": update_snap.get(sp["id"]),
                "installJob": install_jobs.get(sp["id"]),
                "updateJob": update_jobs.get(sp["id"]),
                "description": sp.get("description") or "",
                "argsTemplate": sp.get("argsTemplate") or [],
                "registryOnly": bool(sp.get("registryOnly")),
                "registryEnhanced": bool(sp.get("registryEnhanced")),
                "acpRegistry": sp.get("acpRegistry") or {},
            })

        result = {
            "items": items,
            "worktrees": self.discover_worktrees(),
            "maxConcurrent": self.max_concurrent,
            "acpRegistry": dict(self._acp_registry_meta),
            "probedAt": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        }
        with self._lock:
            self._probe_cache = {"at": now, "data": result}
            self._save_probe_cache(now, result)
        return result

    def configure_harness(self, harness_id: str, *, model: str | None = None,
                          effort: str | None = None,
                          permission_mode: str | None = None,
                          binary_path: str | None = None) -> dict[str, Any]:
        with self._lock:
            result = self._save_harness(harness_id, model, effort, permission_mode, binary_path)
        if not result.get("ok"):
            return result
        data = self.list_harnesses()
        item = next((x for x in data["items"] if x["id"] == result["harnessId"]), None)
        return {**result, "harness": item, "items": data["items"]}

    @staticmethod
    def _normalize_permission(harness_id: str, kind: str, permission_mode: str) -> str | None:
        raw = str(permission_mode or "default").strip()
        if not raw or raw.lower() == "default":
            return "default"
        caps = cli_setup.harness_capabilities(harness_id, kind=kind)
        valid_map = {str(p["id"]).lower(): str(p["id"]) for p in caps.get("permissions") or []}
        if raw.lower() in valid_map:
            return valid_map[raw.lower()]
        if raw.lower() in ("read-only", "workspace-write", "full-auto"):
            return raw.lower()
        return None

    def _save_harness(self, harness_id, model, effort, permission_mode, binary_path):
        hid = str(harness_id or "").strip().lower()
        spec = next((x for x in self._load_specs() if x["id"] == hid), None)
        if not spec:
            return {"ok": False, "error": f"未知 Harness: {harness_id}"}
        if model is not None:
            model = "".join(ch for ch in model.strip() if ord(ch) >= 32)[:160].strip()
        if effort is not None:
            effort = "".join(ch for ch in effort.strip() if ord(ch) >= 32)[:40].strip()
            if effort and not cli_setup.EFFORT_ID.fullmatch(effort):
                return {"ok": False, "error": f"不支持的档位值: {effort}"}
        if permission_mode is not None:
            kind = spec.get("kind") or ("cli" if spec.get("binary") else "ide")
            norm_perm = self._normalize_permission(hid, kind, permission_mode)
            if norm_perm is None:
                return {"ok": False, "error": f"不支持的 permissionMode: {permission_mode}"}
            permission_mode = norm_perm
        if binary_path:
            binary_path = cli_setup.valid_executable(binary_path)
            if spec.get("kind") == "ide" or spec.get("custom"):
                if not binary_path:
                    return {"ok": False, "error": f"请选择实际存在的 {spec.get('label') or hid} 可执行文件绝对路径"}
            else:
                if not binary_path or not spec.get("binary") or Path(binary_path).stem.lower() != spec["binary"].lower():
                    return {"ok": False, "error": f"请选择实际存在的 {spec.get('binary') or 'CLI'} 可执行文件绝对路径"}
                if not cli_setup.probe_version(hid, binary_path, self.repo_root):
                    return {"ok": False, "error": "CLI 版本校验失败，请在终端确认该文件可运行"}
        raw: dict[str, Any] = {"harnesses": []}
        if self.config_path.exists():
            try:
                loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
                elif isinstance(loaded, list):
                    raw = {"harnesses": loaded}
            except Exception:
                pass
        entries = raw.get("harnesses")
        if not isinstance(entries, list):
            entries = []
        found = None
        for entry in entries:
            if isinstance(entry, dict) and str(entry.get("id") or "").strip().lower() == hid:
                found = entry
                break
        if found is None:
            found = {"id": hid}
            entries.append(found)
        if model:
            found["modelOverride"] = model
            found["modelUpdatedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
        elif model is not None:
            found.pop("modelOverride", None)
            found.pop("modelUpdatedAt", None)
        if effort:
            found["effortOverride"] = effort
        elif effort is not None:
            found.pop("effortOverride", None)
        if permission_mode and permission_mode != "default":
            found["permissionOverride"] = permission_mode
        elif permission_mode is not None:
            found.pop("permissionOverride", None)
        if binary_path:
            found["binaryPath"] = binary_path
        elif binary_path is not None:
            found.pop("binaryPath", None)
        entries[:] = [x for x in entries if not (isinstance(x, dict) and len(x) <= 1 and x.get("id"))]
        raw["harnesses"] = entries
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.config_path)
        self._invalidate_probe_cache()
        self._catalogs.clear()
        return {"ok": True, "harnessId": hid, "message": "Harness 接入配置已更新"}

    def add_custom_harness(self, *, label: str, binary_path: str, harness_id: str = "",
                           kind: str = "cli", default_model: str = "",
                           supports_acp: bool = False, description: str = "") -> dict[str, Any]:
        """手动导入自定义 CLI / IDE Harness 并持久化到 harnesses.json。"""
        label = "".join(ch for ch in str(label or "").strip() if ord(ch) >= 32)[:64].strip()
        raw_bin = str(binary_path or "").strip()
        if not raw_bin:
            return {"ok": False, "error": "请填写可执行文件绝对路径或 PATH 中的命令名"}
        resolved = cli_setup.valid_executable(raw_bin) or shutil.which(raw_bin)
        if not resolved:
            return {"ok": False, "error": f"未找到可执行文件：{raw_bin}"}
        stem = Path(resolved).stem
        slug_src = str(harness_id or label or stem).strip().lower()
        hid = re.sub(r"[^a-z0-9-]+", "-", slug_src).strip("-")[:40]
        if not hid:
            hid = re.sub(r"[^a-z0-9-]+", "-", stem.lower()).strip("-")[:40] or "custom-cli"
        kind_norm = "ide" if str(kind or "").strip().lower() == "ide" else "cli"
        if not label:
            label = stem
        with self._lock:
            raw: dict[str, Any] = {"harnesses": []}
            if self.config_path.exists():
                try:
                    loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        raw = loaded
                    elif isinstance(loaded, list):
                        raw = {"harnesses": loaded}
                except Exception:
                    pass
            entries = raw.get("harnesses")
            if not isinstance(entries, list):
                entries = []
            entry: dict[str, Any] = {
                "id": hid,
                "label": label,
                "binary": stem,
                "binaryPath": resolved,
                "kind": kind_norm,
                "supportsExec": kind_norm == "cli",
                "supportsAcp": bool(supports_acp and kind_norm == "cli"),
                "acpArgs": ["acp"] if (supports_acp and kind_norm == "cli") else [],
                "defaultModel": "".join(ch for ch in str(default_model or "").strip() if ord(ch) >= 32)[:120],
                "description": "".join(ch for ch in str(description or "").strip() if ord(ch) >= 32)[:200] or f"Custom {kind_norm.upper()} ({stem})",
                "custom": True,
            }
            entries = [e for e in entries if not (isinstance(e, dict) and str(e.get("id") or "").strip().lower() == hid)]
            entries.append(entry)
            raw["harnesses"] = entries
            tmp = self.config_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.config_path)
            self._invalidate_probe_cache()
            self._catalogs.clear()
        data = self.list_harnesses(force_probe=True)
        item = next((x for x in data["items"] if x["id"] == hid), None)
        return {"ok": True, "harnessId": hid, "harness": item, "items": data["items"], "message": f"已导入 {label}"}

    def remove_custom_harness(self, harness_id: str) -> dict[str, Any]:
        hid = str(harness_id or "").strip().lower()
        if any(x["id"] == hid for x in DEFAULT_HARNESSES):
            return {"ok": False, "error": "内置 Harness 不可删除"}
        with self._lock:
            raw: dict[str, Any] = {"harnesses": []}
            if self.config_path.exists():
                try:
                    loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        raw = loaded
                except Exception:
                    pass
            entries = [e for e in (raw.get("harnesses") or []) if not (isinstance(e, dict) and str(e.get("id") or "").strip().lower() == hid)]
            raw["harnesses"] = entries
            tmp = self.config_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, self.config_path)
            self._invalidate_probe_cache()
            self._catalogs.clear()
        data = self.list_harnesses(force_probe=True)
        return {"ok": True, "harnessId": hid, "items": data["items"]}

    @staticmethod
    def _resolve_binary(spec: dict[str, Any], binary: str) -> str | None:
        """优先使用显式配置，随后读取网关启动后安装器更新的系统路径。"""
        env_key = f"FLOWOPS_{str(spec.get('id') or '').upper().replace('-', '_')}_BIN"
        for candidate in (spec.get("binaryPath"), os.environ.get(env_key)):
            if candidate and (path := cli_setup.valid_executable(str(candidate).strip())):
                return path
        return cli_setup.resolve_cli(binary, spec.get("winPaths") or (), aliases=spec.get("binaryAliases") or ())

    def models(self, harness, cwd="", refresh=False):
        if refresh:
            with self._lock:
                self._invalidate_probe_cache()
        spec = self._get_harness_spec(harness)
        if not spec:
            return {"ok": False, "error": f"未知 Harness: {harness}"}
        if spec.get("supportsApiStream") or str(harness).strip().lower() == "openai-api":
            providers = [p for p in self.openai_store.list_providers() if p.get("useForChat", True)]
            return {
                "ok": True,
                "models": [
                    {"id": p["id"], "name": f"{p['name']} ({p['model']})", "model": p["model"]}
                    for p in providers
                ],
                "version": "OpenAI-Compatible SSE",
            }
        directory = (Path(cwd) if cwd else self.repo_root).resolve()
        if directory not in {Path(w["path"]).resolve() for w in self.discover_worktrees()}:
            return {"ok": False, "error": "请选择已登记的工作目录"}
        binary = spec.get("resolvedPath") or ""
        if not spec.get("binary"):
            key = (harness, "__ide__", directory)
            with self._lock:
                cached = self._catalogs.get(key)
                if cached and not refresh and time.monotonic() - cached[0] < 60:
                    return cached[1]
            result = cli_setup.probe_ide_models(harness, spec, _identity)
            result.update(ok=True, version="")
            with self._lock:
                if len(self._catalogs) >= 128:
                    self._catalogs.clear()
                self._catalogs[key] = (time.monotonic(), result)
            return result
        key = (harness, binary, directory)
        with self._lock:
            cached = self._catalogs.get(key)
            if cached and not refresh and time.monotonic() - cached[0] < 60:
                return cached[1]
        result = cli_setup.probe_models(harness, binary, directory)
        result.update(ok=True, version=cli_setup.probe_version(harness, binary, directory) if binary else "")
        with self._lock:
            if len(self._catalogs) >= 128:
                self._catalogs.clear()
            self._catalogs[key] = (time.monotonic(), result)
        return result

    @staticmethod
    def _tail_output(result) -> str:
        raw = ""
        for attr in ("stderr", "stdout"):
            val = getattr(result, attr, None)
            if isinstance(val, str) and val.strip():
                raw = val.strip()
                break
        if not raw:
            return ""
        cleaned = "".join(ch if ch >= " " or ch == "\n" else " " for ch in raw)
        return cleaned.splitlines()[-1][:240]

    def _any_job_running(self) -> bool:
        return any(j.get("status") == "running" for j in self._install_jobs.values()) or \
               any(j.get("status") == "running" for j in self._update_jobs.values())

    def install(self, harness, status_only=False):
        with self._lock:
            job = self._install_jobs.get(harness)
            if status_only or (job and job["status"] == "running"):
                return {"ok": True, **(job or {"status": "idle"})}
            if self._any_job_running():
                return {"ok": False, "error": "另一个 CLI 正在安装或更新，请等它完成"}
            spec = next((x for x in self._load_specs() if x["id"] == harness), None)
            if spec and spec.get("registryOnly") and str((spec.get("acpRegistry") or {}).get("distributionType") or "") == "binary":
                self._install_jobs[harness] = {"status": "running"}
                threading.Thread(target=self._run_registry_install, args=(harness,), daemon=True).start()
                return {"ok": True, "status": "running"}
            info = cli_setup.install_info(harness) or (acp_registry.install_hint(spec or {}) if spec else {})
            if not info.get("canInstall"):
                return {"ok": False, "error": info.get("message") or "请使用官方安装入口或先安装所需包管理器"}
            command = info["command"]
            manager = cli_setup.resolve_cli(command[0])
            if not manager:
                return {"ok": False, "error": "包管理器不可用"}
            self._install_jobs[harness] = {"status": "running"}
        threading.Thread(target=self._run_install, args=(harness, [manager, *command[1:]]),
                         daemon=True).start()
        return {"ok": True, "status": "running"}

    def _run_with_fallback(self, argv: list[str], timeout: float = 180.0):
        attempts = cli_setup.build_install_attempts(argv)
        last_result = None
        last_channel = "官方直连"
        for channel, cmd, env_patch in attempts:
            last_channel = channel
            env = dict(os.environ)
            for k, v in env_patch.items():
                if v == "":
                    env.pop(k, None)
                else:
                    env[k] = v
            try:
                res = subprocess.run(
                    cmd, cwd=self.state_dir, stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    timeout=timeout, env=env, creationflags=_CREATE_NO_WINDOW,
                )
                last_result = res
                if res.returncode == 0:
                    return res, channel
            except (OSError, subprocess.SubprocessError) as exc:
                last_result = exc
        return last_result, last_channel

    def _run_registry_install(self, harness: str) -> None:
        try:
            spec = next((x for x in self._load_specs() if x["id"] == harness), None)
            reg = (spec or {}).get("acpRegistry") or {}
            registry = acp_registry.load_registry(self.state_dir / "acp-registry")
            entry = acp_registry.agent_by_id(registry, str(reg.get("id") or ""))
            if not entry:
                job = {"status": "failed", "error": "ACP Registry entry unavailable; refresh registry or check network"}
            else:
                result = acp_registry.ensure_binary_distribution(entry, self.state_dir)
                if result.get("ok"):
                    job = {"status": "succeeded", "path": result.get("path") or "", "sha256Verified": bool(result.get("sha256Verified"))}
                else:
                    job = {"status": "failed", "error": str(result.get("error") or "ACP Registry binary install failed")}
        except Exception as exc:
            job = {"status": "failed", "error": f"ACP Registry install failed: {exc}"}
        with self._lock:
            self._install_jobs[harness] = job
            self._invalidate_probe_cache()
            self._catalogs.clear()

    def _run_install(self, harness, argv):
        try:
            result, channel = self._run_with_fallback(argv, timeout=180.0)
            spec = next(x for x in self._load_specs() if x["id"] == harness)
            if isinstance(result, Exception):
                job = {"status": "failed", "error": f"安装失败或超时（{channel}）：{result}"}
            elif result is None or result.returncode != 0:
                detail = self._tail_output(result) if result is not None else ""
                code = result.returncode if result is not None else -1
                err = f"安装退出码 {code}（已尝试直连/国内镜像/本机代理，最后通道 {channel}）" + (f"：{detail}" if detail else "，请在终端检查安装")
                job = {"status": "failed", "error": err}
            elif not self._resolve_binary(spec, spec["binary"]):
                job = {"status": "failed", "error": "安装器已完成，请在 Harness 中心指定 CLI 的安装路径"}
            else:
                job = {"status": "succeeded", "channel": channel}
        except (OSError, subprocess.SubprocessError):
            job = {"status": "failed", "error": "安装失败或超时，请打开官方安装说明"}
        with self._lock:
            self._install_jobs[harness] = job
            self._invalidate_probe_cache()
            self._update_cache.pop(harness, None)
            self._catalogs.clear()

    def check_updates(self, harness: str = "", force: bool = False) -> dict[str, Any]:
        hid = str(harness or "").strip().lower()
        specs = self._load_specs()
        if hid:
            targets = [sp for sp in specs if sp["id"] == hid]
            if not targets:
                return {"ok": False, "error": f"未知 Harness: {harness}"}
        else:
            targets = [sp for sp in specs if (sp.get("kind") or ("cli" if sp.get("binary") else "ide")) == "cli"]

        now = time.monotonic()
        results: dict[str, dict[str, Any]] = {}
        to_check: list[tuple[str, str]] = []
        for sp in targets:
            sid = sp["id"]
            if not force:
                with self._lock:
                    cached = self._update_cache.get(sid)
                    if cached and (now - cached[0]) < 300.0:
                        results[sid] = dict(cached[1])
                        continue
            binary = str(sp.get("binary") or "").strip()
            resolved = self._resolve_binary(sp, binary) if binary else None
            to_check.append((sid, resolved or ""))

        if to_check:
            def _one(pair: tuple[str, str]) -> tuple[str, dict[str, Any]]:
                sid, bin_path = pair
                return sid, cli_setup.check_update(sid, bin_path, self.repo_root)

            with ThreadPoolExecutor(max_workers=min(6, len(to_check))) as pool:
                for sid, info in pool.map(_one, to_check):
                    results[sid] = info
                    with self._lock:
                        self._update_cache[sid] = (time.monotonic(), dict(info))
            with self._lock:
                self._invalidate_probe_cache()

        return {
            "ok": True,
            "items": results,
            "checkedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def update(self, harness: str, status_only: bool = False) -> dict[str, Any]:
        hid = str(harness or "").strip().lower()
        with self._lock:
            job = self._update_jobs.get(hid)
            if status_only or (job and job["status"] == "running"):
                return {"ok": True, **(job or {"status": "idle"})}
            if self._any_job_running():
                return {"ok": False, "error": "另一个 CLI 正在安装或更新，请等它完成"}
            spec = self._get_harness_spec(hid)
            if not spec:
                return {"ok": False, "error": f"未知 Harness: {harness}"}
            binary = spec.get("resolvedPath") or ""
            if not binary:
                return {"ok": False, "error": f"{spec.get('label') or hid} 尚未安装，请先点击一键安装"}
            argv = cli_setup.update_command(hid, binary)
            if not argv:
                return {"ok": False, "error": "当前 CLI 未配置可用的官方更新命令"}
            if os.name == "nt" and str(argv[0]).lower().endswith((".cmd", ".bat")):
                argv = ["cmd.exe", "/c", *argv]
            self._update_jobs[hid] = {"status": "running"}
        threading.Thread(target=self._run_update, args=(hid, argv), daemon=True).start()
        return {"ok": True, "status": "running"}

    def _run_update(self, harness: str, argv: list[str]) -> None:
        try:
            result, channel = self._run_with_fallback(argv, timeout=180.0)
            if isinstance(result, Exception):
                job: dict[str, Any] = {"status": "failed", "error": f"更新失败或超时（{channel}）：{result}"}
            elif result is None or result.returncode != 0:
                detail = self._tail_output(result) if result is not None else ""
                code = result.returncode if result is not None else -1
                err = f"更新命令退出码 {code}（已尝试直连/国内镜像/本机代理，最后通道 {channel}）" + (f"：{detail}" if detail else "，请在终端检查更新")
                job = {"status": "failed", "error": err}
            else:
                spec = next((x for x in self._load_specs() if x["id"] == harness), None)
                resolved = self._resolve_binary(spec, str(spec.get("binary") or "")) if spec and spec.get("binary") else ""
                check = cli_setup.check_update(harness, resolved or "", self.repo_root)
                with self._lock:
                    self._update_cache[harness] = (time.monotonic(), dict(check))
                job = {"status": "succeeded", "version": check.get("installedVersion") or check.get("installedRaw") or "",
                       "update": check, "channel": channel}
        except (OSError, subprocess.SubprocessError):
            job = {"status": "failed", "error": "更新失败或超时，请打开官方说明"}
        with self._lock:
            self._update_jobs[harness] = job
            self._invalidate_probe_cache()
            self._catalogs.clear()

    def _get_harness_spec(self, harness_id: str) -> dict[str, Any] | None:
        hid = (harness_id or "").strip().lower()
        for item in self.list_harnesses().get("items") or []:
            if item["id"].lower() == hid:
                return item
        return None

    def _build_argv(self, spec: dict[str, Any], prompt: str, model: str = "", permission_mode: str = "default", effort: str = "") -> list[str]:
        resolved = spec.get("resolvedPath") or spec.get("binary") or spec["id"]
        hid = spec["id"]
        model = (model or self._model_state(spec).get("effectiveModel") or "").strip()
        # agy Orchestrator 与带档位后缀的模型不接受外部 --effort，按模型策略收敛避免命令报错。
        effort = cli_setup.normalize_effort_for_model(hid, model, effort or spec.get("configuredEffort") or "")
        perm = (permission_mode or "default").strip().lower()
        template = spec.get("argsTemplate") or []

        if template:
            args = []
            for tok in template:
                s = str(tok).replace("{prompt}", prompt).replace("{model}", model).replace("{effort}", effort)
                if s:
                    args.append(s)
        elif hid == "codex":
            args = ["exec", "--skip-git-repo-check"]
            if perm == "read-only":
                args.extend(["-s", "read-only"])
            elif perm == "workspace-write":
                args.extend(["-s", "workspace-write"])
            elif perm in ("approve-for-me", "full-auto"):
                args.append("--approve-for-me")
            elif perm == "danger-full-access":
                args.extend(["-s", "danger-full-access"])
            elif perm in ("bypass", "dangerous", "bypasspermissions", "yolo", "yes"):
                args.append("--dangerously-bypass-approvals-and-sandbox")
            if effort:
                args.extend(["-c", f"model_reasoning_effort={effort}"])
            if model:
                args.extend(["-m", model])
            args.append(prompt)
        elif hid == "devin":
            # devin --print 在未信任目录/新 worktree 默认拒绝执行，显式关闭工作区信任拦截。
            args = ["--respect-workspace-trust", "false"]
            devin_perm = {
                "auto": "auto", "read-only": "auto",
                "accept-edits": "accept-edits", "workspace-write": "accept-edits",
                "smart": "smart", "full-auto": "smart",
                "dangerous": "dangerous", "bypass": "dangerous",
                "bypasspermissions": "dangerous", "danger-full-access": "dangerous",
                "yolo": "dangerous", "yes": "dangerous",
            }.get(perm)
            if devin_perm:
                args.extend(["--permission-mode", devin_perm])
            if model:
                args.extend(["--model", model])
            args.extend(["--print", prompt])
        elif hid == "claude-code":
            args = ["-p", prompt]
            claude_perm = {
                "plan": "plan", "read-only": "plan",
                "manual": "manual",
                "acceptedits": "acceptEdits", "workspace-write": "acceptEdits",
                "dontask": "dontAsk",
                "auto": "auto", "full-auto": "auto",
                "bypasspermissions": "bypassPermissions", "bypass": "bypassPermissions",
                "dangerous": "bypassPermissions", "danger-full-access": "bypassPermissions",
                "yolo": "bypassPermissions", "yes": "bypassPermissions",
            }.get(perm)
            if claude_perm == "bypassPermissions":
                args.extend(["--dangerously-skip-permissions", "--permission-mode", "bypassPermissions"])
            elif claude_perm:
                args.extend(["--permission-mode", claude_perm])
            if effort:
                args.extend(["--effort", effort])
            if model:
                args.extend(["--model", model])
        elif hid == "codebuddy":
            args = ["-p", prompt]
            codebuddy_perm = {
                "plan": "plan", "read-only": "plan",
                "acceptedits": "acceptEdits", "workspace-write": "acceptEdits",
                "dontask": "dontAsk",
                "auto": "auto", "full-auto": "auto",
                "bypasspermissions": "bypassPermissions", "bypass": "bypassPermissions",
                "dangerous": "bypassPermissions", "danger-full-access": "bypassPermissions",
                "yolo": "bypassPermissions", "yes": "bypassPermissions",
            }.get(perm)
            if codebuddy_perm:
                args.extend(["--permission-mode", codebuddy_perm])
            if effort:
                args.extend(["--effort", effort])
            if model:
                args.extend(["--model", model])
        elif hid == "opencode":
            args = ["run"]
            if perm in ("plan", "read-only"):
                args.extend(["--agent", "plan"])
            elif perm in ("auto", "workspace-write", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo", "yes"):
                args.append("--auto")
            if model:
                eff_model = f"{model}#{effort}" if (effort and "#" not in model) else model
                args.extend(["-m", eff_model])
            args.append(prompt)
        elif hid == "gemini-cli":
            args = ["-p", prompt]
            if perm in ("plan", "read-only"):
                args.extend(["--approval-mode", "plan"])
            elif perm in ("auto_edit", "workspace-write"):
                args.extend(["--approval-mode", "auto_edit"])
            elif perm == "sandbox-auto_edit":
                args.extend(["--sandbox", "--approval-mode", "auto_edit"])
            elif perm == "sandbox-yolo":
                args.extend(["--sandbox", "--approval-mode", "yolo"])
            elif perm in ("yolo", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yes"):
                args.extend(["--approval-mode", "yolo"])
            if model:
                args.extend(["-m", model])
        elif hid == "agy":
            args = []
            if perm in ("plan", "read-only"):
                args.extend(["--mode", "plan"])
            elif perm in ("accept-edits", "workspace-write"):
                args.extend(["--mode", "accept-edits"])
            elif perm == "sandbox-accept-edits":
                args.extend(["--sandbox", "--mode", "accept-edits"])
            elif perm in ("auto", "full-auto"):
                args.extend(["--mode", "auto"])
            elif perm == "sandbox-auto":
                args.extend(["--sandbox", "--mode", "auto"])
            elif perm in ("bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo", "yes"):
                args.append("--dangerously-skip-permissions")
            if effort:
                args.extend(["--effort", effort])
            if model:
                args.extend(["--model", model])
            args.append(f"--print={prompt}")
        elif hid == "aider":
            args = ["--message", prompt]
            if perm == "dry-run":
                args.append("--dry-run")
            elif perm == "yes-no-commit":
                args.extend(["--yes", "--no-auto-commits"])
            elif perm in ("yes", "workspace-write", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo"):
                args.append("--yes")
            if effort:
                args.extend(["--reasoning-effort", effort])
            if model:
                args.extend(["--model", model])
        elif hid == "zcode":
            zmode = "build"
            if perm in ("plan", "read-only"):
                zmode = "plan"
            elif perm in ("edit", "workspace-write", "accept-edits", "acceptedits"):
                zmode = "edit"
            elif perm in ("guarded", "smart", "auto"):
                zmode = "guarded"
            elif perm in ("yolo", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yes"):
                zmode = "yolo"
            args = ["--prompt", prompt, "--mode", zmode, "--output-format", "json", "--no-color"]
            if effort:
                args.extend(["--effort", effort])
            if model and "/" in model:
                args.extend(["--model", model])
        elif hid == "minimax-code":
            mc_perm = "smart"
            if perm in ("full", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo", "yes"):
                mc_perm = "full"
            elif perm == "off":
                mc_perm = "off"
            args = ["exec", "--prompt-mode", "coding", "--permission", mc_perm, "--output-format", "json"]
            if effort:
                args.extend(["--effort", effort])
            if model:
                args.extend(["--model", model])
            args.append(prompt)
        elif hid == "grok":
            args = ["--no-auto-update", "-p", prompt, "--output-format", "json"]
            gperm = "default"
            if perm in ("plan", "read-only"):
                gperm = "plan"
            elif perm in ("acceptedits", "accept-edits", "workspace-write", "edit"):
                gperm = "acceptEdits"
            elif perm in ("auto",):
                gperm = "auto"
            elif perm in ("dontask", "dont-ask"):
                gperm = "dontAsk"
            elif perm in ("always-approve", "yolo", "full-auto", "bypass", "dangerous", "bypasspermissions", "danger-full-access", "yes"):
                gperm = "bypassPermissions"
            args.extend(["--permission-mode", gperm])
            if effort:
                args.extend(["--effort", effort])
            if model:
                args.extend(["-m", model])
        elif hid == "deepseek-harness":
            args = ["--profile", "headless", prompt]
        else:
            args = [prompt]

        argv = [resolved, *args]
        if os.name == "nt" and resolved.lower().endswith((".cmd", ".bat")):
            return ["cmd.exe", "/c", resolved, *args]
        if os.name == "nt" and resolved.lower().endswith(".ps1"):
            return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", resolved, *args]
        return argv

    def _resolve_cwd(self, task: dict, requested_cwd: str = "") -> tuple[bool, str]:
        cand = (requested_cwd or "").strip()
        if not cand and task.get("worktree"):
            wt = Path(str(task["worktree"]))
            if not wt.is_absolute():
                wt = self.repo_root / wt
            if wt.is_dir():
                cand = str(wt.resolve())
        if not cand:
            return True, str(self.repo_root)
        p = Path(cand)
        if not p.is_absolute():
            p = (self.repo_root / p).resolve()
        if not p.is_dir():
            return False, f"工作目录不存在: {p}"
        return True, str(p)

    def switch_and_dispatch(
        self,
        task_id: Any,
        target_harness: str,
        *,
        actor: str = "operator",
        model: str = "",
        exec_mode: str = "handoff",
        permission_mode: str = "default",
        effort: str = "",
        instruction: str = "",
        cwd: str = "",
        isolation: str = "shared",
        cancel_running: bool = True,
        timeout_sec: int = 900,
        is_local: bool = False,
        open_client: bool = True,
    ) -> dict[str, Any]:
        try:
            tid = int(task_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"无效任务 ID: {task_id}"}

        exec_mode = (exec_mode or "handoff").strip().lower()
        if exec_mode not in ("handoff", "dry_run", "exec"):
            return {"ok": False, "error": f"不支持的 execMode: {exec_mode}"}

        spec = self._get_harness_spec(target_harness)
        if not spec:
            return {"ok": False, "error": f"未知 Harness: {target_harness}"}

        norm_perm = self._normalize_permission(spec["id"], spec.get("kind") or "cli", permission_mode)
        if norm_perm is None:
            return {"ok": False, "error": f"不支持的 permissionMode: {permission_mode}"}
        permission_mode = norm_perm

        effort = (effort or "").strip()
        if effort and not cli_setup.EFFORT_ID.fullmatch(effort):
            return {"ok": False, "error": f"不支持的档位值: {effort}"}

        if exec_mode == "exec":
            if not spec.get("supportsExec"):
                return {"ok": False, "error": f"{spec['label']} 为 IDE/API 型 Harness，不支持后台 CLI 执行；请使用 handoff 或 dry_run 模式"}
            if not spec.get("available"):
                return {"ok": False, "error": f"{spec['label']} ({spec.get('binary')}) 未在本机 PATH 中找到"}

        cwd_ok, resolved_cwd = self._resolve_cwd({}, cwd)
        if not cwd_ok:
            return {"ok": False, "error": resolved_cwd}

        created_wt: dict[str, Any] | None = None
        iso_mode = str(isolation or "shared").strip().lower()
        if iso_mode == "auto":
            if exec_mode == "handoff" or cwd:
                iso_mode = "shared"
            else:
                from . import worktree_policy
                dec = worktree_policy.decide_isolation(
                    repo_root=self.repo_root, task={"id": tid}, purpose="session", cwd=cwd,
                )
                iso_mode = "worktree" if dec["mode"] == "worktree" else "shared"
        if iso_mode not in ("shared", "worktree"):
            return {"ok": False, "error": "isolation 必须为 shared / worktree / auto"}
        if iso_mode == "worktree" and cwd:
            return {"ok": False, "error": "Worktree 隔离不接受自定义 cwd"}
        if iso_mode == "worktree" and not cwd:
            existing_wt = ""
            with self.board.lock:
                t_mem = self.board._find(tid)
                if t_mem:
                    existing_wt = str(t_mem.get("worktree") or "").strip()
            if not existing_wt:
                t_db, _, _ = self.board.storage.get_task_full(tid)
                existing_wt = str((t_db or {}).get("worktree") or "").strip()
            need_create = not existing_wt
            from . import worktree_auto
            wt_repo = worktree_auto.resolve_repo_root(self.board, task_id=tid, worktree_path=existing_wt)
            if existing_wt:
                ep = Path(existing_wt)
                if not ep.is_absolute():
                    ep = wt_repo / ep
                need_create = not ep.is_dir()
            if need_create:
                wt_res = worktree_mgr.ensure_worktree(wt_repo, tid, run_setup=False)
                if not wt_res.get("ok"):
                    return {"ok": False, "error": wt_res.get("error") or "创建独立 Worktree 失败"}
                created_wt = wt_res
                resolved_cwd = str(wt_res["path"])
            else:
                registered = worktree_mgr.list_worktrees(wt_repo, include_stats=False)
                if not any(not w.get("isMain") and Path(w["path"]).resolve() == ep.resolve() for w in registered):
                    return {"ok": False, "error": "任务 Worktree 未注册，拒绝在共享目录执行"}
                resolved_cwd = str(ep.resolve())

        # Cancel any currently running run on this task if requested
        prev_runs = self.board.storage.query_runs(task_id=tid, page=1, page_size=5).get("items") or []
        prev_run = prev_runs[0] if prev_runs else None
        if cancel_running:
            for r in prev_runs:
                if r.get("status") in ("queued", "running"):
                    self.cancel_run(r["id"], actor=actor)

        if exec_mode == "exec":
            with self._lock:
                live_count = len(self._procs)
            if live_count >= self.max_concurrent:
                return {"ok": False, "error": f"并发执行已达上限 ({self.max_concurrent})，请先等待或取消其他任务"}

        rich_context = ""
        chat_mgr = getattr(self.board, "chat", None)
        if chat_mgr is not None and hasattr(chat_mgr, "build_context_seed"):
            try:
                built = chat_mgr.build_context_seed(
                    task_id=tid,
                    target_harness=spec["id"],
                    source="auto",
                    instruction=instruction,
                    budget=36000,
                )
                if built.get("ok") and built.get("seed"):
                    rich_context = str(built["seed"])
            except Exception:
                rich_context = ""

        with self.board.lock:
            task = self.board._find(tid)
            if not task:
                task_db, msgs_db, _ = self.board.storage.get_task_full(tid)
                if not task_db:
                    return {"ok": False, "error": f"任务 #{tid} 不存在"}
                task = task_db
                messages = msgs_db
                in_memory = False
            else:
                messages = list(task.get("messages") or [])
                in_memory = True

            if not cwd and not created_wt:
                ok_wt, wt_cwd = self._resolve_cwd(task, "")
                if ok_wt:
                    resolved_cwd = wt_cwd

            prev_harness = str(task.get("active_harness") or (task.get("client") or {}).get("harness") or "")
            eff_model = (model or self._model_state(spec).get("effectiveModel") or "").strip()
            eff_effort = cli_setup.normalize_effort_for_model(spec["id"], eff_model, effort or spec.get("configuredEffort") or "")
            kb_block = ""
            if not rich_context:
                try:
                    from . import kb_curator
                    kb_block = kb_curator.render_prompt_kb_block(
                        self.board, str(task.get("project") or "_global"),
                        objective=f"{task.get('title') or ''} {instruction}", max_tokens=220,
                    )
                except Exception:
                    kb_block = ""
            prompt = build_handoff_prompt(task, messages, prev_run, instruction=instruction,
                                          permission_mode=permission_mode, effort=eff_effort,
                                          rich_context=rich_context, kb_block=kb_block)
            argv = self._build_argv(spec, prompt, model=eff_model,
                                    permission_mode=permission_mode, effort=eff_effort) if spec.get("supportsExec") else []
            cmd_preview = _format_cmd_preview(argv) if argv else f"# Handoff to {spec['label']} ({spec['id']})"

            if in_memory:
                if created_wt and created_wt.get("path"):
                    task["worktree"] = str(created_wt["path"])[:512]
                task["active_harness"] = spec["id"]
                task["updated_at"] = time.time()
                extra = []
                if eff_model:
                    extra.append(eff_model)
                if eff_effort:
                    extra.append(f"effort={eff_effort}")
                if permission_mode and permission_mode != "default":
                    extra.append(f"perm={permission_mode}")
                note_msg = f"切换执行引擎 → {spec['label']}" + (f" ({', '.join(extra)})" if extra else "") + f" [{exec_mode}]"
                if instruction:
                    note_msg += f"：{instruction[:120]}"
                self.board._say_locked(task, actor or "operator", note_msg)
                self.board._save(event_type="harness_switch", task_id=tid, actor=actor)

        initial_status = "handoff" if exec_mode == "handoff" else "queued"
        run = self.board.storage.create_run(
            task_id=tid,
            harness=spec["id"],
            model=eff_model,
            agent_name=actor or "operator",
            exec_mode=exec_mode,
            status=initial_status,
            prompt=prompt,
            cmd_preview=cmd_preview,
            cwd=resolved_cwd,
            switched_from_run_id=prev_run["id"] if prev_run else None,
            switched_from_harness=prev_harness,
        )
        run_id = int(run["id"])
        log_file = self.runs_dir / f"run-{run_id}.log"
        run = self.board.storage.update_run(run_id, log_path=str(log_file)) or run

        if exec_mode == "handoff":
            ide_launch: dict[str, Any] | None = None
            ide_lines: list[str] = []
            if spec.get("kind") == "ide" and is_local and open_client:
                ide_launch = client_launcher.launch_ide(
                    spec["id"],
                    resolved_cwd,
                    prompt=prompt,
                    configured_path=str(spec.get("configuredPath") or ""),
                    label=str(spec.get("label") or spec["id"]),
                    copy_clipboard=True,
                )
                ide_lines = [
                    f"[ide-launch] action={ide_launch.get('action') or 'unknown'} | running={ide_launch.get('running')} | launched={ide_launch.get('launched')} | clipboardCopied={ide_launch.get('clipboardCopied')}",
                ]
                if ide_launch.get("executable"):
                    ide_lines.append(f"[ide-exec] {ide_launch['executable']}")
                if ide_launch.get("message"):
                    ide_lines.append(f"[ide-msg] {ide_launch['message']}")
                elif ide_launch.get("error"):
                    ide_lines.append(f"[ide-err] {ide_launch['error']}")
            header_parts = [
                f"[harness] handoff ready -> {spec['label']} ({spec['id']})",
                f"[cwd] {resolved_cwd}",
                f"[cmd] {cmd_preview}",
                *ide_lines,
                f"{'=' * 60}\n{prompt}\n",
            ]
            header = "\n".join(header_parts)
            log_file.write_text(header, encoding="utf-8")
            run = self.board.storage.update_run(
                run_id,
                finished_at=time.time(),
                duration_ms=0,
                output_tail=header[-2000:],
            ) or run
            self.board.notify_change("run_handoff", task_id=tid, run_id=run_id, actor=actor)
            out: dict[str, Any] = {"ok": True, "run": run, "prompt": prompt, "cmdPreview": cmd_preview}
            if ide_launch is not None:
                out["ideLaunch"] = ide_launch
                out["clipboardCopied"] = bool(ide_launch.get("clipboardCopied"))
            return out

        if exec_mode == "dry_run":
            t = threading.Thread(
                target=self._run_dry,
                args=(run_id, tid, spec, eff_model, eff_effort, permission_mode, resolved_cwd, cmd_preview, prompt, task.get("scope") or []),
                daemon=True,
                name=f"board-dry-{run_id}",
            )
            t.start()
            return {"ok": True, "run": run, "prompt": prompt, "cmdPreview": cmd_preview}

        # exec_mode == "exec"
        clipboard_copied = client_launcher.copy_to_host_clipboard(prompt) if is_local else False
        t = threading.Thread(
            target=self._run_exec,
            args=(run_id, tid, spec, argv, resolved_cwd, cmd_preview, max(10, int(timeout_sec or 900))),
            kwargs={
                "model": eff_model,
                "permission_mode": permission_mode,
                "effort": eff_effort,
                "instruction": instruction,
            },
            daemon=True,
            name=f"board-exec-{run_id}",
        )
        t.start()
        return {"ok": True, "run": run, "prompt": prompt, "cmdPreview": cmd_preview, "clipboardCopied": clipboard_copied}

    def _run_dry(
        self,
        run_id: int,
        task_id: int,
        spec: dict[str, Any],
        model: str,
        effort: str,
        permission_mode: str,
        cwd: str,
        cmd_preview: str,
        prompt: str,
        scope: list[str],
    ) -> None:
        t0 = time.time()
        self.board.storage.update_run(run_id, status="running", started_at=t0)
        self.board.notify_change("run_started", task_id=task_id, run_id=run_id, actor=spec["id"])
        log_file = self.runs_dir / f"run-{run_id}.log"
        lines = [
            f"[dry-run] {time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"[harness] {spec['label']} ({spec['id']}) model={model or 'default'} effort={effort or 'default'} perm={permission_mode or 'default'}",
            f"[available] {spec.get('available')} binary={spec.get('resolvedPath') or spec.get('binary') or 'N/A'}",
            f"[cwd] {cwd}",
            f"[cmd] {cmd_preview}",
            "[scope-check]",
        ]
        for s in scope[:20]:
            clean = s.split("::", 1)[1] if "::" in s else s
            exists = (Path(cwd) / clean).exists()
            lines.append(f"  - {clean} -> {'EXISTS' if exists else 'VIRTUAL/MISSING'}")
        lines.extend(["", "[handoff-prompt-preview]", prompt[:1500]])
        text = "\n".join(lines) + "\n"
        log_file.write_text(text, encoding="utf-8")
        t1 = time.time()
        dur = int((t1 - t0) * 1000)
        self.board.storage.update_run(
            run_id,
            status="succeeded",
            exit_code=0,
            finished_at=t1,
            duration_ms=dur,
            output_tail=text[-2000:],
        )
        self.board.notify_change("run_finished", task_id=task_id, run_id=run_id, actor=spec["id"])

    @staticmethod
    def _exec_environment(spec: dict[str, Any], permission_mode: str = "default") -> dict[str, str]:
        from . import cli_setup

        env = cli_setup.hydrated_env(
            overlay={
                "PYTHONIOENCODING": "utf-8",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_PAGER": "cat",
                "PAGER": "cat",
                "LESS": "-FRX",
                "GCM_INTERACTIVE": "never",
                "NO_COLOR": "1",
            }
        )
        env.setdefault("CI", "1")
        env.setdefault("TERM", "dumb")
        if spec.get("id") == "deepseek-harness":
            # dsh 不吃权限命令行参数；它只读 DSH_PERMISSION_MODE，且缺省是
            # danger-full-access。网关必须每次显式收敛，不能让宿主 shell 环境越权。
            perm = str(permission_mode or "default").strip().lower()
            if perm in ("plan", "read-only"):
                env["DSH_PERMISSION_MODE"] = "read-only"
            elif perm in ("bypass", "dangerous", "bypasspermissions", "danger-full-access", "yolo", "yes"):
                env["DSH_PERMISSION_MODE"] = "danger-full-access"
            else:
                env["DSH_PERMISSION_MODE"] = "workspace-write"
        return env

    def _run_exec(
        self,
        run_id: int,
        task_id: int,
        spec: dict[str, Any],
        argv: list[str],
        cwd: str,
        cmd_preview: str,
        timeout_sec: int,
        *,
        model: str = "",
        permission_mode: str = "default",
        effort: str = "",
        instruction: str = "",
    ) -> None:
        t0 = time.time()
        log_file = self.runs_dir / f"run-{run_id}.log"
        header_lines = [
            f"[exec] {time.strftime('%Y-%m-%d %H:%M:%S')} | harness={spec['id']} | model={model or 'default'} | permission={permission_mode or 'default'}"
            + (f" | effort={effort}" if effort else "")
            + f" | cwd={cwd}",
            f"[cmd] {cmd_preview}",
        ]
        if instruction.strip():
            header_lines.append(f"[instruction] {instruction.strip()}")
        header_lines.append("=" * 60 + "\n")
        header = "\n".join(header_lines)
        log_file.write_text(header, encoding="utf-8")

        proc: subprocess.Popen | None = None
        try:
            from . import platform_compat

            env = self._exec_environment(spec, permission_mode)
            proc = subprocess.Popen(
                argv,
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=platform_compat.popen_creationflags(windowless=True),
                start_new_session=(os.name != "nt"),
            )
            with self._lock:
                self._procs[run_id] = proc
            self.board.storage.update_run(
                run_id, status="running", pid=proc.pid, started_at=t0, output_tail=header[-2000:]
            )
            self.board.notify_change("run_started", task_id=task_id, run_id=run_id, actor=spec["id"])

            tail_buf = [header]
            last_flush = time.time()
            timed_out = False

            def _watchdog() -> None:
                nonlocal timed_out
                if proc and proc.poll() is None:
                    timed_out = True
                    self._terminate_proc(proc)

            timer = threading.Timer(timeout_sec, _watchdog)
            timer.daemon = True
            timer.start()
            try:
                assert proc.stdout is not None
                with log_file.open("a", encoding="utf-8", errors="replace") as lf:
                    for line in proc.stdout:
                        lf.write(line)
                        lf.flush()
                        tail_buf.append(line)
                        joined = "".join(tail_buf)
                        if len(joined) > 4000:
                            tail_buf = [joined[-3000:]]
                        now = time.time()
                        if now - last_flush >= 0.25:
                            last_flush = now
                            self.board.storage.update_run(run_id, output_tail="".join(tail_buf)[-2500:])
                            self.board.notify_change("run_output", task_id=task_id, run_id=run_id, actor=spec["id"])
                code = proc.wait()
            finally:
                timer.cancel()

            t1 = time.time()
            dur = int((t1 - t0) * 1000)
            with self._lock:
                cancelled = run_id in self._cancelled
                self._cancelled.discard(run_id)
                self._procs.pop(run_id, None)

            if cancelled:
                status = "cancelled"
                err = "cancelled by operator"
            elif timed_out:
                status = "failed"
                err = f"timed out after {timeout_sec}s"
            elif code == 0:
                status = "succeeded"
                err = ""
            else:
                status = "failed"
                err = f"exited with code {code}"

            tail_text = "".join(tail_buf)[-2500:]
            self.board.storage.update_run(
                run_id,
                status=status,
                exit_code=code,
                finished_at=t1,
                duration_ms=dur,
                output_tail=tail_text,
                error_text=err,
            )
            with self.board.lock:
                task = self.board._find(task_id)
                if task:
                    self.board._say_locked(
                        task,
                        spec["id"],
                        f"Run #{run_id} {status} (code={code}, {dur / 1000:.1f}s)",
                    )
                    self.board._save(event_type="run_finished", task_id=task_id, actor=spec["id"])
                else:
                    self.board.notify_change("run_finished", task_id=task_id, run_id=run_id, actor=spec["id"])
        except Exception as exc:
            with self._lock:
                self._procs.pop(run_id, None)
                self._cancelled.discard(run_id)
            t1 = time.time()
            err_msg = f"{type(exc).__name__}: {exc}"
            try:
                with log_file.open("a", encoding="utf-8", errors="replace") as lf:
                    lf.write(f"\n[error] {err_msg}\n")
            except OSError:
                pass
            self.board.storage.update_run(
                run_id,
                status="failed",
                finished_at=t1,
                duration_ms=int((t1 - t0) * 1000),
                error_text=err_msg[:400],
            )
            self.board.notify_change("run_failed", task_id=task_id, run_id=run_id, actor=spec["id"])

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen) -> None:
        from . import platform_compat
        platform_compat.kill_process_tree(getattr(proc, "pid", None))

    def cancel_run(self, run_id: Any, actor: str = "") -> dict[str, Any]:
        try:
            rid = int(run_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"无效 run_id: {run_id}"}
        run = self.board.storage.get_run(rid)
        if not run:
            return {"ok": False, "error": f"Run #{rid} 不存在"}
        with self._lock:
            proc = self._procs.get(rid)
            if proc is not None:
                self._cancelled.add(rid)
        if proc is not None:
            self._terminate_proc(proc)
            return {"ok": True, "run": self.board.storage.get_run(rid), "message": f"Run #{rid} 正在终止"}
        if run["status"] in ("queued", "running"):
            now = time.time()
            updated = self.board.storage.update_run(
                rid, status="cancelled", finished_at=now, error_text=f"cancelled by {actor or 'operator'}"
            )
            self.board.notify_change("run_cancelled", task_id=run["taskId"], run_id=rid, actor=actor)
            return {"ok": True, "run": updated, "message": f"Run #{rid} 已取消"}
        return {"ok": False, "error": f"Run #{rid} 当前状态为 {run['status']}，无需取消"}

    def read_log(self, run_id: Any, offset: int = 0, limit: int = 32768) -> dict[str, Any]:
        try:
            rid = int(run_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"无效 run_id: {run_id}"}
        run = self.board.storage.get_run(rid)
        if not run:
            return {"ok": False, "error": f"Run #{rid} 不存在"}
        offset = max(0, int(offset or 0))
        limit = max(1024, min(131072, int(limit or 32768)))
        log_path = Path(run["logPath"]) if run.get("logPath") else (self.runs_dir / f"run-{rid}.log")
        if not log_path.exists():
            return {"ok": True, "run": run, "offset": 0, "nextOffset": 0, "size": 0, "chunk": "", "eof": run["status"] not in ("queued", "running")}
        size = log_path.stat().st_size
        if offset > size:
            offset = size
        with log_path.open("rb") as fh:
            fh.seek(offset)
            raw = fh.read(limit)
        next_offset = offset + len(raw)
        return {
            "ok": True,
            "run": run,
            "offset": offset,
            "nextOffset": next_offset,
            "size": size,
            "chunk": raw.decode("utf-8", "replace"),
            "eof": next_offset >= size and run["status"] not in ("queued", "running"),
        }

    def get_run_detail(self, run_id: Any) -> dict[str, Any]:
        try:
            rid = int(run_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"无效 run_id: {run_id}"}
        run = self.board.storage.get_run(rid)
        if not run:
            return {"ok": False, "error": f"Run #{rid} 不存在"}
        spec = self._get_harness_spec(str(run.get("harness") or ""))
        task_summary: dict[str, Any] | None = None
        tid = run.get("taskId")
        if tid is not None:
            task = None
            with self.board.lock:
                task = self.board._find(int(tid))
            if not task:
                task, _, _ = self.board.storage.get_task_full(int(tid))
            if task:
                task_summary = {
                    "id": task.get("id"),
                    "title": task.get("title") or "",
                    "status": task.get("status") or "",
                    "project": task.get("project") or "",
                    "agent": task.get("agent") or "",
                    "scope": list(task.get("scope") or []),
                }
        log_path = Path(run["logPath"]) if run.get("logPath") else (self.runs_dir / f"run-{rid}.log")
        log_size = log_path.stat().st_size if log_path.exists() else 0
        return {
            "ok": True,
            "run": run,
            "harnessSpec": spec,
            "task": task_summary,
            "logSize": log_size,
        }

    def open_run_terminal(
        self,
        *,
        run_id: Any = None,
        harness: str = "",
        cwd: str = "",
        model: str = "",
        permission_mode: str = "default",
        prompt: str = "",
        task_id: Any = None,
        instruction: str = "",
    ) -> dict[str, Any]:
        run: dict[str, Any] | None = None
        rid: int | None = None
        if run_id not in (None, ""):
            try:
                rid = int(run_id)
            except (TypeError, ValueError):
                return {"ok": False, "error": f"无效 run_id: {run_id}"}
            run = self.board.storage.get_run(rid)
            if not run:
                return {"ok": False, "error": f"Run #{rid} 不存在"}
        hid = (harness or (run.get("harness") if run else "") or "").strip().lower()
        spec = self._get_harness_spec(hid)
        if not spec:
            return {"ok": False, "error": f"未知 Harness: {hid}"}
        if not spec.get("supportsExec"):
            return {"ok": False, "error": f"{spec['label']} 不是 CLI 型 Harness，请使用打开 IDE 功能"}
        if not spec.get("available"):
            return {"ok": False, "error": f"{spec['label']} ({spec.get('binary')}) 未在本机找到"}

        cwd_ok, resolved_cwd = self._resolve_cwd({}, cwd or (run.get("cwd") if run else "") or "")
        if not cwd_ok:
            return {"ok": False, "error": resolved_cwd}

        eff_model = (model or (run.get("model") if run else "") or self._model_state(spec).get("effectiveModel") or "").strip()
        eff_prompt = str(prompt or (run.get("prompt") if run else "") or "").strip()
        if not eff_prompt and task_id not in (None, ""):
            try:
                tid = int(task_id)
                with self.board.lock:
                    task = self.board._find(tid)
                    msgs = list(task.get("messages") or []) if task else []
                if not task:
                    task, msgs, _ = self.board.storage.get_task_full(tid)
                if task:
                    eff_prompt = build_handoff_prompt(task, msgs, run, instruction=instruction, permission_mode=permission_mode)
            except (TypeError, ValueError):
                pass
        return client_launcher.open_cli_terminal(
            spec,
            resolved_cwd,
            self.runs_dir,
            prompt=eff_prompt,
            model=eff_model,
            permission_mode=permission_mode,
            run_id=rid,
        )

    def login_cli(self, harness: str, cwd: str = "") -> dict[str, Any]:
        """Open a visible host terminal running the CLI's login/onboarding command."""
        hid = str(harness or "").strip().lower()
        spec = self._get_harness_spec(hid)
        if not spec:
            return {"ok": False, "error": f"未知 Harness: {hid}"}
        if spec.get("kind") != "cli":
            comp_id = gui_client_bridge.COMPANION_CLI_MAP.get(hid, "")
            if not comp_id:
                return {"ok": False, "error": f"{spec['label']} 不是 CLI 型 Harness，无需终端登录"}
            comp_spec = self._get_harness_spec(comp_id)
            if not comp_spec:
                return {"ok": False, "error": f"{spec['label']} 伴生 CLI ({comp_id}) 未配置，请先安装"}
            hid = comp_id
            spec = comp_spec
        if not spec.get("available"):
            return {"ok": False, "error": f"{spec['label']} ({spec.get('binary')}) 未在本机找到，请先安装"}
        login_meta = cli_setup.login_info(hid)
        if not login_meta.get("supported"):
            return {"ok": False, "error": f"{spec['label']} 暂不支持一键登录，请参考官方说明"}
        resolved_bin = str(spec.get("resolvedPath") or spec.get("binary") or "").strip()
        argv = cli_setup.login_command(hid, resolved_bin)
        if not argv:
            return {"ok": False, "error": f"{spec['label']} 可执行文件路径未解析"}
        cwd_ok, resolved_cwd = self._resolve_cwd({}, cwd or "")
        if not cwd_ok:
            return {"ok": False, "error": resolved_cwd}
        return client_launcher.open_cli_terminal(
            spec,
            resolved_cwd,
            self.runs_dir,
            argv_override=argv,
            mode="login",
        )

    def open_ide_client(
        self,
        *,
        harness: str = "",
        cwd: str = "",
        prompt: str = "",
        run_id: Any = None,
        force_open: bool = False,
    ) -> dict[str, Any]:
        run: dict[str, Any] | None = None
        if run_id not in (None, ""):
            try:
                rid = int(run_id)
                run = self.board.storage.get_run(rid)
            except (TypeError, ValueError):
                run = None
        hid = (harness or (run.get("harness") if run else "") or "").strip().lower()
        spec = self._get_harness_spec(hid)
        if not spec:
            return {"ok": False, "error": f"未知 Harness: {hid}"}
        if spec.get("kind") != "ide" and spec["id"] not in client_launcher.IDE_SPECS:
            return {"ok": False, "error": f"{spec['label']} 不是 IDE 型 Harness"}
        cwd_ok, resolved_cwd = self._resolve_cwd({}, cwd or (run.get("cwd") if run else "") or "")
        if not cwd_ok:
            return {"ok": False, "error": resolved_cwd}
        eff_prompt = str(prompt or (run.get("prompt") if run else "") or "")
        return client_launcher.launch_ide(
            spec["id"],
            resolved_cwd,
            prompt=eff_prompt,
            configured_path=str(spec.get("configuredPath") or ""),
            label=str(spec.get("label") or spec["id"]),
            copy_clipboard=True,
            force_open=force_open,
        )
