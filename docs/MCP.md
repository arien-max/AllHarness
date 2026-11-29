# ScopeBaton local MCP adapter

> Scope: local stdio tool calls and a documented subset of the Board HTTP API.
> Verification: synthetic protocol, `--workspace` pairing, and HTTP transport tests.

Run `scopebaton-mcp` (or `python -m agent_board.mcp_server`) with an importable `agent_board` package.
This stdio adapter connects to an **already running** ScopeBaton / Board instance; it does not start a server itself (HTTP MCP is served directly by the gateway at `/_board/mcp`).

Example launcher settings:

```json
{
  "command": "scopebaton-mcp",
  "args": ["--agent", "my-local-agent", "--workspace", "/path/to/repo"]
}
```

Credential modes (mutually exclusive, required):
- `--workspace <dir>`: Auto-pairs with a running standalone ScopeBaton instance (`runtime.json` + `admin-token`) or a `.scopebaton/gateway-token` / `.flowops/gateway-token` file.
- `--state-dir <dir>`: Reads an existing `admin-token` in that private directory (defaults to `http://127.0.0.1:8790`).
- `--project-token-file <file>`: Project-scoped token JSON (`project`, `token`, `gateway`).

## Tools

| Tool | Arguments | Effect |
| --- | --- | --- |
| `agentmux_list_tasks` | optional `status`, `page` | Read a Board task page (project-scoped in project mode). |
| `agentmux_claim` | `title`, `scope`, optional `ttlMin` | Create an advisory scope claim. |
| `agentmux_acquire` | `title`, `scope`, optional `ttlMin` | Request an exclusive lock or enter the ordered queue. |
| `agentmux_release` | `id` | Mark the agent's task done and release its lock. |
| `scopebaton_join_project` | optional `harness` | Join project collaboration and read shared rules, skills, and MCP error notes. |
| `scopebaton_comment` | `id`, `text` | Post a collaboration comment on a task. |
| `scopebaton_handoff` | `id`, `to`, optional `note`, `stage`, `findings`, `executionId`, `idempotencyKey` | Hand off a task with git + verification evidence and optional workflow stage transition. |
| `scopebaton_verify` | `id`, `command`, `passed`, optional `summary`, `gitHead`, `executionId` | Record a `self_reported` verification note (MCP callers never execute host shell commands). |
| `scopebaton_workflow` | `id`, `stage`, optional `to`, `note`, `findings`, `allowSameReviewer` | Advance the 3-stage workflow (`implement` -> `independent_review` -> `rework` -> `accepted`). |
| `scopebaton_recovery` | none | Inspect `stillRunning`, `resumable`, and `needsRequeue` executions after restart. |

Protocol references: MCP `2025-11-25`, `2025-06-18`, `2024-11-05` over stdio.

## Gateway Streamable HTTP MCP

The ScopeBaton gateway (`maintenance-gateway.py`, default `http://127.0.0.1:8787`) exposes a full-featured MCP server:

- **Streamable HTTP** (`2025-11-25` / `2025-06-18` / `2025-03-26`): `POST/GET/DELETE /_board/mcp`
- **Legacy HTTP+SSE** (`2024-11-05`): `GET /_board/mcp/sse` + `POST /_board/mcp/messages?sessionId=<id>`
- **Manifest**: `GET /_board/mcp/manifest`
- **Universal stdio proxy** (for stdio-only clients): `python tools/agent_board/mcp_stdio_proxy.py --url http://127.0.0.1:8787/_board/mcp`

### Authentication & Scoping

- **Bearer token** (`Authorization: Bearer <token>`) or `X-Maintenance-Key`: accepts the local `admin-token` or scoped `sbmcp_*` tokens generated in the cockpit **MCP Server** tab.
- **Security boundary**: `operator` (read-write) tokens are strictly restricted to direct loopback connections. Remote connections must use `viewer` (read-only) tokens.
- **Project credentials**: `X-FlowOps-Project` + `X-FlowOps-Project-Token` restrict access to that project's Board operations.
- **Query presets**:
  - `?toolsets=lite` — enables only `core,board,workflow`
  - `?toolsets=core,board` — custom comma-separated toolsets (`core`, `board`, `workflow`, `runs`, `chat`, `context`, `worktrees`, `deploy`)
  - `?readonly=1` — exposes only `readOnlyHint` tools

### Client Examples

- **Claude Code**: `claude mcp add --transport http scopebaton "http://127.0.0.1:8787/_board/mcp" --header "Authorization: Bearer <TOKEN>"`
- **Codex (`~/.codex/config.toml`)**:
  ```toml
  [mcp_servers.scopebaton]
  url = "http://127.0.0.1:8787/_board/mcp"
  bearer_token_env_var = "SCOPEBATON_MCP_TOKEN"
  ```
- **Cursor / VS Code / Gemini CLI / Antigravity / OpenCode**: copy the generated JSON directly from the **MCP Server** tab in the ScopeBaton cockpit (`/_board`).

