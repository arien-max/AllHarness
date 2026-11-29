#!/usr/bin/env python3
"""Unified standalone CLI for ScopeBaton (`scopebaton` entry point)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

if __package__:
    from . import harness_matrix, pairing, server
else:
    TOOLS_DIR = Path(__file__).resolve().parents[1]
    if str(TOOLS_DIR) not in sys.path:
        sys.path.insert(0, str(TOOLS_DIR))
    from agent_board import harness_matrix, pairing, server  # noqa: E402


def _discover_client(args) -> tuple[str, dict[str, str], dict[str, Any]]:
    state_dir = getattr(args, "state_dir", "") or ""
    workspace = getattr(args, "workspace", "") or os.getcwd()
    runtime = pairing.discover_local_runtime(workspace, state_dir=state_dir)
    if not runtime:
        raise SystemExit(
            "[scopebaton] No running ScopeBaton instance or project token found. "
            "Start one with `scopebaton serve --workspace .` or pass `--state-dir`."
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
        raise SystemExit(f"[scopebaton] HTTP {exc.code}: {msg or raw}")
    except urllib.error.URLError as exc:
        raise SystemExit(f"[scopebaton] Gateway unreachable at {gateway}: {exc.reason}")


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
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(summary_line)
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

    rt = pairing.discover_local_runtime(workspace)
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
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"[all-harness doctor] {sys.platform} · Python {_platform.python_version()}")
        print(f"  workspace : {workspace}")
        print(f"  pairing   : mode={report['paired']['mode']} gateway={report['paired']['gateway'] or '-'}")
        print(f"  terminal  : {term} | clipboard: {clip} | proxy: {report['proxy']}")
        print(f"  ready CLIs: {len(ready_clis)} ({', '.join(ready_clis) if ready_clis else 'none'})")
        present_roots = [k for k, v in root_status.items() if v["exists"]]
        print(f"  sessions  : {len(present_roots)}/{len(root_status)} roots present ({', '.join(present_roots) if present_roots else 'none'})")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    # Default to `serve` if invoked with no subcommand or directly with server flags.
    if not raw_args or raw_args[0].startswith("-") and raw_args[0] not in ("-h", "--help"):
        return server.main(raw_args)
    if raw_args[0] == "serve":
        return server.main(raw_args[1:])

    prog_name = Path(sys.argv[0]).stem if sys.argv and sys.argv[0] else "all-harness"
    if prog_name in ("cli", "__main__"):
        prog_name = "all-harness"
    parser = argparse.ArgumentParser(prog=prog_name, description="AllHarness universal multi-agent collaboration CLI")
    sub = parser.add_subparsers(dest="cmd")

    def add_common(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument("--workspace", default="", help="Workspace path for auto-pairing")
        p.add_argument("--state-dir", default="", help="Explicit private state dir")
        p.add_argument("--url", default="", help="Override gateway URL")
        p.add_argument("--agent", default="", help="Agent identity name")
        p.add_argument("--json", action="store_true", help="Print raw JSON output")
        return p

    sub.add_parser("serve", help="Start standalone ScopeBaton HTTP/SSE server")

    p = add_common(sub.add_parser("status", help="Show paired gateway, summary, and recovery status"))
    p.set_defaults(handler="status")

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

    p = add_common(sub.add_parser("verify", help="Run gateway-verified check or record self-reported check"))
    p.add_argument("id", type=int)
    p.add_argument("--cmd", required=True, help="Command to verify")
    p.add_argument("--self-reported", action="store_true", help="Record as self_reported instead of running in gateway")
    p.add_argument("--passed", dest="passed", action="store_true", default=True)
    p.add_argument("--failed", dest="passed", action="store_false")
    p.add_argument("--summary", default="")
    p.set_defaults(handler="verify")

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

    p = sub.add_parser("harnesses", help="Print AllHarness Capability Matrix")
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

    if args.handler == "verify":
        mode = "self_reported" if args.self_reported else "gateway"
        res = _request_json(gw, hdrs, "POST", "/_board/api/v1/verify", {
            "id": args.id, "agent": agent, "mode": mode, "command": args.cmd,
            "passed": bool(args.passed), "summary": args.summary,
        })
        return _print_json_or_text(res, args.json)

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
