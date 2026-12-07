#!/usr/bin/env python3
"""Unified standalone CLI for AllHarness (`allharness` entry point)."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

if __package__:
    from . import env_compat, harness_matrix, pairing, repo_context, server
else:
    TOOLS_DIR = Path(__file__).resolve().parents[1]
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    from agent_board import env_compat, harness_matrix, pairing, repo_context, server  # noqa: E402

ALLHARNESS_VERSION = env_compat.VERSION


def _configure_stdio_utf8() -> None:
    """Prevent Windows cp1252/GBK consoles from crashing with UnicodeEncodeError."""
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _safe_print(text: str, *, file=None) -> None:
    stream = sys.stdout if file is None else file
    try:
        print(text, file=stream)
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "utf-8"
        safe = str(text).encode(enc, errors="replace").decode(enc, errors="replace")
        print(safe, file=stream)


_configure_stdio_utf8()


def _load_version() -> str:
    here = Path(__file__).resolve()
    for candidate in (here.parents[1] / "pyproject.toml", here.with_name("pyproject.toml")):
        if not candidate.is_file():
            continue
        try:
            data = tomllib.loads(candidate.read_text(encoding="utf-8"))
            proj = data.get("project") or {}
            if str(proj.get("name") or "") in ("allharness", "allharness-core"):
                version = str(proj.get("version") or "").strip()
                if version:
                    return version
        except Exception:
            continue
    return ALLHARNESS_VERSION


def _runtime_mode() -> str:
    if (os.environ.get("ALLHARNESS_INSTALL_DIR") or "").strip():
        return "installed"
    if getattr(sys, "frozen", False):
        return "frozen"
    return "source"


def _version_payload() -> dict[str, Any]:
    install_dir = (os.environ.get("ALLHARNESS_INSTALL_DIR") or "").strip()
    mode = _runtime_mode()
    return {
        "name": "AllHarness",
        "version": _load_version(),
        "runtimeMode": mode,
        "runtime": mode,
        "mode": mode,
        "installDir": install_dir or None,
        "install_dir": install_dir or None,
    }


def _import_agent_board_module(leaf: str):
    package = (__package__ or "agent_board").strip(".")
    primary = f"{package}.{leaf}"
    candidates = [primary]
    legacy = f"agent_board.{leaf}"
    if legacy != primary:
        candidates.append(legacy)
    for module_name in candidates:
        if sys.modules.get(module_name, object()) is None:
            continue
        try:
            return importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name != module_name:
                raise
    return None


def _forward_module_main(leaf: str, args: list[str], label: str, *, optional: bool = False) -> int:
    try:
        module = _import_agent_board_module(leaf)
    except ModuleNotFoundError as exc:
        print(f"[allharness] {label} unavailable: missing dependency {exc.name}", file=sys.stderr)
        return 2
    if module is None:
        if optional:
            print(f"[allharness] {label} is not available in this installation (missing agent_board.{leaf})", file=sys.stderr)
        else:
            print(f"[allharness] {label} unavailable: missing agent_board.{leaf}", file=sys.stderr)
        return 2
    entry = getattr(module, "main", None)
    if not callable(entry):
        print(f"[allharness] {label} unavailable: agent_board.{leaf}.main is not callable", file=sys.stderr)
        return 2
    result = entry(args)
    return int(result or 0)


def _discover_client(args) -> tuple[str, dict[str, str], dict[str, Any]]:
    state_dir = getattr(args, "state_dir", "") or ""
    workspace = getattr(args, "workspace", "") or os.getcwd()
    runtime = pairing.discover_local_runtime(workspace, state_dir=state_dir)
    if not runtime:
        raise SystemExit(
            "[allharness] No running AllHarness instance or project token found. "
            "Start one with `allharness serve --workspace .` or pass `--state-dir`."
        )
    gateway = (getattr(args, "url", "") or runtime.get("gateway") or pairing.DEFAULT_STANDALONE_URL).rstrip("/")
    headers: dict[str, str] = {"Accept": "application/json"}
    if runtime.get("token"):
        headers["X-Maintenance-Key"] = str(runtime["token"])
    elif runtime.get("project") and runtime.get("projectToken"):
        headers[env_compat.PROJECT_HEADER] = str(runtime["project"])
        headers[env_compat.PROJECT_TOKEN_HEADER] = str(runtime["projectToken"])
    return gateway, headers, runtime


def _request_json(
    gateway: str,
    headers: dict[str, str],
    method: str,
    path: str,
    payload: dict | None = None,
    *,
    allow_error: bool = False,
) -> dict[str, Any]:
    url = gateway + path
    body = None
    hdrs = dict(headers)
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method.upper())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=20.0) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"ok": False, "error": raw}
        if allow_error and isinstance(parsed, dict):
            parsed["_http"] = exc.code
            return parsed
        msg = parsed.get("error") if isinstance(parsed, dict) else raw
        raise SystemExit(f"[allharness] HTTP {exc.code}: {msg or raw}")
    except urllib.error.URLError as exc:
        raise SystemExit(f"[allharness] Gateway unreachable at {gateway}: {exc.reason}")


def _agent_name(args) -> str:
    return (getattr(args, "agent", "") or os.environ.get("ALLHARNESS_AGENT") or os.environ.get("SCOPEBATON_AGENT") or os.environ.get("FLOWOPS_AGENT_NAME") or "cli-agent").strip()[:40]


def _print_json_or_text(data: Any, as_json: bool, summary_line: str = "") -> int:
    if as_json or not summary_line:
        _safe_print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        _safe_print(summary_line)
    return 0


def _cmd_reset_password(args) -> int:
    """Reset the local web access password using the machine maintenance key.

    The reset endpoint accepts only direct-local calls carrying the raw admin
    token, so possessing the private state dir (or the env key) is the root of
    trust — exactly the same trust as reading the token file itself.
    """
    import getpass

    password = str(getattr(args, "password", "") or "")
    if not password:
        first = getpass.getpass("New access password / 新访问密码: ")
        second = getpass.getpass("Confirm password / 确认密码: ")
        if first != second:
            print("[allharness] passwords do not match / 两次输入不一致", file=sys.stderr)
            return 2
        password = first
    if len(password) < 6:
        print("[allharness] password must be at least 6 characters / 密码至少 6 位", file=sys.stderr)
        return 2

    if getattr(args, "offline", False):
        state_dir = str(getattr(args, "state_dir", "") or "").strip()
        if not state_dir:
            print("[allharness] --offline requires --state-dir pointing at the board state dir (containing board.db)", file=sys.stderr)
            return 2
        try:
            from . import security as _sec
            from .store import Board as _Board
        except ImportError:
            from agent_board import security as _sec  # type: ignore
            from agent_board.store import Board as _Board  # type: ignore
        server.prepare_private_state_dir(Path(state_dir))
        board = _Board(Path(state_dir))
        try:
            rec = board.storage.get_auth_record() or {"version": 1}
            import time as _t
            rec = dict(rec)
            rec.update({
                "version": 1,
                "operatorHash": _sec.hash_access_password(password),
                "viewerHash": str(rec.get("viewerHash") or ""),
                "createdAt": str(rec.get("createdAt") or _t.strftime("%Y-%m-%dT%H:%M:%S")),
                "updatedAt": _t.strftime("%Y-%m-%dT%H:%M:%S"),
                "source": "maintenance-reset",
            })
            board.storage.save_auth_record(rec)
        finally:
            board.close_db()
        print("[allharness] offline reset OK / 离线重置完成（立即生效；建议重启网关使旧会话全部失效）")
        return 0

    try:
        gateway, hdrs, _runtime = _discover_client(args)
    except SystemExit:
        # Fallback: explicit --state-dir + --url with a readable admin-token file.
        state_dir = getattr(args, "state_dir", "") or ""
        token_path = Path(state_dir) / "admin-token" if state_dir else None
        if not token_path or not token_path.exists():
            raise
        gateway = (getattr(args, "url", "") or pairing.DEFAULT_STANDALONE_URL).rstrip("/")
        hdrs = {"Accept": "application/json", "X-Maintenance-Key": token_path.read_text(encoding="ascii").strip()}
    res = _request_json(gateway, hdrs, "POST", "/_board/api/auth/reset-password", {"newPassword": password})
    if res.get("ok"):
        print("[allharness] access password reset OK / 访问密码已重置（全部浏览器会话已失效，需重新登录）")
        return 0
    print(json.dumps(res, ensure_ascii=False))
    return 1


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    raw_args = list(sys.argv[1:] if argv is None else argv)
    # Default to `serve` if invoked with no subcommand or directly with server flags.
    if not raw_args or raw_args[0].startswith("-") and raw_args[0] not in ("-h", "--help"):
        return server.main(raw_args)
    if raw_args[0] == "serve":
        return server.main(raw_args[1:])
    if raw_args[0] == "mcp":
        return _forward_module_main("mcp_server", raw_args[1:], "MCP stdio server")
    if raw_args[0] == "mcp-proxy":
        return _forward_module_main("mcp_stdio_proxy", raw_args[1:], "MCP stdio proxy")
    if raw_args[0] == "tray":
        return _forward_module_main("win_tray", raw_args[1:], "system tray", optional=True)

    parser = argparse.ArgumentParser(prog="allharness", description="AllHarness lightweight multi-agent collaboration CLI")
    sub = parser.add_subparsers(dest="cmd")

    def add_common(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument("--workspace", default="", help="Workspace path for auto-pairing")
        p.add_argument("--state-dir", default="", help="Explicit private state dir")
        p.add_argument("--url", default="", help="Override gateway URL")
        p.add_argument("--agent", default="", help="Agent identity name")
        p.add_argument("--json", action="store_true", help="Print raw JSON output")
        return p

    sub.add_parser("serve", help="Start standalone AllHarness HTTP/SSE server")

    p = sub.add_parser("version", help="Show AllHarness version and runtime mode")
    p.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    p.set_defaults(handler="version")

    sub.add_parser("mcp", help="Run the local MCP stdio server (arguments are forwarded)")
    sub.add_parser("mcp-proxy", help="Run the stdio-to-HTTP MCP proxy (arguments are forwarded)")
    sub.add_parser("tray", help="Run the optional Windows system tray controller")

    dp = sub.add_parser("daemon", help="Cross-platform background daemon & OS service manager (Linux/macOS/Windows)")
    dp.add_argument("action", choices=["start", "stop", "restart", "status", "install-service", "uninstall-service"])
    dp.add_argument("--host", default="127.0.0.1")
    dp.add_argument("--port", type=int, default=8790)
    dp.add_argument("--workspace", default=".")
    dp.add_argument("--state-dir", default="")
    dp.add_argument("--json", action="store_true")
    dp.set_defaults(handler="daemon")

    p = add_common(sub.add_parser("status", help="Show paired gateway, summary, and recovery status"))
    p.set_defaults(handler="status")

    p = add_common(sub.add_parser("reset-password", help="Reset the local web access password via the machine maintenance key"))
    p.add_argument("--password", default="", help="New password (omit to be prompted securely)")
    p.add_argument("--offline", action="store_true", help="Write the hash directly into board.db (works even when the server key is unknown; restart advised)")
    p.set_defaults(handler="reset-password")

    p = add_common(sub.add_parser("join", help="Join project and inspect shared rules/context"))
    p.add_argument("--harness", default="", help="Target harness ID")
    p.set_defaults(handler="join")

    p = add_common(sub.add_parser("list", help="List tasks on the Board"))
    p.add_argument("--status", default="", help="Filter by status")
    p.add_argument("--page", type=int, default=1)
    p.set_defaults(handler="list")

    p = add_common(sub.add_parser("claim", help="Claim file scope (advisory)"))
    p.add_argument("--title", required=True)
    p.add_argument("--scope", nargs="+", required=True)
    p.add_argument("--ttl", type=int, default=60)
    p.add_argument("--fork-worktree", action="store_true", help="Auto-fork into an isolated Git worktree if scope conflicts")
    p.set_defaults(handler="claim")

    p = add_common(sub.add_parser("lock", help="Acquire exclusive lock on scope"))
    p.add_argument("--title", required=True)
    p.add_argument("--scope", nargs="+", required=True)
    p.add_argument("--ttl", type=int, default=15)
    p.add_argument("--fork-worktree", action="store_true", help="Auto-fork into an isolated Git worktree if locked")
    p.set_defaults(handler="lock")

    p = add_common(sub.add_parser("comment", help="Post a collaboration comment on a task"))
    p.add_argument("id", type=int)
    p.add_argument("text")
    p.set_defaults(handler="comment")

    p = add_common(sub.add_parser("handoff", help="Hand off task with git + verification evidence"))
    p.add_argument("id", type=int)
    p.add_argument("--to", required=True, help="Target reviewer/assignee agent")
    p.add_argument("--stage", default="", choices=("", "implement", "independent_review", "rework", "accepted"))
    p.add_argument("--note", default="")
    p.add_argument("--finding", action="append", default=[])
    p.set_defaults(handler="handoff")

    p = add_common(sub.add_parser("review", help="Default evidence-backed independent review handoff (verify -> handoff -> evidence check)"))
    p.add_argument("id", type=int)
    p.add_argument("--to", default="", help="Target independent reviewer agent (required unless --accept)")
    p.add_argument("--verify-cmd", default="", help="Optional gateway-verified command to run before handoff")
    p.add_argument("--note", default="", help="Review handoff or acceptance note")
    p.add_argument("--finding", action="append", default=[], help="Structured review finding (repeatable)")
    p.add_argument("--accept", action="store_true", help="Accept task after verifying evidence chain")
    p.add_argument("--allow-same-reviewer", action="store_true", help="Allow same agent to accept (testing only)")
    p.set_defaults(handler="review")

    p = add_common(sub.add_parser("context", help="Build a token-budgeted (<=2k tokens) repo context pack with live Board conflict overlay"))
    p.add_argument("query", nargs="+", help="Natural-language query, symbol, or route (e.g. 'auth refresh')")
    p.add_argument("--budget", type=int, default=1800, help="Max token budget (300..8000, default 1800)")
    p.add_argument("--files-only", action="store_true", help="Return file paths only without symbol/section details")
    p.add_argument("--project", default="", help="Optional registered project key")
    p.set_defaults(handler="context")

    p = add_common(sub.add_parser("verify", help="Run gateway-verified check or record self-reported check"))
    p.add_argument("id", type=int)
    p.add_argument("--cmd", required=True, help="Command to verify")
    p.add_argument("--self-reported", action="store_true", help="Record as self_reported instead of running in gateway")
    p.add_argument("--passed", dest="passed", action="store_true", default=True)
    p.add_argument("--failed", dest="passed", action="store_false")
    p.add_argument("--summary", default="")
    p.set_defaults(handler="verify")

    p = add_common(sub.add_parser("evidence-verify", help="Verify hash-chained evidence ledger integrity"))
    p.add_argument("id", type=int, nargs="?", default=None, help="Optional task id for a partial chain check")
    p.set_defaults(handler="evidence_verify")

    p = add_common(sub.add_parser("workflow", help="Inspect or advance 3-stage workflow"))
    p.add_argument("id", type=int)
    p.add_argument("--stage", default="", choices=("", "implement", "independent_review", "rework", "accepted"))
    p.add_argument("--to", default="")
    p.add_argument("--note", default="")
    p.add_argument("--finding", action="append", default=[])
    p.add_argument("--allow-same-reviewer", action="store_true")
    p.set_defaults(handler="workflow")

    p = add_common(sub.add_parser("done", help="Mark task done and release scope/locks"))
    p.add_argument("id", type=int)
    p.add_argument("--note", default="completed")
    p.set_defaults(handler="done")

    p = add_common(sub.add_parser("recovery", help="Inspect active/resumable/needs-requeue runs after restart"))
    p.set_defaults(handler="recovery")

    p = sub.add_parser("harnesses", help="Print AllHarness Harness Capability Matrix")
    p.add_argument("--markdown", action="store_true")
    p.set_defaults(handler="harnesses")

    p = sub.add_parser("demo", help="Run self-contained 3-harness collaboration relay demo")
    p.set_defaults(handler="demo")

    mp = add_common(sub.add_parser("mesh", help="Lightweight heterogeneous Agent Mesh (dispatch/send/reply/wait/status)"))
    mp.add_argument("action", choices=["dispatch", "send", "reply", "wait", "status"])
    mp.add_argument("--harness", default="codex")
    mp.add_argument("--spec", default="")
    mp.add_argument("--model", default="")
    mp.add_argument("--isolation", default="shared", choices=["shared", "worktree"])
    mp.add_argument("--quant", action="store_true", help="Attach deterministic quant contract")
    mp.add_argument("--op-id", default="", help="Idempotent operationId")
    mp.add_argument("--to", default="")
    mp.add_argument("--from-addr", default="")
    mp.add_argument("--type", default="status")
    mp.add_argument("--subject", default="")
    mp.add_argument("--body", default="")
    mp.add_argument("--id", default="", help="messageId for reply, or comma-separated dispatchIds for wait")
    mp.add_argument("--timeout", type=int, default=25)
    mp.set_defaults(handler="mesh")

    p = add_common(sub.add_parser("extensions", help="Show active profile (core/full) and optional extensions"))
    p.set_defaults(handler="extensions")

    hp = add_common(sub.add_parser("hook", help="Pre-edit / pre-command / pre-commit guardrails and CLI hook templates"))
    hp.add_argument("action", choices=["check-edit", "check-command", "pre-commit", "templates", "install", "status"])
    hp.add_argument("target", nargs="?", default="", help="claude|gemini|cursor|opencode|codex|git|all (for templates/install)")
    hp.add_argument("--file", default="", help="Target file path for check-edit")
    hp.add_argument("--command", default="", help="Shell command string for check-command")
    hp.add_argument("--stdin-json", action="store_true", help="Read Claude/Gemini/Cursor/OpenCode tool JSON payload from stdin")
    hp.add_argument("--task-id", type=int, default=0)
    hp.add_argument("--require-evidence", action="store_true")
    hp.add_argument("--require-claim", action="store_true", help="Strict mode: block edits/commits on unclaimed files")
    hp.add_argument("--fail-closed", action="store_true", help="Block (exit 2) if gateway is unreachable during hook check")
    hp.add_argument("--dry-run", action="store_true")
    hp.set_defaults(handler="hook")

    sp = add_common(sub.add_parser("snapshot", help="Capture, list, diff, or revert turn snapshots"))
    sp.add_argument("action", choices=["capture", "list", "diff", "revert"])
    sp.add_argument("id", type=int, nargs="?", default=0, help="Task id (for capture/list) or snapshot id (for diff/revert)")
    sp.add_argument("--label", default="")
    sp.set_defaults(handler="snapshot")

    pp = add_common(sub.add_parser("pr", help="Preview or create an evidence-backed PR report (gh/glab)"))
    pp.add_argument("id", type=int)
    pp.add_argument("--title", default="")
    pp.add_argument("--base", default="")
    pp.add_argument("--draft", action="store_true")
    pp.add_argument("--push", action="store_true")
    pp.add_argument("--create", action="store_true", help="Actually execute gh/glab create (default is preview/dry-run)")
    pp.set_defaults(handler="pr")

    ip = add_common(sub.add_parser("integrate", help="Generate complementary Orca / T3 Code / CLI integration configs"))
    ip.add_argument("target", choices=["orca", "t3code", "claude", "codex", "opencode"])
    ip.add_argument("--transport", default="http", choices=["http", "stdio"])
    ip.add_argument("--apply", action="store_true", help="Write generated files into workspace (default is dry-run preview)")
    ip.set_defaults(handler="integrate")

    doc_p = add_common(sub.add_parser("doctor", help="Check Python, Git, FTS5, CLIs, and sandbox backends"))
    doc_p.set_defaults(handler="doctor")

    qs_p = add_common(sub.add_parser("quickstart", help="Run 60-second zero-config onboarding walkthrough"))
    qs_p.set_defaults(handler="quickstart")

    prov_p = add_common(sub.add_parser("provenance", help="Anchor or verify Git-native provenance notes (refs/notes/allharness)"))
    prov_p.add_argument("action", choices=["anchor", "verify"])
    prov_p.add_argument("id", type=int, nargs="?", default=0)
    prov_p.add_argument("--commit", default="HEAD")
    prov_p.add_argument("--range", dest="commit_range", default="HEAD")
    prov_p.add_argument("--ssh-key", default="")
    prov_p.add_argument("--allowed-signers", default="")
    prov_p.set_defaults(handler="provenance")

    vpr_p = add_common(sub.add_parser("verify-pr", help="Offline CI gate verifying Git-anchored AllHarness provenance"))
    vpr_p.add_argument("--range", dest="commit_range", default="HEAD")
    vpr_p.add_argument("--allowed-signers", default="")
    vpr_p.set_defaults(handler="verify-pr")

    acp_p = add_common(sub.add_parser("acp-serve", help="Run AllHarness as a native ACP v1 stdio server (Zed/JetBrains/Neovim)"))
    acp_p.set_defaults(handler="acp-serve")

    fw_p = add_common(sub.add_parser("mcp-firewall", help="Scan MCP tools, inspect schema pins, or issue virtual tokens"))
    fw_p.add_argument("action", choices=["scan", "pins", "issue-vtoken"])
    fw_p.add_argument("--server", default="")
    fw_p.add_argument("--file", default="")
    fw_p.add_argument("--provider", default="default")
    fw_p.set_defaults(handler="mcp-firewall")

    bm_p = add_common(sub.add_parser("benchmark", help="Run reproducible Multi-Agent Repo Benchmark (MARB v1)"))
    bm_p.add_argument("--seed", type=int, default=42)
    bm_p.add_argument("--markdown", action="store_true")
    bm_p.set_defaults(handler="benchmark")

    ex_p = add_common(sub.add_parser("export-oss", help="Cleanroom export standalone AllHarness open-source package"))
    ex_p.add_argument("--profile", default="full", choices=["core", "full"])
    ex_p.add_argument("--out-dir", "--out", dest="out_dir", default="")
    ex_p.add_argument("--apply", action="store_true")
    ex_p.add_argument("--strict", action=argparse.BooleanOptionalAction, default=True)
    ex_p.add_argument("--workflows", action=argparse.BooleanOptionalAction, default=True, help="Export .github/workflows/ CI & PyPI pipelines (default: true)")
    ex_p.set_defaults(handler="export-oss")

    rt_p = add_common(sub.add_parser("route-recommend", help="Recommend cross-family implementer & reviewer harnesses"))
    rt_p.add_argument("--task-kind", default="implement", choices=["explore", "implement", "refactor", "independent_review", "quant_audit"])
    rt_p.set_defaults(handler="route-recommend")

    args = parser.parse_args(raw_args)
    if not getattr(args, "handler", None):
        parser.print_help()
        return 0

    if args.handler == "version":
        payload = _version_payload()
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"AllHarness {payload['version']}")
            print(f"runtime: {payload['runtimeMode']}")
            if payload.get("installDir"):
                print(f"install-dir: {payload['installDir']}")
        return 0

    if args.handler == "harnesses":
        matrix = harness_matrix.build_capability_matrix()
        if args.markdown:
            print(harness_matrix.render_capability_matrix_md(matrix))
        else:
            print(json.dumps(matrix, ensure_ascii=False, indent=2))
        return 0

    if args.handler == "demo":
        demo_relay = importlib.import_module(".demo_relay", __package__) if __package__ else importlib.import_module("agent_board.demo_relay")
        res = demo_relay.run_demo()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.handler == "reset-password":
        return _cmd_reset_password(args)

    if args.handler == "extensions":
        from . import extensions
        info = extensions.describe()
        _print_json_or_text(info, getattr(args, "json", False), f"profile={info['profile']} enabled={','.join(info['enabled']) or 'none'}")
        return 0

    if args.handler == "integrate":
        from . import integrations
        ws = str(getattr(args, "workspace", "") or ".")
        res = integrations.apply_integration(args.target, ws, transport=args.transport, dry_run=not args.apply)
        _print_json_or_text(res, getattr(args, "json", False), f"{res['title']} ({'applied' if args.apply else 'preview'})")
        return 0

    if args.handler == "doctor":
        from . import quickstart
        ws = str(getattr(args, "workspace", "") or ".")
        res = quickstart.run_doctor(ws)
        _print_json_or_text(res, getattr(args, "json", False), f"doctor ok={res.get('ok')} python={res['python']['version']} clis={','.join(res.get('detectedClis') or [])}")
        return 0 if res.get("ok") else 1

    if args.handler == "quickstart":
        from . import quickstart
        ws = str(getattr(args, "workspace", "") or ".")
        res = quickstart.run_quickstart(ws)
        _print_json_or_text(res, getattr(args, "json", False), quickstart.render_quickstart_markdown(res))
        return 0 if res.get("ok") else 1

    if args.handler == "acp-serve":
        from . import acp_server
        ws = str(getattr(args, "workspace", "") or ".")
        return acp_server.serve_stdio(ws)

    if args.handler == "verify-pr":
        from . import git_provenance
        ws = str(getattr(args, "workspace", "") or ".")
        res = git_provenance.verify_git_provenance(
            ws,
            commit_range=str(getattr(args, "commit_range", "HEAD") or "HEAD"),
            allowed_signers_file=str(getattr(args, "allowed_signers", "") or ""),
        )
        _print_json_or_text(res, getattr(args, "json", False), f"verify-pr valid={res.get('valid')} checked={res.get('checkedCommits', 0)}")
        return 0 if res.get("valid") else 1

    if args.handler == "benchmark":
        from . import marb_benchmark
        res = marb_benchmark.run_marb_benchmark(seed=int(getattr(args, "seed", 42) or 42))
        if getattr(args, "markdown", False) and not getattr(args, "json", False):
            _safe_print(marb_benchmark.render_marb_markdown(res))
        else:
            _print_json_or_text(res, getattr(args, "json", False), marb_benchmark.render_marb_markdown(res))
        return 0 if res.get("overallPass") else 1

    if args.handler == "export-oss":
        cleanroom_export = importlib.import_module(".cleanroom_export", __package__) if __package__ else importlib.import_module("agent_board.cleanroom_export")
        res = cleanroom_export.export_cleanroom_bundle(
            Path(__file__).resolve().parent,
            out_dir=(getattr(args, "out_dir", "") or None),
            profile=str(getattr(args, "profile", "full") or "full"),
            dry_run=not bool(getattr(args, "apply", False)),
            strict_cleanroom=bool(getattr(args, "strict", True)),
            include_workflows=bool(getattr(args, "workflows", True)),
        )
        _print_json_or_text(res, getattr(args, "json", False), f"export-oss ok={res.get('ok')} copied={res.get('copied', 0)} violations={res.get('hostCoupling', {}).get('violationCount', 0)}")
        return 0 if res.get("ok") else 1

    if args.handler == "route-recommend":
        from . import otel_genai
        res = otel_genai.recommend_model_routing(str(getattr(args, "task_kind", "implement") or "implement"))
        _print_json_or_text(res, getattr(args, "json", False), res.get("rationale", ""))
        return 0 if res.get("ok") else 1

    if args.handler == "mcp-firewall":
        from . import mcp_security
        sdir = Path(getattr(args, "state_dir", "") or (Path.cwd() / "var" / "board")).resolve()
        if args.action == "pins":
            pins = mcp_security.list_pins(sdir, server_name=str(getattr(args, "server", "") or ""))
            _print_json_or_text({"ok": True, "pins": pins}, getattr(args, "json", False), f"pins={len(pins)}")
            return 0
        if args.action == "issue-vtoken":
            res = mcp_security.CredentialBroker.issue_virtual_token(sdir, provider_id=str(getattr(args, "provider", "default") or "default"), agent=agent)
            _print_json_or_text(res, getattr(args, "json", False), res.get("token", ""))
            return 0
        tools_list = []
        if getattr(args, "file", ""):
            raw_data = json.loads(Path(args.file).read_text(encoding="utf-8"))
            tools_list = raw_data if isinstance(raw_data, list) else (raw_data.get("tools") or [])
        res = mcp_security.scan_mcp_tools(tools_list)
        _print_json_or_text(res, getattr(args, "json", False), f"risk={res.get('riskLevel')} findings={res.get('findingCount', 0)}")
        return 0 if res.get("ok") else 2

    if args.handler == "provenance":
        if args.action == "verify":
            from . import git_provenance
            ws = str(getattr(args, "workspace", "") or ".")
            res = git_provenance.verify_git_provenance(
                ws,
                commit_range=str(getattr(args, "commit_range", "HEAD") or "HEAD"),
                allowed_signers_file=str(getattr(args, "allowed_signers", "") or ""),
            )
            _print_json_or_text(res, getattr(args, "json", False), f"provenance valid={res.get('valid')}")
            return 0 if res.get("valid") else 1

    if args.handler == "hook" and args.action in ("templates", "install", "status", "check-command"):
        from . import hooks
        ws = str(getattr(args, "workspace", "") or ".")
        if args.action == "check-command":
            cmd_arg = getattr(args, "command", "") or ""
            if args.stdin_json and not cmd_arg:
                cmd_arg = hooks.extract_command_from_hook_stdin(sys.stdin.read())
            res = hooks.check_command(None, cmd_arg, agent=getattr(args, "agent", "") or "", task_id=args.task_id)
            _print_json_or_text(res, getattr(args, "json", False), res.get("message") or ("allowed" if res.get("allowed") else "blocked"))
            return 0 if res.get("allowed", True) else 2
        if args.action == "status":
            res = hooks.hook_status(ws)
            summary = f"hooks installed: {res['installedCount']}/{res['totalTargets']} ({ws})"
            _print_json_or_text(res, getattr(args, "json", False), summary)
            return 0
        if args.action == "templates":
            res = hooks.render_template(args.target or "claude", workspace=ws)
            _print_json_or_text(res, getattr(args, "json", False), res.get("content", ""))
            return 0
        if not args.target:
            _safe_print("[allharness] hook install requires target: claude|gemini|cursor|opencode|codex|git|all", file=sys.stderr)
            return 2
        if str(args.target).strip().lower() == "all":
            results = [hooks.install_hook(t, ws, dry_run=bool(args.dry_run)) for t in ("claude", "gemini", "cursor", "opencode", "git")]
            payload = {"ok": True, "installed": results, "dryRun": bool(args.dry_run)}
            _print_json_or_text(payload, getattr(args, "json", False), "\n".join(f"hook {r['target']} -> {r['dest']}" for r in results))
            return 0
        res = hooks.install_hook(args.target, ws, dry_run=bool(args.dry_run))
        _print_json_or_text(res, getattr(args, "json", False), f"hook {args.target} -> {res['dest']}")
        return 0

    if args.handler == "daemon":
        try:
            from . import platform_compat
        except ImportError:
            from agent_board import platform_compat  # type: ignore
        res = platform_compat.manage_daemon(
            args.action,
            host=args.host,
            port=args.port,
            workspace=args.workspace,
            state_dir=args.state_dir,
        )
        return _print_json_or_text(res, args.json) if res.get("ok") else (print(json.dumps(res, ensure_ascii=False)) or 1)

    if args.handler == "context":
        q_text = " ".join(args.query).strip()
        res: dict[str, Any] | None = None
        fallback_reason = ""
        try:
            gw, hdrs, _rt = _discover_client(args)
            qs = urllib.parse.urlencode({
                k: v for k, v in (
                    ("q", q_text),
                    ("budgetTokens", str(args.budget)),
                    ("filesOnly", "1" if args.files_only else ""),
                    ("project", args.project),
                ) if v
            })
            res = _request_json(gw, hdrs, "GET", f"/_board/api/v1/context/pack?{qs}", allow_error=True)
            if not res.get("ok"):
                fallback_reason = str(res.get("error") or f"HTTP {res.get('_http', 'error')}")
                res = None
        except SystemExit as exc:
            fallback_reason = str(exc) or "no running gateway"
            res = None
        if res is None:
            _safe_print(
                f"[allharness] warning: gateway context API unavailable ({fallback_reason}); "
                "falling back to offline local scan (no live Board conflict overlay)",
                file=sys.stderr,
            )
            ws = Path(args.workspace or os.getcwd()).resolve()
            res = repo_context.build_context_pack(
                ws, q_text, budget_tokens=args.budget, files_only=bool(args.files_only), project=args.project,
            )
            if isinstance(res, dict):
                res["offlineFallback"] = True
                res["fallbackReason"] = fallback_reason
        if not res.get("ok"):
            _safe_print(f"[allharness] context error: {res.get('error', 'unknown')}", file=sys.stderr)
            return 1
        if args.json:
            return _print_json_or_text(res, True)
        _safe_print(str(res.get("markdown") or ""))
        return 0

    gw, hdrs, runtime = _discover_client(args)
    agent = _agent_name(args)

    if args.handler == "status":
        summary = _request_json(gw, hdrs, "GET", "/_board/api/summary")
        rec = _request_json(gw, hdrs, "GET", "/_board/api/recovery")
        out = {"ok": True, "gateway": gw, "mode": runtime.get("mode"), "summary": summary, "recovery": rec.get("counts")}
        return _print_json_or_text(out, args.json)

    if args.handler == "join":
        qs = urllib.parse.urlencode({k: v for k, v in (("harness", args.harness),) if v})
        path = "/_board/api/v1/projects/join" + (f"?{qs}" if qs else "")
        res = _request_json(gw, hdrs, "GET", path)
        return _print_json_or_text(res, args.json)

    if args.handler == "list":
        qs = urllib.parse.urlencode({k: v for k, v in (("status", args.status), ("page", args.page)) if v})
        res = _request_json(gw, hdrs, "GET", "/_board/api/v1/tasks" + (f"?{qs}" if qs else ""))
        return _print_json_or_text(res, args.json)

    if args.handler == "claim":
        res = _request_json(gw, hdrs, "POST", "/_board/api/v1/claim", {
            "agent": agent, "title": args.title, "scope": args.scope, "ttlMin": args.ttl,
            "forkWorktree": bool(getattr(args, "fork_worktree", False)),
        }, allow_error=True)
        return _print_json_or_text(res, args.json)

    if args.handler == "lock":
        res = _request_json(gw, hdrs, "POST", "/_board/api/v1/acquire", {
            "agent": agent, "title": args.title, "scope": args.scope, "ttlMin": args.ttl,
            "forkWorktree": bool(getattr(args, "fork_worktree", False)),
        }, allow_error=True)
        return _print_json_or_text(res, args.json)

    if args.handler == "comment":
        res = _request_json(gw, hdrs, "POST", "/_board/api/v1/comment", {
            "id": args.id, "agent": agent, "text": args.text,
        })
        return _print_json_or_text(res, args.json)

    if args.handler == "handoff":
        res = _request_json(gw, hdrs, "POST", "/_board/api/v1/handoff", {
            "id": args.id, "agent": agent, "to": args.to, "stage": args.stage,
            "note": args.note, "findings": args.finding,
        })
        return _print_json_or_text(res, args.json)

    if args.handler == "review":
        verify_res = None
        if args.verify_cmd:
            verify_res = _request_json(gw, hdrs, "POST", "/_board/api/v1/verify", {
                "id": args.id, "agent": agent, "mode": "gateway",
                "command": args.verify_cmd, "summary": args.note or "pre-review gateway check",
            }, allow_error=True)
            ver = verify_res.get("verification") if isinstance(verify_res, dict) else None
            passed = bool(verify_res.get("ok") and (ver.get("passed") if isinstance(ver, dict) else True))
            if not passed:
                _print_json_or_text({"ok": False, "step": "verify", "verify": verify_res}, args.json)
                return 1
        if args.accept:
            wf_res = _request_json(gw, hdrs, "POST", "/_board/api/v1/workflow", {
                "id": args.id, "agent": agent, "stage": "accepted",
                "note": args.note or "accepted via review", "findings": args.finding,
                "allowSameReviewer": bool(args.allow_same_reviewer),
            })
            ev_res = _request_json(gw, hdrs, "GET", f"/_board/api/v1/evidence/verify?taskId={args.id}")
            chain = ev_res.get("chain") or {}
            chain_ok = bool(chain.get("valid"))
            out = {"ok": bool(wf_res.get("ok")) and chain_ok, "action": "accept", "verify": verify_res, "workflow": wf_res, "evidence": chain}
            line = f"[allharness] task #{args.id} ACCEPTED | evidence={'VALID' if chain_ok else 'INVALID'} ({chain.get('checked', 0)} entries)"
            _print_json_or_text(out, args.json, line)
            return 0 if out["ok"] else 1
        if not args.to:
            _safe_print("[allharness] review requires --to <reviewer> (or --accept)", file=sys.stderr)
            return 2
        ho_res = _request_json(gw, hdrs, "POST", "/_board/api/v1/handoff", {
            "id": args.id, "agent": agent, "to": args.to, "stage": "independent_review",
            "note": args.note or "ready for independent review", "findings": args.finding,
        })
        ev_res = _request_json(gw, hdrs, "GET", f"/_board/api/v1/evidence/verify?taskId={args.id}")
        chain = ev_res.get("chain") or {}
        chain_ok = bool(chain.get("valid"))
        out = {"ok": bool(ho_res.get("ok")) and chain_ok, "action": "independent_review", "verify": verify_res, "handoff": ho_res, "evidence": chain}
        line = (
            f"[allharness] task #{args.id} -> independent_review (to={args.to}) | "
            f"evidence={'VALID' if chain_ok else 'INVALID'} ({chain.get('checked', 0)} entries)"
        )
        _print_json_or_text(out, args.json, line)
        return 0 if out["ok"] else 1

    if args.handler == "verify":
        mode = "self_reported" if args.self_reported else "gateway"
        res = _request_json(gw, hdrs, "POST", "/_board/api/v1/verify", {
            "id": args.id, "agent": agent, "mode": mode, "command": args.cmd,
            "passed": bool(args.passed), "summary": args.summary,
        })
        return _print_json_or_text(res, args.json)

    if args.handler == "evidence_verify":
        qs = f"?taskId={args.id}" if args.id else ""
        res = _request_json(gw, hdrs, "GET", "/_board/api/v1/evidence/verify" + qs)
        chain = res.get("chain") or {}
        chain_ok = bool(chain.get("valid"))
        line = f"evidence chain: {'VALID' if chain_ok else 'INVALID'} ({chain.get('checked', 0)} entries)"
        _print_json_or_text(res, args.json, line)
        return 0 if chain_ok else 1

    if args.handler == "workflow":
        if not args.stage:
            res = _request_json(gw, hdrs, "GET", f"/_board/api/v1/workflow?taskId={args.id}")
        else:
            res = _request_json(gw, hdrs, "POST", "/_board/api/v1/workflow", {
                "id": args.id, "agent": agent, "stage": args.stage, "to": args.to,
                "note": args.note, "findings": args.finding, "allowSameReviewer": bool(args.allow_same_reviewer),
            })
        return _print_json_or_text(res, args.json)

    if args.handler == "done":
        res = _request_json(gw, hdrs, "POST", "/_board/api/v1/release", {
            "id": args.id, "agent": agent, "note": args.note,
        })
        return _print_json_or_text(res, args.json)

    if args.handler == "recovery":
        res = _request_json(gw, hdrs, "GET", "/_board/api/v1/recovery")
        return _print_json_or_text(res, args.json)

    if args.handler == "mesh":
        act = args.action
        if act == "status":
            res = _request_json(gw, hdrs, "GET", "/_board/api/mesh/status")
        elif act == "dispatch":
            res = _request_json(gw, hdrs, "POST", "/_board/api/mesh/dispatch", {
                "harness": args.harness, "spec": args.spec, "model": args.model,
                "isolation": args.isolation, "quantContract": bool(args.quant),
                "operationId": args.op_id, "actor": agent,
            })
        elif act == "send":
            res = _request_json(gw, hdrs, "POST", "/_board/api/mesh/send", {
                "to": args.to, "from": args.from_addr or agent, "type": args.type,
                "subject": args.subject, "body": args.body, "actor": agent,
            })
        elif act == "reply":
            res = _request_json(gw, hdrs, "POST", "/_board/api/mesh/reply", {
                "messageId": args.id, "body": args.body, "actor": agent,
            })
        else:
            ids = [x.strip() for x in str(args.id or "").split(",") if x.strip()]
            res = _request_json(gw, hdrs, "POST", "/_board/api/mesh/wait", {
                "dispatchIds": ids, "forAddr": args.to, "timeoutSec": args.timeout,
            })
        return _print_json_or_text(res, args.json)

    if args.handler == "hook":
        from . import hooks
        file_arg = args.file
        if args.stdin_json and not file_arg:
            file_arg = hooks.extract_file_from_hook_stdin(sys.stdin.read())
        if args.action == "check-edit" and file_arg:
            prot = hooks.check_protected_path(file_arg)
            if prot is not None:
                _print_json_or_text(prot, args.json, prot.get("message") or "blocked")
                return 2
        payload = {
            "mode": "pre-commit" if args.action == "pre-commit" else "edit",
            "file": file_arg,
            "agent": agent,
            "taskId": args.task_id,
            "requireEvidence": bool(args.require_evidence),
        }
        if getattr(args, "require_claim", False):
            payload["requireClaim"] = True
        try:
            res = _request_json(gw, hdrs, "POST", "/_board/api/hooks/check", payload, allow_error=True)
        except Exception as exc:
            fail_closed = bool(getattr(args, "fail_closed", False)) or hooks._env_truthy("ALLHARNESS_HOOK_FAIL_CLOSED", False)
            msg = f"[allharness] hook gateway unreachable ({exc}); {'blocking (fail-closed)' if fail_closed else 'allowing (fail-open)'}"
            _safe_print(msg, file=sys.stderr)
            return 2 if fail_closed else 0
        _print_json_or_text(res, args.json, res.get("message") or ("allowed" if res.get("allowed") else "blocked"))
        return 0 if res.get("allowed", True) else 2

    if args.handler == "snapshot":
        if args.action == "list":
            res = _request_json(gw, hdrs, "GET", f"/_board/api/snapshots?taskId={args.id}")
        elif args.action == "diff":
            res = _request_json(gw, hdrs, "GET", f"/_board/api/snapshots/diff?id={args.id}")
        elif args.action == "capture":
            res = _request_json(gw, hdrs, "POST", "/_board/api/snapshots/capture", {"taskId": args.id, "label": args.label, "actor": agent})
        else:
            res = _request_json(gw, hdrs, "POST", "/_board/api/snapshots/revert", {"id": args.id, "actor": agent})
        return _print_json_or_text(res, args.json)

    if args.handler == "provenance":
        res = _request_json(gw, hdrs, "POST", "/_board/api/v5/provenance/anchor", {
            "taskId": args.id,
            "commit": getattr(args, "commit", "HEAD"),
            "sshSigningKey": getattr(args, "ssh_key", ""),
        })
        return _print_json_or_text(res, args.json, res.get("canonicalSha256", ""))

    if args.handler == "pr":
        if not args.create:
            qs = urllib.parse.urlencode({k: v for k, v in (("taskId", args.id), ("title", args.title)) if v})
            res = _request_json(gw, hdrs, "GET", f"/_board/api/pr/preview?{qs}")
        else:
            res = _request_json(gw, hdrs, "POST", "/_board/api/pr/create", {
                "taskId": args.id, "title": args.title, "base": args.base,
                "draft": bool(args.draft), "push": bool(args.push), "dryRun": False, "actor": agent,
            })
        return _print_json_or_text(res, args.json, res.get("prUrl") or res.get("body") or "")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
