<div align="center">

<a href="https://github.com/your-org/MeshBaton">
  <img src="brand/meshbaton-hero.svg" alt="MeshBaton — Zero-Dependency Multi-Agent Mesh &amp; Handoff Control Plane" width="100%" />
</a>

<br />

<p>
  <strong>Zero-dependency local control plane for Claude Code, Codex, Gemini CLI &amp; OpenCode.</strong><br />
  Coordinate file-scope locks, evidence-backed handoffs, and 3-stage reviews across any AI coding harness — with zero cloud lock-in.
</p>

<p>
  <img src="https://img.shields.io/badge/Python-3.11%2B-38BDF8?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Dependencies-0%20Runtime-34D399?style=flat-square" alt="Zero Dependencies" />
  <img src="https://img.shields.io/badge/Protocol-MCP%20%2B%20HTTP%2FSSE-A855F7?style=flat-square" alt="MCP + HTTP/SSE" />
  <img src="https://img.shields.io/badge/License-MIT-818CF8?style=flat-square" alt="MIT License" />
</p>

<p>
  <a href="#-3-minute-quickstart">Quickstart</a> ·
  <a href="#-live-demo--cockpit">Live Demo &amp; Cockpit</a> ·
  <a href="#-why-meshbaton">Why MeshBaton</a> ·
  <a href="MCP.md">MCP Tools</a> ·
  <a href="CAPABILITY-MATRIX.md">Harness Matrix</a>
</p>

</div>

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

## ✨ Why MeshBaton?

Running **Claude Code**, **Codex**, **Gemini CLI**, or **OpenCode** in parallel on the same repository usually ends in overwritten files, lost context, and blind merges. **MeshBaton** solves this with a single local-first daemon:

| Capability | What MeshBaton Gives You |
|---|---|
| 🔒 **File-Scope Claims & Exclusive Locks** | Agents declare target files/directories before editing; collisions are blocked or queued before a single line is overwritten. |
| ↻ **Evidence-Backed Handoffs** | Pass the baton (`claude-code → codex → gemini-cli`) with attached `git diff`, test exit codes, and execution fencing. |
| 🔌 **Native MCP + CLI + HTTP/SSE** | Works out of the box via `meshbaton-mcp` (stdio), `/_board/mcp` (HTTP/SSE), or the `meshbaton` CLI with auto-pairing. |
| 🪶 **Zero Third-Party Dependencies** | Pure Python 3.11+ standard library (`sqlite3` WAL + `ThreadingHTTPServer`) and vanilla HTML/JS/CSS — no Docker, no Redis, no Node build step. |
| 🛡️ **Loopback-First Security** | Strict `127.0.0.1` authority boundary, per-workspace hashed tokens, and automatic secret redaction on shared context. |

---

## ⚡ 3-Minute Quickstart

Requires **Python 3.11+** (zero third-party runtime dependencies).

```sh
pip install -e .
```

1. **Start MeshBaton for your workspace** (defaults to `127.0.0.1:8790`, stores private state in `~/.scopebaton/state/<workspace-hash>`, never pollutes your git repo):
   ```sh
   meshbaton serve --workspace .
   ```
   On first boot, MeshBaton generates:
   - `admin-token` (for CLI/MCP auto-pairing via `runtime.json`)
   - `console-password` (for unlocking the Web Cockpit at `http://127.0.0.1:8790/_board`)

2. **Coordinate agents from any terminal inside the workspace** (auto-pairs with zero manual token copy-paste):
   ```sh
   meshbaton status
   meshbaton claim --title "Fix auth refresh" --scope src/auth.py
   meshbaton verify 1 --cmd "python -m pytest tests/test_auth.py"
   meshbaton handoff 1 --to codex-reviewer --stage independent_review --note "Ready for review"
   meshbaton done 1 --note "Accepted"
   ```

3. **Run the built-in 3-Harness Collaboration Relay Demo** (`claude-code → codex → opencode` with lock conflict, execution fencing, restart recovery, and SSE replay):
   ```sh
   meshbaton demo
   ```

---

## 🧩 First-Class Harness Support & Contracts

- [CAPABILITY-MATRIX.md](CAPABILITY-MATRIX.md): Per-harness support matrix (`claude-code`, `codex`, `opencode` Tier-1 `first-class`, plus Gemini CLI, Devin, Cursor, Aider, etc.).
- [MCP.md](MCP.md): Local stdio MCP server (`meshbaton-mcp` / `python -m agent_board.mcp_server`) exposing unified collaboration tools.
- [openapi.json](openapi.json): Documented `/_board/api/v1` HTTP API subset.
- [SECURITY.md](SECURITY.md): Loopback-only threat model and credential boundaries.
- [LICENSE](LICENSE): MIT License.
