<div align="center">

<a href="https://github.com/arien-max/MeshBaton">
  <img src="brand/meshbaton-hero.svg" alt="MeshBaton — Zero-Dependency Multi-Agent Mesh &amp; Handoff Control Plane" width="100%" />
</a>

<br />

<p>
  <strong>The zero-dependency local control plane for Claude Code, Codex CLI, Gemini CLI, OpenCode, Devin &amp; Cursor.</strong><br />
  Prevent multi-agent file collisions with file-scope locks, pass evidence-backed handoffs across any AI coding harness, and run 3-stage reviews over MCP — 100% local-first.
</p>

<p>
  <a href="https://github.com/arien-max/MeshBaton/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/arien-max/MeshBaton/ci.yml?style=flat-square&label=CI&logo=github" alt="CI" /></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-38BDF8?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Dependencies-0%20Runtime-34D399?style=flat-square" alt="Zero Dependencies" />
  <img src="https://img.shields.io/badge/Protocol-MCP%20%2B%20HTTP%2FSSE-A855F7?style=flat-square" alt="MCP + HTTP/SSE" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-818CF8?style=flat-square" alt="MIT License" /></a>
</p>

<p>
  <a href="#-3-minute-quickstart">Quickstart</a> ·
  <a href="#-live-demo--cockpit">Live Demo &amp; Cockpit</a> ·
  <a href="#-why-meshbaton">Why MeshBaton</a> ·
  <a href="#-mcp-integration">MCP Setup</a> ·
  <a href="CAPABILITY-MATRIX.md">Harness Matrix</a> ·
  <a href="SECURITY.md">Security</a>
</p>

</div>

---

## 🔥 The Problem vs. MeshBaton

Running multiple AI coding agents in parallel (**vibe coding** with Claude Code, Codex, Gemini CLI, OpenCode, or Cursor) on the same repository usually breaks down fast:

| Without MeshBaton | With MeshBaton |
|---|---|
| Two agents edit `src/auth.py` at the same time and overwrite each other | 🔒 **File-Scope Claims & Exclusive Locks** block or queue collisions before a single byte is written |
| Switching from Claude Code to Codex means manually copy-pasting diffs & prompts | ↻ **Evidence-Backed Handoffs** pass `git diff`, test exit codes, and execution fencing in one command |
| Heavy orchestrators force you into Docker, Redis, or proprietary cloud wrappers | 🪶 **Zero-Dependency Local Daemon** built on Python 3.11+ stdlib (`sqlite3` WAL + `ThreadingHTTPServer`) |
| Agents silently lose track of verification or skip independent review | ✅ **3-Stage Review Pipeline** (`claim → verify → independent_review → done`) with gateway-verified receipts |

---

## 🎬 Live Demo & Cockpit

### Multi-Harness Relay in Action (Animated)

<div align="center">
  <img src="brand/meshbaton-demo.svg" alt="MeshBaton 3-Harness Collaboration Relay Demo" width="92%" />
</div>

### Real-Time Local Cockpit UI

<div align="center">
  <img src="brand/cockpit-preview.png" alt="MeshBaton Cockpit Control Plane" width="96%" />
</div>

---

## ✨ Core Features

- **🔒 File-Scope Locks & Conflict Queue** — Declare file or directory scopes (`meshbaton claim` / `meshbaton lock`). Overlapping writes are detected immediately and queued cleanly until the lock is released.
- **↻ Cross-Harness Baton Handoff** — Hand off active tasks between **Claude Code**, **Codex CLI**, **Gemini CLI**, **OpenCode**, **Devin**, **Aider**, and **Cursor** with full Git evidence and verification logs attached.
- **🔌 Native MCP + CLI + HTTP/SSE** — Connect any MCP-compatible client via `meshbaton-mcp` (stdio) or `/_board/mcp` (HTTP/SSE), or use the `meshbaton` CLI with automatic workspace pairing.
- **🧠 Shared Skills & MCP Error Knowledge** — Discover local skills across clients, inject unified collaboration rules (`AGENTS.md` / `CLAUDE.md` / `GEMINI.md`), and share reusable MCP troubleshooting fixes.
- **🛡️ Loopback-First Security & Secret Redaction** — Strict `127.0.0.1` authority boundary, PBKDF2-hashed console authentication, scoped `sbmcp_*` tokens, and automatic secret redaction on shared context.

---

## ⚡ 3-Minute Quickstart

Requires **Python 3.11+** (zero third-party runtime dependencies).

```sh
git clone https://github.com/arien-max/MeshBaton.git
cd MeshBaton
pip install -e .
```

1. **Start MeshBaton for your workspace** (defaults to `127.0.0.1:8790`, stores private state in `~/.scopebaton/state/<workspace-hash>`, never pollutes your git repo):
   ```sh
   meshbaton serve --workspace .
   ```
   - **Web Cockpit**: `http://127.0.0.1:8790/_board`
   - **Default Console Password**: `abc123` (change it anytime in **Settings → Security**, or override via `MESHBATON_CONSOLE_PASSWORD`)
   - **CLI / MCP Auto-Pairing**: Automatically uses `admin-token` via `runtime.json` — zero manual token copy-paste.

2. **Coordinate agents from any terminal inside the workspace**:
   ```sh
   meshbaton status
   meshbaton claim --title "Fix auth refresh" --scope src/auth.py
   meshbaton verify 1 --cmd "python -m pytest tests/test_auth.py"
   meshbaton handoff 1 --to codex-reviewer --stage independent_review --note "Ready for review"
   meshbaton done 1 --note "Accepted"
   ```

3. **Run the built-in 3-Harness Collaboration Relay Demo** (`claude-code → codex → opencode` with lock conflict, execution fencing, restart recovery, and SSE `Last-Event-ID` replay):
   ```sh
   meshbaton demo
   ```

---

## 🔌 MCP Integration

Expose MeshBaton's scope locks, handoffs, and verification ledger directly to your AI coding agents over **Model Context Protocol (MCP)**:

```sh
# Claude Code (stdio)
claude mcp add meshbaton -- meshbaton-mcp --workspace .
```

See [MCP.md](MCP.md) for HTTP/SSE endpoints, Codex/Gemini/Cursor snippets, and the full `scopebaton_*` / `agentmux_*` tool catalog.

---

## 📚 Documentation & Contracts

- [CAPABILITY-MATRIX.md](CAPABILITY-MATRIX.md) — Tier-1 `first-class` harness support (`claude-code`, `codex`, `opencode`) and full client matrix.
- [MCP.md](MCP.md) — Stdio & HTTP/SSE MCP server reference.
- [openapi.json](openapi.json) — Documented `/_board/api/v1` HTTP API schema.
- [SECURITY.md](SECURITY.md) — Loopback-only threat model and credential boundaries.
- [CONTRIBUTING.md](CONTRIBUTING.md) — How to contribute.
- [LICENSE](LICENSE) — MIT License.
