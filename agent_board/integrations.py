"""Complementary integration generators for Orca, T3 Code, Claude Code, Codex, and OpenCode.

AllHarness complements (rather than competes with) desktop ADEs like Orca and
cross-device control planes like T3 Code by providing the underlying:
- 2k-token repo context packer (`allharness_context_pack`)
- tamper-evident verification ledger (`gateway_verified` vs `self_reported`)
- independent cross-model review gate (`implement -> independent_review -> accepted`)
- scope claim & exclusive lock arbitration + cross-CLI session handoff.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def generate_integration(
    target: str,
    *,
    workspace: str = ".",
    gateway_url: str = "http://127.0.0.1:8790",
    transport: str = "http",
    toolsets: str = "lite",
) -> dict[str, Any]:
    kind = str(target or "").strip().lower()
    gw = str(gateway_url or "http://127.0.0.1:8790").rstrip("/")
    ws = str(Path(workspace).resolve()) if workspace and workspace != "." else "."
    mcp_url = f"{gw}/_board/mcp" + (f"?toolsets={toolsets}" if toolsets else "")

    if kind == "orca":
        orca_yaml_snippet = (
            "# Add to orca.yaml so every isolated worktree shares AllHarness MCP & coordination state\n"
            "env:\n"
            f'  ALLHARNESS_GATEWAY: "{gw}"\n'
            '  ALLHARNESS_TOOLSETS: "lite"\n'
        )
        mcp_json = {
            "mcpServers": {
                "allharness": {
                    "type": "http" if transport == "http" else "stdio",
                    "url": mcp_url,
                    "command": "allharness" if transport != "http" else None,
                    "args": ["mcp-proxy", "--workspace", ws] if transport != "http" else None,
                }
            }
        }
        if transport == "http":
            mcp_json["mcpServers"]["allharness"].pop("command", None)
            mcp_json["mcpServers"]["allharness"].pop("args", None)
        else:
            mcp_json["mcpServers"]["allharness"].pop("url", None)

        return {
            "ok": True,
            "target": "orca",
            "title": "Orca + AllHarness Complementary Stack",
            "positioning": "Orca handles parallel Git worktrees, Design Mode & fleet PTYs; AllHarness adds 2k context packing, gateway-verified test ledger, independent review gate, and evidence-backed PR reports.",
            "files": [
                {"relPath": ".allharness/orca-mcp.json", "content": json.dumps(mcp_json, indent=2, ensure_ascii=False) + "\n"},
                {"relPath": ".allharness/orca-env-snippet.yaml", "content": orca_yaml_snippet},
            ],
            "commands": [
                f"allharness serve --workspace {ws} --profile core",
                "claude mcp add --transport http allharness " + f'"{mcp_url}"',
                "allharness review <taskId> --to codex-reviewer --verify-cmd \"pytest -q\"",
            ],
        }

    if kind == "t3code":
        from . import hooks
        claude_hook = hooks.render_template("claude", workspace=ws, gateway_url=gw)
        codex_hook = hooks.render_template("codex", workspace=ws, gateway_url=gw)
        return {
            "ok": True,
            "target": "t3code",
            "title": "T3 Code + AllHarness Complementary Stack",
            "positioning": "T3 Code provides sleek desktop/web/mobile supervision; AllHarness supplies pre-edit scope locks, cross-CLI context handoff, and tamper-evident verification gates for underlying Claude/Codex/OpenCode CLIs.",
            "files": [
                {"relPath": claude_hook["relPath"], "content": claude_hook["content"]},
                {"relPath": codex_hook["relPath"], "content": codex_hook["content"]},
            ],
            "commands": [
                f"allharness serve --workspace {ws} --profile core",
                "allharness hook install claude",
                "allharness hook install git",
            ],
        }

    if kind in ("claude", "codex", "opencode"):
        from . import hooks
        tpl = hooks.render_template(kind, workspace=ws, gateway_url=gw)
        return {
            "ok": True,
            "target": kind,
            "title": f"{kind.title()} + AllHarness Integration",
            "positioning": "Direct MCP + pre-edit guardrail integration.",
            "files": [{"relPath": tpl["relPath"], "content": tpl["content"]}],
            "commands": [
                f"allharness serve --workspace {ws} --profile core",
                f"allharness hook install {kind}",
            ],
        }

    raise ValueError(f"Unsupported integration target '{target}'. Expected: orca, t3code, claude, codex, opencode.")


def apply_integration(
    target: str,
    workspace: str | Path,
    *,
    gateway_url: str = "http://127.0.0.1:8790",
    transport: str = "http",
    dry_run: bool = True,
) -> dict[str, Any]:
    plan = generate_integration(target, workspace=str(workspace), gateway_url=gateway_url, transport=transport)
    root = Path(workspace).resolve()
    written: list[str] = []
    if not dry_run:
        for f in plan["files"]:
            dest = root / f["relPath"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(f["content"], encoding="utf-8")
            written.append(str(dest))
    return {**plan, "dryRun": dry_run, "writtenFiles": written}


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    from .api import _json

    if route == "/_board/api/integrations/guides" and method in ("GET", "HEAD"):
        target = str(query.get("target", [""])[0] or "").strip().lower()
        gw = str(getattr(board, "gateway_url", "") or "http://127.0.0.1:8790")
        ws = str(getattr(board, "repo_root", "."))
        if target:
            try:
                return _json(200, generate_integration(target, workspace=ws, gateway_url=gw))
            except ValueError as exc:
                return _json(400, {"ok": False, "error": str(exc)})
        return _json(200, {
            "ok": True,
            "guides": {t: generate_integration(t, workspace=ws, gateway_url=gw) for t in ("orca", "t3code")},
        })
    return _json(404, {"ok": False, "error": "Unknown integrations endpoint"})
