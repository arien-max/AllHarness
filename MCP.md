# AllHarness local MCP adapter

> Scope: local stdio tool calls and a documented subset of the Board HTTP API.
> Verification: synthetic protocol, `--workspace` pairing, and HTTP transport tests.

Run `allharness-mcp` (or `python -m agent_board.mcp_server`) with an importable `agent_board` package.
This stdio adapter connects to an **already running** AllHarness / Board instance; it does not start a server itself (HTTP MCP is served directly by the gateway at `/_board/mcp`).

Example launcher settings:

```json
{
  "command": "allharness-mcp",
  "args": ["--agent", "my-local-agent", "--workspace", "/path/to/repo"]
}
```

Credential modes (mutually exclusive, required):
- `--workspace <dir>`: Auto-pairs with a running standalone AllHarness instance (`runtime.json` + `admin-token`) or a `.allharness/gateway-token` file.
- `--state-dir <dir>`: Reads an existing `admin-token` in that private directory (defaults to `http://127.0.0.1:8790`).
- `--project-token-file <file>`: Project-scoped token JSON (`project`, `token`, `gateway`).

## Tools

| Tool | Arguments | Effect |
| --- | --- | --- |
| `allharness_list_tasks` | optional `status`, `page` | Read a Board task page (project-scoped in project mode). |
| `allharness_claim` | `title`, `scope`, optional `ttlMin` | Create an advisory scope claim. |
| `allharness_acquire` | `title`, `scope`, optional `ttlMin` | Request an exclusive lock or enter the ordered queue. |
| `allharness_release` | `id` | Mark the agent's task done and release its lock. |
| `allharness_join_project` | optional `harness` | Join project collaboration and read shared rules, skills, and MCP error notes. |
| `allharness_comment` | `id`, `text` | Post a collaboration comment on a task. |
| `allharness_handoff` | `id`, `to`, optional `note`, `stage`, `findings`, `executionId`, `idempotencyKey` | Hand off a task with git + verification evidence and optional workflow stage transition. |
| `allharness_verify` | `id`, `command`, `passed`, optional `summary`, `gitHead`, `executionId` | Record a `self_reported` verification note (MCP callers never execute host shell commands). |
| `allharness_evidence_verify` | optional `taskId` | Verify the tamper-evident evidence chain; project credentials must supply a task in their own project. |
| `allharness_workflow` | `id`, `stage`, optional `to`, `note`, `findings`, `allowSameReviewer` | Advance the 3-stage workflow (`implement` -> `independent_review` -> `rework` -> `accepted`). |
| `allharness_recovery` | none | Inspect `stillRunning`, `resumable`, and `needsRequeue` executions after restart. |
| `allharness_context_pack` | `q`, optional `budgetTokens`, `filesOnly` | Build a token-budgeted (`<=2k` tokens) repo context pack with code entrypoints, doc line ranges, and live Board scope conflict warnings. |

Protocol references: MCP `2025-11-25`, `2025-06-18`, `2024-11-05` over stdio (including `roots/list`, async `tasks/*`, `elicitation/create`, and W3C `_meta.traceparent` propagation).

Also exposes an A2A Agent Card at `GET /_board/api/a2a/agent-card` and JSON-RPC 2.0 endpoint at `POST /_board/api/a2a/rpc`.

## Gateway Streamable HTTP MCP

The AllHarness server (`allharness serve`, default `http://127.0.0.1:8790`) exposes the full-featured MCP server:

- **Streamable HTTP** (`2025-11-25` / `2025-06-18` / `2025-03-26`): `POST/GET/DELETE /_board/mcp`
- **Legacy HTTP+SSE** (`2024-11-05`): `GET /_board/mcp/sse` + `POST /_board/mcp/messages?sessionId=<id>`
- **Manifest**: `GET /_board/mcp/manifest`
- **Universal stdio proxy** (auto-discovers standalone port & token from `--workspace`): `allharness mcp-proxy --workspace .` (or `python -m agent_board.mcp_stdio_proxy --url http://127.0.0.1:8790/_board/mcp`)

### Authentication & Scoping

- **Bearer token** (`Authorization: Bearer <token>`) or `X-Maintenance-Key`: accepts the local `admin-token` or scoped `ahmcp_*` tokens generated in the cockpit **MCP Server** tab. Pre-release `sbmcp_*` tokens remain accepted only for migration.
- **Security boundary**: `operator` (read-write) tokens are strictly restricted to direct loopback connections. Remote connections must use `viewer` (read-only) tokens.
- **Project credentials**: `X-AllHarness-Project` + `X-AllHarness-Project-Token` restrict access to that project's Board operations.
- **Query presets**:
  - `?toolsets=lite` — enables only `core,board,workflow`
  - `?toolsets=core,board` — custom comma-separated toolsets (`core`, `board`, `workflow`, `runs`, `chat`, `context`, `worktrees`, `deploy`)
  - `?readonly=1` — exposes only `readOnlyHint` tools

### Client Examples

- **Claude Code**: `claude mcp add --transport http allharness "http://127.0.0.1:8790/_board/mcp" --header "Authorization: Bearer <TOKEN>"`
- **Codex (`~/.codex/config.toml`)**:
  ```toml
  [mcp_servers.allharness]
  url = "http://127.0.0.1:8790/_board/mcp"
  bearer_token_env_var = "ALLHARNESS_MCP_TOKEN"
  ```
- **Cursor / VS Code / Gemini CLI / Antigravity / OpenCode**: copy the generated JSON directly from the **MCP Server** tab in the AllHarness cockpit (`/_board`).
- **Orca / T3 Code**: see [INTEGRATIONS.md](INTEGRATIONS.md) or run `allharness integrate orca` / `allharness integrate t3code`.


## Evidence verification endpoint

Operators can validate the local hash chain with `GET /_board/api/v1/evidence/verify`; project tokens may validate one task in their own project. The chain is tamper-evident local evidence, not an audit-grade or non-repudiation boundary. See SECURITY.md.
