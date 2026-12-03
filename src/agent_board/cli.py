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
    from . import harness_matrix, pairing, repo_context, server
else:
    TOOLS_DIR = Path(__file__).resolve().parents[1]
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    from agent_board import harness_matrix, pairing, repo_context, server  # noqa: E402

ALLHARNESS_VERSION = "0.3.0"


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
    pyproject = Path(__file__).resolve().with_name("pyproject.toml")
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        version = str((data.get("project") or {}).get("version") or "").strip()
        return version or ALLHARNESS_VERSION
    except Exception:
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
        headers["X-FlowOps-Project"] = str(runtime["project"])
        headers["X-FlowOps-Project-Token"] = str(runtime["projectToken"])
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
    return (
        getattr(args, "agent", "")
        or os.environ.get("ALLHARNESS_AGENT")
        or os.environ.get("MESHBATON_AGENT")
        or os.environ.get("SCOPEBATON_AGENT")
        or os.environ.get("FLOWOPS_AGENT_NAME")
        or "cli-agent"
    ).strip()[:40]


def _print_json_or_text(data: Any, as_json: bool, summary_line: str = "") -> int:
    if as_json or not summary_line:
        _safe_print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        _safe_print(summary_line)
    if isinstance(data, dict) and data.get("ok") is False:
        return 1
    return 0


def _run_doctor(workspace: Path, as_json: bool) -> int:
    import platform as _platform
    import shutil as _shutil
    from urllib.parse import urlsplit, urlunsplit
    from . import cli_setup, harness, session_discovery

    # Detect terminal launcher
    if os.name == "nt":
        term = "wt" if _shutil.which("wt") else ("pwsh" if _shutil.which("pwsh") else ("powershell" if _shutil.which("powershell") else "missing"))
    elif sys.platform == "darwin":
        term = "iTerm2" if (os.environ.get("TERM_PROGRAM") == "iTerm.app" and Path("/Applications/iTerm.app").exists()) else ("Terminal.app" if Path("/Applications/Utilities/Terminal.app").exists() or Path("/System/Applications/Utilities/Terminal.app").exists() else "osascript")
    else:
        term = next((t for t in ("x-terminal-emulator", "gnome-terminal", "konsole", "kitty", "alacritty", "wezterm", "xfce4-terminal", "xterm") if _shutil.which(t)), "missing")

    # Detect clipboard backend
    if os.name == "nt":
        clip = "win32"
    else:
        clip = next((c for c in ("pbcopy", "wl-copy", "xclip", "xsel") if _shutil.which(c)), "missing")

    # Detect proxy (redact credentials if present)
    raw_proxy = cli_setup.detect_local_proxy()
    proxy_display = ""
    if raw_proxy:
        try:
            sp = urlsplit(raw_proxy)
            netloc = sp.hostname or ""
            if sp.port:
                netloc = f"{netloc}:{sp.port}"
            proxy_display = urlunsplit((sp.scheme, netloc, sp.path, "", ""))
        except Exception:
            proxy_display = "<configured>"

    # Probe ready CLIs
    ready_clis: list[str] = []
    for spec in harness.DEFAULT_HARNESSES:
        if spec.get("kind") == "cli":
            resolved = cli_setup.resolve_cli(spec.get("binary") or spec["id"], spec.get("winPaths") or ())
            if resolved:
                ready_clis.append(spec["id"])

    roots = session_discovery._default_roots()
    root_status = {k: {"path": str(v), "exists": v.exists()} for k, v in roots.items()}

    rt = pairing.discover_local_runtime(workspace) or {}
    report = {
        "ok": True,
        "platform": {"system": sys.platform, "release": _platform.release(), "python": _platform.python_version()},
        "workspace": str(workspace),
        "paired": {"mode": rt.get("mode"), "gateway": rt.get("gateway") or "", "stateDir": rt.get("stateDir") or ""},
        "terminal": term,
        "clipboard": clip,
        "proxy": proxy_display or "none",
        "readyClis": ready_clis,
        "readyCliCount": len(ready_clis),
        "sessionRoots": root_status,
    }
    if as_json:
        _safe_print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _safe_print(f"[allharness doctor] {sys.platform} · Python {_platform.python_version()}")
        _safe_print(f"  workspace : {workspace}")
        _safe_print(f"  pairing   : mode={report['paired']['mode']} gateway={report['paired']['gateway'] or '-'}")
        _safe_print(f"  terminal  : {term} | clipboard: {clip} | proxy: {report['proxy']}")
        _safe_print(f"  ready CLIs: {len(ready_clis)} ({', '.join(ready_clis) if ready_clis else 'none'})")
        present_roots = [k for k, v in root_status.items() if v["exists"]]
        _safe_print(f"  sessions  : {len(present_roots)}/{len(root_status)} roots present ({', '.join(present_roots) if present_roots else 'none'})")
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

    prog_name = Path(sys.argv[0]).stem if sys.argv and sys.argv[0] else "allharness"
    if prog_name in ("cli", "__main__"):
        prog_name = "allharness"
    parser = argparse.ArgumentParser(prog=prog_name, description="AllHarness lightweight multi-agent collaboration CLI")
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
    p.set_defaults(handler="claim")

    p = add_common(sub.add_parser("lock", help="Acquire exclusive lock on scope"))
    p.add_argument("--title", required=True)
    p.add_argument("--scope", nargs="+", required=True)
    p.add_argument("--ttl", type=int, default=15)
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

    p = sub.add_parser("doctor", help="Diagnose local CLIs, terminal, clipboard, proxy, and session roots")
    p.add_argument("--workspace", default="", help="Workspace path to inspect pairing")
    p.add_argument("--json", action="store_true", help="Print raw JSON output")
    p.set_defaults(handler="doctor")

    args = parser.parse_args(raw_args)
    if not getattr(args, "handler", None):
        parser.print_help()
        return 0

    if args.handler == "doctor":
        ws = Path(args.workspace).expanduser().resolve() if args.workspace else Path.cwd()
        return _run_doctor(ws, bool(args.json))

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
        from . import demo_relay
        res = demo_relay.run_demo()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.handler == "reset-password":
        return _cmd_reset_password(args)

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
        }, allow_error=True)
        return _print_json_or_text(res, args.json)

    if args.handler == "lock":
        res = _request_json(gw, hdrs, "POST", "/_board/api/v1/acquire", {
            "agent": agent, "title": args.title, "scope": args.scope, "ttlMin": args.ttl,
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

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
