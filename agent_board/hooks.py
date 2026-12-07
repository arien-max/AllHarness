"""Automatic edit/command/pre-commit guardrails and CLI hook templates for AllHarness.

Turns cooperative scope claims and safety redlines into automatic pre-edit,
pre-command, and pre-commit checks for Claude Code, Gemini CLI, Cursor,
OpenCode, Codex, and Git, with one-click conflict-to-worktree fork suggestions
when another agent owns or locks the target file.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_MANAGED_BEGIN = "# ALLHARNESS-HOOK:BEGIN"
_MANAGED_END = "# ALLHARNESS-HOOK:END"

SUPPORTED_TARGETS = ("claude", "gemini", "cursor", "opencode", "codex", "git")

# Protected repository paths that hooks always block from direct agent edits/commits.
_PROTECTED_EXACT_NAMES = frozenset({
    ".keys",
    "secrets.local.env",
    "id_rsa",
    "id_ed25519",
})
_PROTECTED_DIR_PREFIXES = (
    ".git/",
    "backups/",
    "frontend/dist/",
)
_PROTECTED_SUFFIXES = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
)

# High-confidence dangerous shell command rules (PreToolUse Bash/Shell guard).
# Designed to block hard redlines without false positives on normal dev commands.
_COMMAND_RULES: tuple[tuple[str, re.Pattern[str], str, str], ...] = (
    (
        "force_push",
        re.compile(r"\bgit\s+(?:-[^\s]+\s+)*push\b(?![^\n]*--force-with-lease)(?=[^\n]*(?:\s--force\b|\s-f\b))", re.I),
        "Blocked: raw `git push --force/-f` is forbidden by AllHarness guardrail.",
        "Use `git push --force-with-lease` or push a task branch instead.",
    ),
    (
        "no_verify_commit",
        re.compile(r"\bgit\s+(?:-[^\s]+\s+)*commit\b(?=[^\n]*(?:\s--no-verify\b|\s-n\b))", re.I),
        "Blocked: `git commit --no-verify` bypasses mandatory pre-commit audit_gate & conflict checks.",
        "Fix the pre-commit check failure, or set ALLHARNESS_ALLOW_NO_VERIFY=1 for an explicit emergency override.",
    ),
    (
        "destructive_rm_root",
        re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+(?:/(?:\*|\s|$)|~(?:/|\s|$)|\.(?:/|\s|$))|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*\s+(?:/(?:\*|\s|$)|~(?:/|\s|$)|\.(?:/|\s|$))"),
        "Blocked: destructive recursive deletion targeting root, home, or workspace root.",
        "Target a specific temporary subdirectory instead.",
    ),
    (
        "secret_file_access",
        re.compile(r"(?:^|[;&|>]\s*)(?:cat|type|head|tail|more|less|echo|printf|cp|copy|mv|move|tee|rm|del)\b[^\n]*(?:secrets\.local\.env|\.keys\b)|(?:>{1,2})\s*[\"']?[^\s\"']*(?:secrets\.local\.env|\.keys)(?:[\"']|\s|$)", re.I),
        "Blocked: reading, printing, or modifying protected secret files (`secrets.local.env` / `.keys`) via shell is forbidden.",
        "Use environment-managed credentials or gateway-authorized endpoints instead.",
    ),
)


def _env_truthy(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def _norm_rel(path_value: str, repo_root: Path | None = None) -> str:
    raw = str(path_value or "").strip()
    if not raw:
        return ""
    p = Path(raw)
    if repo_root is not None and p.is_absolute():
        try:
            p = p.resolve().relative_to(repo_root.resolve())
        except Exception:
            pass
    norm = str(p).replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def check_protected_path(file_path: str, repo_root: Path | None = None) -> dict[str, Any] | None:
    """Return a block payload if ``file_path`` hits the non-bypassable protected denylist."""
    rel = _norm_rel(file_path, repo_root)
    if not rel:
        return None
    low = rel.lower().strip("/")
    parts = [p for p in low.split("/") if p]
    base = parts[-1] if parts else ""
    reason = ""
    if base in _PROTECTED_EXACT_NAMES or any(p == ".git" for p in parts):
        reason = f"protected path `{rel}`"
    elif any(low.startswith(pref) or low == pref.rstrip("/") for pref in _PROTECTED_DIR_PREFIXES):
        reason = f"protected directory `{rel}`"
    elif any(base.endswith(suf) for suf in _PROTECTED_SUFFIXES):
        reason = f"protected key/certificate file `{rel}`"
    if not reason:
        return None
    return {
        "ok": True,
        "allowed": False,
        "file": rel,
        "decision": "protected",
        "ruleId": "protected_path",
        "conflicts": [],
        "canForkWorktree": False,
        "message": f"Blocked: editing {reason} is forbidden by AllHarness protected-path guardrail.",
    }


def _scope_matches(scope_items: list[str], target_rel: str) -> bool:
    t = target_rel.lower().rstrip("/")
    if not t:
        return False
    for raw in scope_items or []:
        s = str(raw or "").replace("\\", "/").strip().lstrip("./").rstrip("/").lower()
        if not s:
            continue
        if t == s or t.startswith(s + "/") or s.startswith(t + "/"):
            return True
    return False


def _active_tasks_for_project(board: Any, project: str = "") -> list[dict[str, Any]]:
    page = board.storage.query_tasks(status="active", project=project or "", page=1, page_size=200, include_closed=False)
    return list(page.get("items") or [])


def check_edit(
    board: Any,
    file_path: str,
    *,
    agent: str = "",
    project: str = "",
    task_id: int = 0,
    require_claim: bool | None = None,
    worktree: str = "",
) -> dict[str, Any]:
    """Check whether editing ``file_path`` violates protected paths or conflicts with active claims/locks."""
    from . import conflict_engine, worktree_policy
    repo_root = Path(getattr(board, "repo_root", ".")).resolve() if board is not None else None
    caller_wt = str(worktree or "").strip()
    if repo_root is not None and not caller_wt and Path(file_path).is_absolute():
        iso_kind, iso_wt_root = worktree_policy.detect_self_isolated_worktree(repo_root, str(Path(file_path).parent))
        if iso_kind and iso_wt_root:
            caller_wt = iso_wt_root
    rel = _norm_rel(file_path, Path(caller_wt) if caller_wt else repo_root)
    if not rel:
        return {"ok": True, "allowed": True, "file": "", "decision": "empty"}

    protected = check_protected_path(rel, repo_root)
    if protected is not None:
        return protected

    if board is None:
        return {"ok": True, "allowed": True, "file": rel, "decision": "offline_allowed", "conflicts": []}

    proj = str(project or getattr(board, "default_project", "") or "").strip()
    active = _active_tasks_for_project(board, proj)
    actor = str(agent or "").strip()

    owned_by_me = False
    conflicts: list[dict[str, Any]] = []
    merge_watch: list[dict[str, Any]] = []
    for row in active:
        tid = int(row.get("id") or 0)
        owner = str(row.get("agent") or "").strip()
        scope = list(row.get("scope") or [])
        if not _scope_matches(scope, rel):
            continue
        is_mine = (task_id > 0 and tid == task_id) or (actor and owner == actor)
        if is_mine:
            owned_by_me = True
            continue
        is_excl = bool(row.get("exclusiveLock") or str(row.get("mode") or "").lower() == "exclusive")
        if str(row.get("intent") or "edit") == "read" and not is_excl:
            continue
        row_wt = str(row.get("worktree") or "")
        if not is_excl and conflict_engine.tasks_physically_isolated(caller_wt, row_wt, repo_root):
            merge_watch.append({
                "taskId": tid,
                "agent": owner,
                "title": str(row.get("title") or ""),
                "worktree": row_wt,
            })
            continue
        conflicts.append({
            "taskId": tid,
            "agent": owner,
            "title": str(row.get("title") or ""),
            "exclusiveLock": is_excl,
            "worktree": row_wt,
        })

    if conflicts:
        locked = any(c["exclusiveLock"] for c in conflicts)
        first = conflicts[0]
        return {
            "ok": True,
            "allowed": False,
            "file": rel,
            "decision": "locked" if locked else "blocked",
            "conflicts": conflicts,
            "canForkWorktree": True,
            "suggestedCommand": f'allharness claim --title "Edit {rel}" --scope "{rel}" --fork-worktree',
            "message": (
                f"Blocked: {rel} is {'exclusively locked' if locked else 'claimed'} by "
                f"#{first['taskId']} ({first['agent']}). Fork an isolated worktree or coordinate first."
            ),
        }

    strict_claim = _env_truthy("ALLHARNESS_HOOK_REQUIRE_CLAIM", False) if require_claim is None else bool(require_claim)
    if not owned_by_me and strict_claim:
        return {
            "ok": True,
            "allowed": False,
            "file": rel,
            "decision": "unclaimed_blocked",
            "ruleId": "require_claim",
            "conflicts": [],
            "canForkWorktree": False,
            "suggestedCommand": f'allharness claim --title "Edit {rel}" --scope "{rel}"',
            "message": (
                f"Blocked (strict claim mode): {rel} is not covered by an active claim for "
                f"{actor or 'current agent'}. Claim scope first before editing."
            ),
        }

    decision = "owned" if owned_by_me else ("isolated_worktree" if (caller_wt and merge_watch) else "unclaimed")
    out: dict[str, Any] = {
        "ok": True,
        "allowed": True,
        "file": rel,
        "decision": decision,
        "conflicts": [],
    }
    if merge_watch:
        out["mergeWatch"] = merge_watch
    if not owned_by_me and not (caller_wt and merge_watch):
        out["advisoryWarning"] = f'No active claim covers {rel}; consider running: allharness claim --title "Edit {rel}" --scope "{rel}"'
    return out


def check_command(
    board: Any,
    command: str,
    *,
    agent: str = "",
    project: str = "",
    task_id: int = 0,
) -> dict[str, Any]:
    """Validate a shell command against AllHarness hard-redline command guardrails."""
    cmd = str(command or "").strip()
    if not cmd:
        return {"ok": True, "allowed": True, "command": "", "decision": "empty"}

    allow_no_verify = _env_truthy("ALLHARNESS_ALLOW_NO_VERIFY", False)
    from . import project_policy
    policy = project_policy.load_project_policy(getattr(board, "repo_root", None) if board is not None else None)
    prot_ports = sorted(p for p in (policy.get("protectedPorts") or ()) if p not in (3306, 5432, 6379, 27017, 9200))
    verify_ports = sorted(policy.get("verifyPorts") or ())
    verify_range = f"{verify_ports[0]}-{verify_ports[-1]}" if verify_ports else "isolated verification ports"
    dynamic_rules: list[tuple[str, re.Pattern[str], str, str]] = list(_COMMAND_RULES)
    if prot_ports:
        port_alt = "|".join(str(p) for p in prot_ports)
        dynamic_rules.append((
            "prod_port_kill",
            re.compile(rf"\b(?:taskkill|kill|pkill|stop-process)\b[^\n]*\b(?:{port_alt})\b|\b(?:{port_alt})\b[^\n]*\b(?:taskkill|kill|pkill|stop-process)\b", re.I),
            f"Blocked: directly killing protected service port ({port_alt}) is forbidden.",
            f"Use isolated verification ports ({verify_range}) or deploy via the managed deploy queue.",
        ))
    bypass_scripts = [re.escape(str(s)) for s in (policy.get("deployBypassScripts") or ()) if str(s).strip()]
    if bypass_scripts:
        script_alt = "|".join(bypass_scripts)
        dynamic_rules.append((
            "bypass_deploy_queue",
            re.compile(rf"(?:^|[;&|]\s*)(?:\.?[/\\])?(?:{script_alt})\s+(?:restart|stop)\b", re.I),
            "Blocked: calling host restart/stop scripts directly bypasses the AllHarness deploy queue & audit_gate.",
            "Use `python tools/deployq.py request` or MCP `deploy_request` instead.",
        ))
    for rule_id, pattern, message, suggested in dynamic_rules:
        if rule_id == "no_verify_commit" and allow_no_verify:
            continue
        if pattern.search(cmd):
            return {
                "ok": True,
                "allowed": False,
                "command": cmd,
                "decision": "forbidden_command",
                "ruleId": rule_id,
                "message": message,
                "suggestedCommand": suggested,
            }

    return {
        "ok": True,
        "allowed": True,
        "command": cmd,
        "decision": "allowed",
    }


def _staged_files(repo_root: Path) -> list[str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "diff", "--cached", "--name-only"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
            timeout=10,
        )
        if proc.returncode != 0:
            return []
        return [ln.strip().replace("\\", "/") for ln in proc.stdout.splitlines() if ln.strip()]
    except (OSError, subprocess.SubprocessError):
        return []


def check_pre_commit(
    board: Any,
    repo_root: str | Path,
    *,
    agent: str = "",
    project: str = "",
    task_id: int = 0,
    require_evidence: bool = False,
    require_claim: bool | None = None,
    worktree: str = "",
) -> dict[str, Any]:
    """Validate staged files against protected paths, active Board claims/locks, and optional verification evidence."""
    root = Path(repo_root).resolve()
    caller_wt = str(worktree or "").strip()
    if not caller_wt and board is not None and getattr(board, "repo_root", None):
        from . import worktree_policy
        iso_kind, iso_wt_root = worktree_policy.detect_self_isolated_worktree(Path(board.repo_root).resolve(), str(root))
        if iso_kind and iso_wt_root:
            caller_wt = iso_wt_root
    staged = _staged_files(root)
    blocked: list[dict[str, Any]] = []
    for rel in staged:
        res = check_edit(
            board,
            rel,
            agent=agent,
            project=project,
            task_id=task_id,
            require_claim=require_claim,
            worktree=caller_wt,
        )
        if not res.get("allowed"):
            blocked.append(res)

    evidence_ok = True
    evidence_detail: dict[str, Any] = {}
    if require_evidence and task_id > 0 and board is not None:
        from . import evidence_ledger
        chain = evidence_ledger.verify_chain(board.storage, task_id=task_id)
        verifs = evidence_ledger.list_verifications(board.storage, task_id=task_id)
        has_gateway_pass = any(v.get("provenance") == "gateway_verified" and v.get("passed") for v in verifs)
        evidence_ok = bool(chain.get("valid", True)) and has_gateway_pass
        evidence_detail = {
            "chainStatus": chain.get("status"),
            "hasGatewayVerifiedPass": has_gateway_pass,
        }

    allowed = (not blocked) and evidence_ok
    return {
        "ok": True,
        "allowed": allowed,
        "stagedFiles": staged,
        "blocked": blocked,
        "evidenceOk": evidence_ok,
        "evidence": evidence_detail,
        "canForkWorktree": any(b.get("canForkWorktree") for b in blocked),
    }


def _extract_input_dict(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    for nested_key in ("tool_input", "toolInput", "args", "input"):
        nested = data.get(nested_key)
        if isinstance(nested, dict):
            return {**data, **nested}
    return data


def extract_file_from_hook_stdin(raw_text: str) -> str:
    """Parse Claude Code / Gemini CLI / Cursor / OpenCode hook JSON from stdin for a file path."""
    tool_input = _extract_input_dict(raw_text)
    for key in ("file_path", "filePath", "path", "target_file", "targetFile", "filename"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def extract_command_from_hook_stdin(raw_text: str) -> str:
    """Parse Claude Code / Gemini CLI / Cursor / OpenCode hook JSON from stdin for a shell command."""
    tool_input = _extract_input_dict(raw_text)
    for key in ("command", "cmd", "commandLine", "CommandLine", "script"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def render_template(target: str, *, workspace: str = ".", gateway_url: str = "http://127.0.0.1:8790") -> dict[str, Any]:
    """Render ready-to-use hook configuration for Claude Code, Gemini CLI, Cursor, OpenCode, Codex, or Git."""
    kind = str(target or "").strip().lower()
    if kind == "claude":
        payload = {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Edit|Write|MultiEdit",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "allharness hook check-edit --stdin-json",
                            }
                        ],
                    },
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "allharness hook check-command --stdin-json",
                            }
                        ],
                    },
                ]
            }
        }
        return {
            "ok": True,
            "target": "claude",
            "relPath": ".claude/settings.local.json",
            "format": "json",
            "content": json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            "notes": "Blocks Edit/Write/MultiEdit conflicts/protected paths and forbidden Bash commands in Claude Code.",
        }
    if kind == "gemini":
        payload = {
            "hooks": {
                "BeforeTool": [
                    {
                        "matcher": "write_file|replace|edit_file",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "allharness hook check-edit --stdin-json",
                            }
                        ],
                    },
                    {
                        "matcher": "run_shell_command",
                        "hooks": [
                            {
                                "type": "command",
                                "command": "allharness hook check-command --stdin-json",
                            }
                        ],
                    },
                ]
            }
        }
        return {
            "ok": True,
            "target": "gemini",
            "relPath": ".gemini/settings.json",
            "format": "json",
            "content": json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            "notes": "Gemini CLI BeforeTool guardrails blocking conflicting/protected edits and dangerous shell commands.",
        }
    if kind == "cursor":
        payload = {
            "version": 1,
            "hooks": {
                "beforeShellExecution": [
                    {"command": "allharness hook check-command --stdin-json"}
                ],
                "preToolUse": [
                    {"command": "allharness hook check-edit --stdin-json"}
                ],
            },
        }
        return {
            "ok": True,
            "target": "cursor",
            "relPath": ".cursor/hooks.json",
            "format": "json",
            "content": json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            "notes": "Cursor Hooks v1 guardrails for shell commands and pre-edit scope/protected-path checks.",
        }
    if kind == "opencode":
        js = (
            "// AllHarness PreToolUse Guard Plugin for OpenCode\n"
            "import { execFileSync } from 'node:child_process';\n"
            "export const AllHarnessGuard = async () => ({\n"
            "  'tool.execute.before': async (input, output) => {\n"
            "    const tool = String(input?.tool || '').toLowerCase();\n"
            "    if (['edit', 'write', 'patch'].includes(tool)) {\n"
            "      const filePath = output?.args?.filePath || output?.args?.path || '';\n"
            "      if (!filePath) return;\n"
            "      execFileSync('allharness', ['hook', 'check-edit', '--file', String(filePath)], { stdio: 'inherit' });\n"
            "      return;\n"
            "    }\n"
            "    if (['bash', 'shell', 'exec'].includes(tool)) {\n"
            "      const cmd = output?.args?.command || output?.args?.cmd || '';\n"
            "      if (!cmd) return;\n"
            "      execFileSync('allharness', ['hook', 'check-command', '--command', String(cmd)], { stdio: 'inherit' });\n"
            "    }\n"
            "  },\n"
            "});\n"
        )
        return {
            "ok": True,
            "target": "opencode",
            "relPath": ".opencode/plugins/allharness-guard.js",
            "format": "javascript",
            "content": js,
            "notes": "OpenCode plugin validating AllHarness scope ownership, protected paths, and shell commands before execution.",
        }
    if kind == "codex":
        toml = (
            "# AllHarness MCP + Pre-Edit/Pre-Command Guardrail snippet for ~/.codex/config.toml\n"
            "[mcp_servers.allharness]\n"
            f'url = "{gateway_url.rstrip("/")}/_board/mcp"\n'
            'bearer_token_env_var = "ALLHARNESS_MCP_TOKEN"\n\n'
            "# Recommended AGENTS.md instructions:\n"
            "# - Before editing any file, run `allharness hook check-edit --file <path>` (or call `task_claim`).\n"
            "# - Before running risky shell commands, validate via `allharness hook check-command --command \"<cmd>\"`.\n"
        )
        return {
            "ok": True,
            "target": "codex",
            "relPath": ".codex/allharness-hook.toml",
            "format": "toml",
            "content": toml,
            "notes": "Codex MCP + pre-edit/pre-command guardrail configuration snippet.",
        }
    if kind == "git":
        script = (
            "#!/usr/bin/env sh\n"
            f"{_MANAGED_BEGIN}\n"
            'if command -v allharness >/dev/null 2>&1; then\n'
            '  allharness hook pre-commit || exit 2\n'
            "fi\n"
            f"{_MANAGED_END}\n"
        )
        return {
            "ok": True,
            "target": "git",
            "relPath": ".git/hooks/pre-commit",
            "format": "shell",
            "content": script,
            "notes": "Idempotent Git pre-commit guardrail checking staged files against AllHarness protected paths and claims/locks.",
        }
    raise ValueError(
        f"Unsupported hook target '{target}'. Expected one of: {', '.join(SUPPORTED_TARGETS)}."
    )


def _merge_hook_entries(existing_list: list[Any], desired_entries: list[dict[str, Any]], cmd_tokens: tuple[str, ...]) -> list[Any]:
    out = list(existing_list or [])
    for entry, token in zip(desired_entries, cmd_tokens):
        already = any(
            isinstance(item, dict)
            and any(token in str(h.get("command") or "") for h in (item.get("hooks") or []) if isinstance(h, dict))
            for item in out
        )
        if not already:
            out.append(entry)
    return out


def install_hook(
    target: str,
    workspace: str | Path,
    *,
    gateway_url: str = "http://127.0.0.1:8790",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Install or preview an AllHarness guardrail hook inside ``workspace``."""
    tpl = render_template(target, workspace=str(workspace), gateway_url=gateway_url)
    root = Path(workspace).resolve()
    dest = root / tpl["relPath"]
    if dry_run:
        return {**tpl, "dest": str(dest), "dryRun": True, "written": False}

    dest.parent.mkdir(parents=True, exist_ok=True)
    if tpl["target"] == "claude" and dest.exists():
        try:
            existing = json.loads(dest.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
        if not isinstance(existing, dict):
            existing = {}
        hooks_obj = existing.setdefault("hooks", {})
        desired = json.loads(tpl["content"])["hooks"]["PreToolUse"]
        hooks_obj["PreToolUse"] = _merge_hook_entries(
            hooks_obj.get("PreToolUse") or [],
            desired,
            ("allharness hook check-edit", "allharness hook check-command"),
        )
        dest.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    elif tpl["target"] == "gemini" and dest.exists():
        try:
            existing = json.loads(dest.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
        if not isinstance(existing, dict):
            existing = {}
        hooks_obj = existing.setdefault("hooks", {})
        desired = json.loads(tpl["content"])["hooks"]["BeforeTool"]
        hooks_obj["BeforeTool"] = _merge_hook_entries(
            hooks_obj.get("BeforeTool") or [],
            desired,
            ("allharness hook check-edit", "allharness hook check-command"),
        )
        dest.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    elif tpl["target"] == "cursor" and dest.exists():
        try:
            existing = json.loads(dest.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
        if not isinstance(existing, dict):
            existing = {}
        existing.setdefault("version", 1)
        hooks_obj = existing.setdefault("hooks", {})
        desired_hooks = json.loads(tpl["content"])["hooks"]
        for event_name, token in (
            ("beforeShellExecution", "allharness hook check-command"),
            ("preToolUse", "allharness hook check-edit"),
        ):
            cur = list(hooks_obj.get(event_name) or [])
            if not any(isinstance(h, dict) and token in str(h.get("command") or "") for h in cur):
                cur.extend(desired_hooks[event_name])
            hooks_obj[event_name] = cur
        dest.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    elif tpl["target"] == "git" and dest.exists():
        old = dest.read_text(encoding="utf-8", errors="replace")
        if _MANAGED_BEGIN not in old:
            block = "\n" + "\n".join(tpl["content"].splitlines()[1:]) + "\n"
            dest.write_text(old.rstrip() + block, encoding="utf-8")
    else:
        dest.write_text(tpl["content"], encoding="utf-8")

    if tpl["target"] == "git" and os.name != "nt":
        try:
            dest.chmod(dest.stat().st_mode | 0o111)
        except OSError:
            pass
    return {**tpl, "dest": str(dest), "dryRun": False, "written": True}


def hook_status(workspace: str | Path) -> dict[str, Any]:
    """Inspect which AllHarness guardrail hooks are installed in ``workspace``."""
    root = Path(workspace).resolve()
    items: dict[str, dict[str, Any]] = {}
    for target in SUPPORTED_TARGETS:
        tpl = render_template(target, workspace=str(root))
        dest = root / tpl["relPath"]
        exists = dest.is_file()
        text = ""
        if exists:
            try:
                text = dest.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
        has_edit = "allharness hook check-edit" in text or "check-edit" in text
        has_cmd = "allharness hook check-command" in text or "check-command" in text
        has_pre_commit = "allharness hook pre-commit" in text
        if target == "git":
            installed = exists and has_pre_commit
        elif target == "codex":
            installed = exists and "[mcp_servers.allharness]" in text
        else:
            installed = exists and (has_edit or has_cmd)
        items[target] = {
            "installed": installed,
            "fileExists": exists,
            "relPath": tpl["relPath"],
            "hasEditGuard": has_edit,
            "hasCommandGuard": has_cmd,
            "hasPreCommitGuard": has_pre_commit,
        }
    installed_count = sum(1 for v in items.values() if v["installed"])
    return {
        "ok": True,
        "workspace": str(root),
        "installedCount": installed_count,
        "totalTargets": len(SUPPORTED_TARGETS),
        "policy": {
            "requireClaim": _env_truthy("ALLHARNESS_HOOK_REQUIRE_CLAIM", False),
            "failClosed": _env_truthy("ALLHARNESS_HOOK_FAIL_CLOSED", False),
            "allowNoVerify": _env_truthy("ALLHARNESS_ALLOW_NO_VERIFY", False),
            "protectedExactNames": len(_PROTECTED_EXACT_NAMES),
            "protectedDirPrefixes": len(_PROTECTED_DIR_PREFIXES),
            "commandRulesCount": len(_COMMAND_RULES),
        },
        "targets": items,
    }


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    from .api import _json

    if route == "/_board/api/hooks/status" and method in ("GET", "HEAD"):
        return _json(200, hook_status(getattr(board, "repo_root", ".")))

    if route == "/_board/api/hooks/templates" and method in ("GET", "HEAD"):
        target = str(query.get("target", [""])[0] or "").strip().lower()
        gw = str(getattr(board, "gateway_url", "") or "http://127.0.0.1:8790")
        if target:
            try:
                return _json(200, render_template(target, workspace=str(board.repo_root), gateway_url=gw))
            except ValueError as exc:
                return _json(400, {"ok": False, "error": str(exc)})
        return _json(200, {
            "ok": True,
            "templates": {t: render_template(t, workspace=str(board.repo_root), gateway_url=gw) for t in SUPPORTED_TARGETS},
        })

    if route == "/_board/api/hooks/check" and method == "POST":
        if not is_local or auth.get("role") not in ("operator", "project"):
            return _json(403, {"ok": False, "error": "Hook check requires local operator or project token"})
        try:
            payload = json.loads(body or b"{}")
        except Exception:
            return _json(400, {"ok": False, "error": "Invalid JSON body"})
        mode = str(payload.get("mode") or "edit").strip().lower()
        proj = str(auth.get("project") or payload.get("project") or "")
        tid = int(payload.get("taskId") or 0) if str(payload.get("taskId") or "").isdigit() else 0
        agent = str(payload.get("agent") or "")
        req_claim = payload.get("requireClaim")
        req_claim_arg = None if req_claim is None else bool(req_claim)
        if mode == "command":
            res = check_command(
                board,
                str(payload.get("command") or payload.get("cmd") or ""),
                agent=agent,
                project=proj,
                task_id=tid,
            )
            return _json(200 if res.get("allowed") else 409, res)
        wt_arg = str(payload.get("worktree") or "")
        if mode == "pre-commit":
            res = check_pre_commit(
                board,
                wt_arg or board.repo_root,
                agent=agent,
                project=proj,
                task_id=tid,
                require_evidence=bool(payload.get("requireEvidence")),
                require_claim=req_claim_arg,
                worktree=wt_arg,
            )
            return _json(200 if res.get("allowed") else 409, res)
        res = check_edit(
            board,
            str(payload.get("file") or payload.get("path") or ""),
            agent=agent,
            project=proj,
            task_id=tid,
            require_claim=req_claim_arg,
            worktree=wt_arg,
        )
        return _json(200 if res.get("allowed") else 409, res)

    return _json(404, {"ok": False, "error": "Unknown hooks endpoint"})
