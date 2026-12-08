"""Local, stdlib-only MCP stdio bridge to the AllHarness Board API."""
from __future__ import annotations

import argparse
from http.client import HTTPException
from ipaddress import ip_address
import json
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


PROTOCOLS = ("2025-11-25", "2025-06-18", "2024-11-05")
DEFAULT_URL = "http://127.0.0.1:8790"
STDIO_INSTRUCTIONS = (
    "AllHarness Local Stdio MCP. Standard workflow: "
    "1) Call `allharness_join_project` to load shared rules, skills, and MCP error notes; "
    "2) Call `allharness_context_pack` before reading large files; "
    "3) Call `allharness_claim` (or `allharness_acquire` for exclusive lock) before editing; "
    "4) Record test results with `allharness_verify`, hand off via `allharness_handoff` / `allharness_workflow`, and finish with `allharness_release`."
)
HTTP_TIMEOUT = 5
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
MAX_CREDENTIAL_BYTES = 8192
API = "/_board/api"

_BASE_URL = re.compile(
    r"http://(localhost|[0-9.]+|\[[0-9a-f:]+\])(?::([0-9]{1,5}))?",
    re.IGNORECASE | re.ASCII,
)
_PROJECT_KEY = re.compile(r"[A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,46}[A-Za-z0-9_])?")
_HEADER_TOKEN = re.compile(r"[!-~]+")

_NONBLANK = {"type": "string", "minLength": 1, "pattern": r"\S"}
_POSITIVE_INT = {"type": "integer", "minimum": 1}
_CLAIM_FIELDS = {
    "title": {**_NONBLANK, "maxLength": 160},
    "scope": {
        "type": "array", "minItems": 1, "maxItems": 400,
        "items": {**_NONBLANK, "maxLength": 400},
    },
    "ttlMin": _POSITIVE_INT,
}


def _input_schema(properties: dict, *required: str) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


# Client input cannot select an HTTP destination, verb, or route.
_TOOLS = {
    "allharness_list_tasks": (
        "GET", "/tasks", "List Board tasks, optionally filtered by status and page.",
        _input_schema({"status": {**_NONBLANK, "maxLength": 128}, "page": _POSITIVE_INT}),
    ),
    "allharness_claim": (
        "POST", "/claim", "Claim a task's scope on the Board (advisory coordination).",
        _input_schema(_CLAIM_FIELDS, "title", "scope"),
    ),
    "allharness_acquire": (
        "POST", "/acquire", "Request an exclusive Board lock; the Board may queue it.",
        _input_schema(_CLAIM_FIELDS, "title", "scope"),
    ),
    "allharness_release": (
        "POST", "/release", "Close the fixed agent's task and release its Board lock.",
        _input_schema({"id": _POSITIVE_INT}, "id"),
    ),
    "allharness_join_project": (
        "GET", "/shared/context", "Join project collaboration and read shared rules, skills, and MCP error notes.",
        _input_schema({"harness": {**_NONBLANK, "maxLength": 64}}),
    ),
    "allharness_comment": (
        "POST", "/say", "Post a collaboration comment on a Board task.",
        _input_schema({"id": _POSITIVE_INT, "text": {**_NONBLANK, "maxLength": 2000}}, "id", "text"),
    ),
    "allharness_handoff": (
        "POST", "/tasks/handoff", "Hand off a task with git/verification evidence and optional workflow stage.",
        _input_schema({
            "id": _POSITIVE_INT,
            "to": {**_NONBLANK, "maxLength": 64},
            "note": {**_NONBLANK, "maxLength": 2000},
            "stage": {"type": "string", "enum": ["implement", "independent_review", "rework", "accepted"]},
            "findings": {"type": "array", "minItems": 0, "maxItems": 30, "items": {**_NONBLANK, "maxLength": 400}},
            "executionId": {**_NONBLANK, "maxLength": 64},
            "idempotencyKey": {**_NONBLANK, "maxLength": 120},
        }, "id", "to"),
    ),
    "allharness_verify": (
        "POST", "/tasks/verify", "Record a self-reported verification note for a task (never runs host shell).",
        _input_schema({
            "id": _POSITIVE_INT,
            "command": {**_NONBLANK, "maxLength": 500},
            "passed": {"type": "boolean"},
            "summary": {**_NONBLANK, "maxLength": 1000},
            "gitHead": {**_NONBLANK, "maxLength": 64},
            "executionId": {**_NONBLANK, "maxLength": 64},
        }, "id", "command", "passed"),
    ),
    "allharness_evidence_verify": (
        "GET", "/evidence/verify", "Verify the tamper-evident evidence ledger chain (optionally for one task).",
        _input_schema({"taskId": _POSITIVE_INT}),
    ),
    "allharness_workflow": (
        "POST", "/tasks/workflow", "Advance the 3-stage workflow (implement -> independent_review -> rework -> accepted).",
        _input_schema({
            "id": _POSITIVE_INT,
            "stage": {"type": "string", "enum": ["implement", "independent_review", "rework", "accepted"]},
            "to": {**_NONBLANK, "maxLength": 64},
            "note": {**_NONBLANK, "maxLength": 1000},
            "findings": {"type": "array", "minItems": 0, "maxItems": 30, "items": {**_NONBLANK, "maxLength": 400}},
            "allowSameReviewer": {"type": "boolean"},
        }, "id", "stage"),
    ),
    "allharness_recovery": (
        "GET", "/recovery", "Inspect active, resumable, and needs-requeue execution attempts after restart.",
        _input_schema({}),
    ),
    "allharness_context_pack": (
        "GET", "/context/pack", "Build a token-budgeted repository context pack with ranked code entrypoints, doc line ranges, and live Board scope conflict warnings.",
        _input_schema({
            "q": {**_NONBLANK, "maxLength": 200},
            "budgetTokens": {"type": "integer", "minimum": 300, "maximum": 8000},
            "filesOnly": {"type": "boolean"},
        }, "q"),
    ),
    "allharness_kb_brief": (
        "GET", "/kb/brief", "Fetch the ultra-compact L0 project knowledge brief (<=300 tokens: user habits, hotspots, backtest workflows).",
        _input_schema({"maxTokens": _POSITIVE_INT}),
    ),
    "allharness_kb_search": (
        "GET", "/kb/search", "Hybrid BM25+trigram search over project & global knowledge base (returns L1 summaries only).",
        _input_schema({
            "q": {**_NONBLANK, "maxLength": 200},
            "category": {"type": "string", "enum": ["user_habit", "hotspot", "backtest_workflow", "architecture_rule", "pitfall_fix", "episode"]},
            "includeGlobal": {"type": "boolean"},
            "limit": _POSITIVE_INT,
        }),
    ),
    "allharness_kb_health": (
        "GET", "/kb/health", "Knowledge base health score, inbox (stale/duplicate/candidate/gap) for agent self-maintenance.",
        _input_schema({}),
    ),
    "allharness_kb_autonomy": (
        "GET", "/kb/autonomy", "Inspect KB autonomy mode, reactive scheduler status, health score, and maintenance inbox.",
        _input_schema({}),
    ),
    "allharness_kb_govern": (
        "POST", "/kb/govern", "Execute policy-enforced autonomous KB governance (inbox/verify/promote/archive/merge/link/unlink/gap_draft/gap_resolve/lint/trim_episodes/distill_episodes/snapshots).",
        _input_schema({
            "action": {"type": "string", "enum": [
                "inbox", "verify", "promote", "archive", "merge", "link", "unlink",
                "gap_draft", "gap_resolve", "lint", "heal", "curate",
                "trim_episodes", "distill_episodes", "move_scope", "prune_ghost_projects",
                "snapshots", "rollback",
            ]},
            "id": {**_NONBLANK, "maxLength": 64},
            "intoId": {**_NONBLANK, "maxLength": 64},
            "targetProject": {**_NONBLANK, "maxLength": 80},
            "verdict": {"type": "string", "enum": ["fresh", "update", "deprecate"]},
            "rel": {"type": "string", "enum": ["related", "shares_file", "supersedes", "depends_on", "contradicts", "fixes", "derived_from"]},
            "query": {**_NONBLANK, "maxLength": 200},
            "resolveAction": {"type": "string", "enum": ["dismiss", "fill", "reopen"]},
            "entryId": {**_NONBLANK, "maxLength": 64},
            "summary": {**_NONBLANK, "maxLength": 240},
            "body": {**_NONBLANK, "maxLength": 2400},
            "reason": {**_NONBLANK, "maxLength": 200},
            "snapshotId": {**_NONBLANK, "maxLength": 64},
            "apply": {"type": "boolean"},
            "dryRun": {"type": "boolean"},
            "all": {"type": "boolean"},
        }, "action"),
    ),
    "allharness_kb_get": (
        "GET", "/kb/entry", "Fetch full L2 knowledge card bodies for specific entry IDs returned by kb_search.",
        _input_schema({
            "ids": {"type": "array", "minItems": 1, "maxItems": 10, "items": {**_NONBLANK, "maxLength": 64}},
        }, "ids"),
    ),
    "allharness_kb_contribute": (
        "POST", "/kb/propose", "Contribute a reusable user habit, hotspot, backtest workflow, architecture rule, or pitfall fix as a candidate.",
        _input_schema({
            "category": {"type": "string", "enum": ["user_habit", "hotspot", "backtest_workflow", "architecture_rule", "pitfall_fix"]},
            "title": {**_NONBLANK, "maxLength": 120},
            "summary": {**_NONBLANK, "maxLength": 240},
            "body": {**_NONBLANK, "maxLength": 1600},
            "tags": {"type": "array", "minItems": 0, "maxItems": 15, "items": {**_NONBLANK, "maxLength": 40}},
            "fileRefs": {"type": "array", "minItems": 0, "maxItems": 15, "items": {**_NONBLANK, "maxLength": 180}},
            "evidence": {"type": "array", "minItems": 0, "maxItems": 15, "items": {**_NONBLANK, "maxLength": 180}},
            "harness": {**_NONBLANK, "maxLength": 40},
        }, "category", "title", "summary"),
    ),
    "allharness_kb_feedback": (
        "POST", "/kb/feedback", "Vote useful or stale/contradicted on a knowledge entry to help self-curation.",
        _input_schema({
            "id": {**_NONBLANK, "maxLength": 64},
            "vote": {"type": "string", "enum": ["useful", "stale", "contradicted"]},
            "note": {**_NONBLANK, "maxLength": 180},
            "harness": {**_NONBLANK, "maxLength": 40},
        }, "id", "vote"),
    ),
    "allharness_notices": (
        "GET", "/notices", "Read active time-limited gateway broadcast notices.",
        _input_schema({}),
    ),
}


class ConfigError(Exception):
    """Safe CLI diagnostic."""


class BoardError(Exception):
    """Safe tool failure; never wraps the Board response body."""


def _json_text(value) -> str:
    # ASCII escapes still form UTF-8 JSON and keep strings on one physical line.
    return json.dumps(value, separators=(",", ":"), allow_nan=False)


def _invalid_constant(_value):
    raise ValueError("Non-JSON number")


def _load_json(raw: bytes):
    return json.loads(raw.decode("utf-8"), parse_constant=_invalid_constant)


def _loopback_url(value: str) -> str:
    match = _BASE_URL.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ConfigError("Board URL must be an HTTP loopback base URL without a path or credentials.")
    host, port_text = match.groups()
    port = int(port_text) if port_text else 80
    if not 1 <= port <= 65535:
        raise ConfigError("Board URL port is invalid.")
    # Do not resolve localhost through DNS/hosts; use an explicit IPv6 URL when needed.
    literal = "127.0.0.1" if host.lower() == "localhost" else host.strip("[]")
    try:
        ip = ip_address(literal)
    except ValueError:
        raise ConfigError("Board URL must use localhost or a loopback IP literal.") from None
    if not ip.is_loopback:
        raise ConfigError("Board URL must use localhost or a loopback IP literal.")
    authority = f"[{ip}]" if ip.version == 6 else str(ip)
    return f"http://{authority}" + (f":{port}" if port_text else "")


def _read_credential(path: Path) -> bytes:
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_CREDENTIAL_BYTES + 1)
    except (OSError, ValueError):
        raise ConfigError("Could not read the selected Board credential file.") from None
    if not raw or len(raw) > MAX_CREDENTIAL_BYTES:
        raise ConfigError("Board credential file is empty or too large.")
    return raw


def _header_token(value) -> str:
    if not isinstance(value, str) or not _HEADER_TOKEN.fullmatch(value):
        raise ConfigError("Board credential is not a valid header token.")
    return value


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Returning None lets urllib report the original 3xx without forwarding credentials.
        return None


class BoardClient:
    def __init__(self, url: str, agent: str, headers: dict[str, str], project: str = ""):
        self.url = _loopback_url(url)
        self.agent = agent
        self.headers = headers
        self.project = project
        self.opener = build_opener(ProxyHandler({}), _NoRedirect())

    @classmethod
    def from_args(cls, args):
        agent = args.agent.strip()
        # The Board truncates identities to 40 characters; do not silently alias two agents.
        if not 1 <= len(agent) <= 40 or not agent.isprintable():
            raise ConfigError("Agent name must be 1–40 printable characters.")
        # Reject a bad explicit URL before touching any credential file.
        url = _loopback_url(args.url) if args.url is not None else None
        if getattr(args, "workspace", None):
            from . import pairing
            runtime = pairing.discover_local_runtime(args.workspace)
            if not runtime:
                raise ConfigError("No running AllHarness instance or project token found for workspace.")
            if runtime.get("token"):
                return cls(url or runtime.get("gateway") or DEFAULT_URL, agent, {"X-Maintenance-Key": runtime["token"]})
            if runtime.get("project") and runtime.get("projectToken"):
                return cls(url or runtime.get("gateway") or DEFAULT_URL, agent, {
                    "X-AllHarness-Project": runtime["project"],
                    "X-AllHarness-Project-Token": runtime["projectToken"],
                }, runtime["project"])
            raise ConfigError("Workspace runtime descriptor lacks valid credentials.")
        if args.state_dir is not None:
            raw = _read_credential(Path(args.state_dir) / "admin-token")
            try:
                token = _header_token(raw.decode("utf-8").rstrip("\r\n"))
            except UnicodeError:
                raise ConfigError("Board credential is not UTF-8.") from None
            return cls(url or DEFAULT_URL, agent, {"X-Maintenance-Key": token})

        try:
            registry = _load_json(_read_credential(Path(args.project_token_file)))
        except (ValueError, RecursionError):
            raise ConfigError("Project credential file is not valid UTF-8 JSON.") from None
        if not isinstance(registry, dict):
            raise ConfigError("Project credential file must contain an object.")
        project, gateway = registry.get("project"), registry.get("gateway")
        if not isinstance(project, str) or not _PROJECT_KEY.fullmatch(project):
            raise ConfigError("Project credential has an invalid project key.")
        if not isinstance(gateway, str) or not gateway:
            raise ConfigError("Project credential has no gateway URL.")
        token = _header_token(registry.get("token"))
        return cls(url or gateway, agent, {
            "X-AllHarness-Project": project,
            "X-AllHarness-Project-Token": token,
        }, project)

    def call(self, name: str, arguments: dict, *, extra_headers: dict[str, str] | None = None) -> dict:
        method, route, _, _ = _TOOLS[name]
        url = self.url + API + route
        headers = {"Accept": "application/json", **self.headers, **(extra_headers or {})}
        body = None
        if method == "GET":
            raw_query = {**arguments, "project": self.project} if self.project else dict(arguments)
            query = {}
            for k, v in raw_query.items():
                if isinstance(v, list):
                    query[k] = ",".join(str(x) for x in v)
                elif isinstance(v, bool):
                    query[k] = "1" if v else "0"
                else:
                    query[k] = v
            if query:
                url += "?" + urlencode(query)
        else:
            payload = {**arguments, "agent": self.agent}
            if name == "allharness_verify":
                # MCP callers must never execute host shell commands; force self_reported provenance.
                payload["mode"] = "self_reported"
            if self.project and route != "/release":
                payload["project"] = self.project
            headers["Content-Type"] = "application/json"
            body = _json_text(payload).encode("utf-8")
        request = Request(url, data=body, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=HTTP_TIMEOUT) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            exc.close()
            raise BoardError(f"Board returned HTTP {exc.code}.") from None
        except (OSError, HTTPException, URLError, ValueError):
            raise BoardError("Could not complete the Board request.") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise BoardError("Board response exceeded the size limit.")
        try:
            result = _load_json(raw)
        except (ValueError, RecursionError):
            raise BoardError("Board returned invalid JSON.") from None
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise BoardError("Board did not report success for this operation.")
        if method == "GET" and self.project and route == "/tasks":
            rows = result.get("items")
            if not isinstance(rows, list) or not all(
                isinstance(row, dict) and row.get("project") == self.project for row in rows
            ):
                raise BoardError("Board returned an invalid project task list.")
            # Board's facets/counts are global even with a project filter; don't expose them.
            result = {field: result[field] for field in
                      ("ok", "total", "page", "pageSize", "pages", "items") if field in result}
        return result


def _valid(value, schema: dict) -> bool:
    """Validate the small set of schema keywords used by our advertised tool inputs."""
    kind = schema["type"]
    if kind == "object":
        properties = schema["properties"]
        return (isinstance(value, dict) and set(schema["required"]) <= value.keys()
                and value.keys() <= properties.keys()
                and all(_valid(v, properties[k]) for k, v in value.items()))
    if kind == "boolean":
        return type(value) is bool
    if kind == "integer":
        return type(value) is int and value >= schema["minimum"]
    if kind == "array":
        return (isinstance(value, list) and schema["minItems"] <= len(value) <= schema["maxItems"]
                and all(_valid(item, schema["items"]) for item in value))
    if "enum" in schema and value not in schema["enum"]:
        return False
    return (isinstance(value, str) and bool(value.strip())
            and len(value) <= schema.get("maxLength", MAX_LINE_BYTES)
            and not any(0xD800 <= ord(char) <= 0xDFFF for char in value))


def _error(request_id, code: int, message: str) -> dict:
    response = {"jsonrpc": "2.0", "error": {"code": code, "message": message}}
    # MCP allows the ID to be omitted when an invalid message has no readable ID.
    if request_id is not None:
        response["id"] = request_id
    return response


def _tool_result(text: str, *, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": error}


class Session:
    def __init__(self, board: BoardClient):
        self.board = board
        self.version = None
        self.ready = False

    def handle(self, raw: bytes) -> dict | None:
        try:
            request = _load_json(raw)
        except (ValueError, RecursionError):
            return _error(None, -32700, "Parse error")
        request_id = request.get("id") if isinstance(request, dict) else None
        valid_id = type(request_id) in (int, str)
        if (not isinstance(request, dict) or request.get("jsonrpc") != "2.0"
                or not isinstance(request.get("method"), str)):
            return _error(request_id if valid_id else None, -32600, "Invalid Request")
        method, params = request["method"], request.get("params", {})
        if "id" not in request:
            if (method == "notifications/initialized" and self.version is not None
                    and isinstance(params, dict)):
                self.ready = True
            return None  # Notifications cannot run Board operations and never get a reply.
        if not valid_id:
            return _error(None, -32600, "Invalid Request")
        if method not in ("initialize", "ping", "tools/list", "tools/call", "roots/list", "tasks/create", "tasks/get", "tasks/list", "tasks/cancel", "elicitation/create"):
            return _error(request_id, -32601, "Method not found")
        if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
            return _error(request_id, -32602, "Invalid params")
        meta = params.get("_meta") or {}
        traceparent = str(meta.get("traceparent") or "").strip()[:128]
        extra_hdrs = {"X-Traceparent": traceparent} if traceparent else None
        if method == "initialize":
            if self.version is not None:
                return _error(request_id, -32600, "Session already initialized")
            requested, client = params.get("protocolVersion"), params.get("clientInfo")
            if (not isinstance(requested, str) or not requested
                    or not isinstance(params.get("capabilities"), dict)
                    or not isinstance(client, dict)
                    or not all(isinstance(client.get(key), str) for key in ("name", "version"))):
                return _error(request_id, -32602, "Invalid initialize params")
            self.version = requested if requested in PROTOCOLS else PROTOCOLS[0]
            client_caps = params.get("capabilities") or {}
            srv_caps: dict = {"tools": {}}
            if any(k in client_caps for k in ("roots", "tasks", "elicitation", "experimental")):
                srv_caps["roots"] = {"listChanged": False}
                srv_caps["experimental"] = {"tasks": {}, "elicitation": {}}
            from . import env_compat
            result = {
                "protocolVersion": self.version,
                "capabilities": srv_caps,
                "serverInfo": {"name": "AllHarness", "version": env_compat.VERSION},
                "instructions": STDIO_INSTRUCTIONS,
            }
        elif method == "ping":
            if params.keys() - {"_meta"}:
                return _error(request_id, -32602, "Invalid ping params")
            result = {}
        elif not self.ready:
            return _error(request_id, -32002, "Server not initialized")
        elif method == "roots/list":
            from . import protocol_bridges
            ws = getattr(self.board, "workspace", None) or "."
            result = {"roots": protocol_bridges.list_mcp_roots(None, workspace_root=ws)}
        elif method == "tasks/list":
            from . import protocol_bridges
            result = {"tasks": protocol_bridges.mcp_task_list()}
        elif method == "tasks/get":
            from . import protocol_bridges
            rec = protocol_bridges.mcp_task_get(str(params.get("taskId") or ""))
            if not rec:
                return _error(request_id, -32602, "Unknown taskId")
            result = rec
        elif method == "tasks/cancel":
            from . import protocol_bridges
            rec = protocol_bridges.mcp_task_cancel(str(params.get("taskId") or ""))
            if not rec:
                return _error(request_id, -32602, "Unknown taskId")
            result = rec
        elif method == "tasks/create":
            from . import protocol_bridges
            tname = str(params.get("name") or "")
            targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if tname not in _TOOLS:
                return _error(request_id, -32602, "Unknown tool")
            result = protocol_bridges.mcp_task_create(
                tname, targs, executor_fn=lambda n, a: self.board.call(n, a, extra_headers=extra_hdrs)
            )
        elif method == "elicitation/create":
            from . import protocol_bridges
            try:
                result = protocol_bridges.create_elicitation(params, base_url=getattr(self.board, "url", "http://127.0.0.1:8790"))
            except ValueError as exc:
                return _error(request_id, -32602, str(exc))
        elif method == "tools/list":
            if params.keys() - {"_meta"}:
                return _error(request_id, -32602, "Tool list has no pagination cursor")
            result = {"tools": [
                {"name": name, "description": description, "inputSchema": schema}
                for name, (_, _, description, schema) in _TOOLS.items()
            ]}
        else:
            name, arguments = params.get("name"), params.get("arguments", {})
            if (params.keys() - {"name", "arguments", "_meta"} or not isinstance(name, str)
                    or not isinstance(arguments, dict)):
                return _error(request_id, -32602, "Invalid tool call params")
            if name not in _TOOLS:
                return _error(request_id, -32602, "Unknown tool")
            if not _valid(arguments, _TOOLS[name][3]):
                message = "Arguments do not match the tool input schema."
                if self.version != PROTOCOLS[0]:
                    return _error(request_id, -32602, message)
                # 2025-11-25 (SEP-1303) returns tool-specific validation as a tool result.
                result = _tool_result("Input validation error: " + message, error=True)
            else:
                try:
                    result = _tool_result(_json_text(self.board.call(name, arguments, extra_headers=extra_hdrs)))
                except BoardError as exc:
                    result = _tool_result(str(exc), error=True)
                except (ValueError, RecursionError):
                    result = _tool_result("Could not encode the Board exchange.", error=True)
        return {"jsonrpc": "2.0", "id": request_id, "result": result}


def serve(session: Session, stdin, stdout) -> None:
    while line := stdin.readline(MAX_LINE_BYTES + 1):
        if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
            while line and not line.endswith(b"\n"):
                line = stdin.readline(MAX_LINE_BYTES + 1)
            response = _error(None, -32700, "Invalid stdio message framing")
        else:
            response = session.handle(line)
        if response is not None:
            stdout.write((_json_text(response) + "\n").encode("utf-8"))
            stdout.flush()


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, _message):
        # argparse's default error can echo arbitrary command-line values.
        self.exit(2, "Invalid AllHarness MCP options. See --help.\n")


def main(argv: list[str] | None = None) -> int:
    parser = _ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--agent", required=True, help="Fixed Board agent name")
    parser.add_argument("--url", help=f"HTTP loopback base URL (default for state-dir: {DEFAULT_URL})")
    auth = parser.add_mutually_exclusive_group(required=True)
    auth.add_argument("--state-dir", help="Private directory with an existing admin-token file")
    auth.add_argument("--project-token-file", help="Explicit project gateway-token file")
    auth.add_argument("--workspace", help="Workspace directory to auto-pair with a running AllHarness instance")
    args = parser.parse_args(argv)
    try:
        board = BoardClient.from_args(args)
    except ConfigError as exc:
        parser.exit(2, f"AllHarness MCP: {exc}\n")
    try:
        serve(Session(board), sys.stdin.buffer, sys.stdout.buffer)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
