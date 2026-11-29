<div align="center">

<a href="https://github.com/arien-max/MeshBaton">
  <img src="brand/meshbaton-logo.svg" alt="MeshBaton Logo" width="84" height="84" />
</a>

<h1>MeshBaton</h1>

<p>
  <strong>The zero-dependency local control plane for 36+ AI coding CLIs &amp; IDEs — Claude Code, Codex CLI, Gemini CLI, Devin, OpenCode, Cursor, Cline, Roo Code &amp; Aider.</strong><br />
  Prevent multi-agent file collisions with file-scope locks, pass evidence-backed handoffs across any AI coding harness, and run 3-stage reviews over MCP — 100% local-first.
</p>

<p>
  <a href="https://github.com/arien-max/MeshBaton/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/arien-max/MeshBaton/ci.yml?style=flat-square&label=CI&logo=github" alt="CI" /></a>
  <img src="https://img.shields.io/badge/Harnesses-36%2B%20CLIs%20%26%20IDEs-a586f5?style=flat-square" alt="36+ CLIs & IDEs" />
  <img src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-38BDF8?style=flat-square" alt="Windows | macOS | Linux" />
  <img src="https://img.shields.io/badge/Python-3.11%2B-38BDF8?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Dependencies-0%20Runtime-34D399?style=flat-square" alt="Zero Dependencies" />
  <img src="https://img.shields.io/badge/Protocol-MCP%20%2B%20HTTP%2FSSE-A855F7?style=flat-square" alt="MCP + HTTP/SSE" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-818CF8?style=flat-square" alt="MIT License" /></a>
</p>

<p>
  <a href="#-3-minute-quickstart">Quickstart</a> ·
  <a href="#-real-ai-chat-handoff--cockpit-demo">Live Video &amp; Screenshots</a> ·
  <a href="#-36-supported-ai-coding-clis-ides--harnesses">36+ Harnesses</a> ·
  <a href="#-why-multi-cli--multi-harness">Multi-CLI Advantages</a> ·
  <a href="#-mcp-integration">MCP Setup</a> ·
  <a href=".github/SECURITY.md">Security</a>
</p>

<br />

<a href="https://github.com/arien-max/MeshBaton">
  <img src="brand/meshbaton-hero.svg" alt="MeshBaton — Multi-Agent Mesh &amp; Handoff Control Plane" width="100%" />
</a>

</div>

---

## 🎬 Real AI Chat Handoff & Cockpit Demo

### 1. Live AI Chat Handoff & Context Compression (Real Browser Recording)

Watch **MeshBaton Cockpit** in action: unlocking the local control plane, inspecting claimed file scopes, switching into **AI Chat Handoff**, reviewing compressed cross-harness context, and inspecting the live **Topology & Locks** mesh:

<div align="center">
  <img src="brand/ai-handoff-demo.gif" alt="MeshBaton Real AI Chat Handoff &amp; Cockpit Demo" width="100%" />
  <p><sub>Prefer full HD? <a href="brand/ai-handoff-demo.mp4">Download / Watch MP4</a></sub></p>
</div>

### 2. Flagship Console: 3-Column AI Chat Handoff & Global Session Index

<div align="center">
  <strong>Cross-Harness AI Chat Handoff (Multi-Client Session Switcher · Rich Markdown/ACP Chat · 1-Click Compression &amp; Attach to Handoff)</strong><br /><br />
  <img src="brand/ai-handoff-preview.png" alt="MeshBaton 3-Column AI Chat Handoff Console" width="100%" />
</div>

<br />

<div align="center">
  <strong>36+ Multi-Client Harness Matrix (Auto-Probe, Model Pinning &amp; Reasoning Effort Control)</strong><br /><br />
  <img src="brand/harnesses-matrix-preview.png" alt="MeshBaton 36+ Harnesses Matrix" width="100%" />
</div>

<br />

<div align="center">
  <strong>Task Control &amp; Scope Workbench (Real-Time Overlap Alerts &amp; Exclusive Locks)</strong><br /><br />
  <img src="brand/cockpit-preview.png" alt="MeshBaton Task Control Cockpit" width="96%" />
</div>

### 3. Multi-Harness CLI Relay (Animated)

<div align="center">
  <img src="brand/meshbaton-demo.svg" alt="MeshBaton 3-Harness Collaboration Relay Demo" width="92%" />
</div>

---

## 🚀 Why Multi-CLI & Multi-Harness?

Most AI coding tools trap you inside a single vendor's CLI or IDE. **MeshBaton** turns your local machine into a unified **multi-agent control plane** across **36+ CLIs and IDEs**:

1. **🔓 Zero Vendor Lock-In — Mix & Match Any CLI on One Repo**
   Run **Claude Code** for architecture, **Codex CLI** for test generation, **Gemini CLI** or **Devin CLI** for independent review, and **Cursor / Windsurf / Zed** for manual edits — all on the exact same repository without overwriting each other's files.
2. **🎛️ One-Click CLI Auto-Discovery, Model & Reasoning Effort Control**
   Automatically probes installed CLIs on your machine, pins default models, toggles reasoning effort (`low` / `medium` / `high` / `xhigh`), and checks for updates across all 36+ harnesses from one dashboard — plus **`+ Manual CLI`** to register any custom internal tool in seconds.
3. **↻ Cross-Harness Context Handoff (No Copy-Paste)**
   Start a task in Claude Code, compress the conversation into a structured handoff brief, attach `git diff` + test exit receipts, and pass the baton directly to Codex CLI or OpenCode.
4. **🧠 Unified MCP + Rules + Shared Skills**
   Inject consistent collaboration rules (`AGENTS.md` / `CLAUDE.md` / `GEMINI.md`) and share local skills & MCP troubleshooting fixes across every connected harness.

---

## 🧩 36+ Supported AI Coding CLIs, IDEs & Harnesses

MeshBaton ships with built-in discovery, icon badges, and handoff adapters for **36 mainstream harnesses** (plus custom CLI import):

- **AI Coding CLIs (26)**:
  `Codex / ChatGPT` · `Claude Code` · `Gemini CLI` · `Devin CLI` · `OpenCode` · `Antigravity CLI (agy)` · `Aider` · `DeepSeek Harness (dsh)` · `GitHub Copilot CLI` · `Kilo Code CLI` · `Cline CLI` · `Roo Code` · `Goose CLI` · `Qwen Code CLI` · `Amp CLI` · `Factory Droid` · `Kiro` · `Amazon Q CLI` · `Continue CLI` · `Augment Auggie` · `OpenHands` · `ZCode / GLM` · `MiniMax Code (mcode)` · `MiniMax CLI (mmx)` · `CodeBuddy CLI` · `Grok Build`
- **AI IDEs & Editors (8)**:
  `Cursor` · `Windsurf` · `Antigravity` · `Trae` · `VS Code` · `Zed` · `IntelliJ IDEA` · `WorkBuddy`
- **Streaming APIs & Custom (2 + Extensible)**:
  `OpenAI-Compatible Streaming API` · `Mimo Harness` · **`+ Manual CLI`** (register any custom binary)

See [docs/CAPABILITY-MATRIX.md](docs/CAPABILITY-MATRIX.md) for Tier-1 `first-class` capabilities (`claude-code`, `codex`, `opencode`) and per-harness protocol support.

---

## 🔥 The Problem vs. MeshBaton

| Without MeshBaton | With MeshBaton |
|---|---|
| Two agents edit `src/auth.py` at the same time and overwrite each other | 🔒 **File-Scope Claims & Exclusive Locks** block or queue collisions before a single byte is written |
| Switching from Claude Code to Codex means manually copy-pasting diffs & prompts | ↻ **Evidence-Backed Handoffs** pass `git diff`, test exit codes, and compressed chat context in one click |
| Heavy orchestrators force you into Docker, Redis, or proprietary cloud wrappers | 🪶 **Zero-Dependency Local Daemon** built on Python 3.11+ stdlib (`sqlite3` WAL + `ThreadingHTTPServer`) |
| Agents silently lose track of verification or skip independent review | ✅ **3-Stage Review Pipeline** (`claim → verify → independent_review → done`) with gateway-verified receipts |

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
   - **Default Console Password**: `abc123` (change anytime in **Settings → Security**, or override via `MESHBATON_CONSOLE_PASSWORD`)
   - **CLI / MCP Auto-Pairing**: Automatically pairs via `runtime.json` + `admin-token` — zero manual token copy-paste.

2. **Coordinate agents from any terminal inside the workspace**:
   ```sh
   meshbaton status
   meshbaton claim --title "Fix auth refresh" --scope src/auth.py
   meshbaton verify 1 --cmd "python -m pytest tests/test_auth.py"
   meshbaton handoff 1 --to codex-reviewer --stage independent_review --note "Ready for review"
   meshbaton done 1 --note "Accepted"
   ```

3. **Run the built-in 3-Harness Collaboration Relay Demo & Environment Doctor** (`claude-code → codex → opencode` with lock conflict, execution fencing, restart recovery, and SSE `Last-Event-ID` replay):
   ```sh
   meshbaton demo
   meshbaton doctor
   ```

---

## 🔌 MCP Integration

Expose MeshBaton's scope locks, handoffs, and verification ledger directly to your AI coding agents over **Model Context Protocol (MCP)**:

```sh
# Claude Code (stdio)
claude mcp add meshbaton -- meshbaton-mcp --workspace .
```

See [docs/MCP.md](docs/MCP.md) for HTTP/SSE endpoints, Codex/Gemini/Cursor snippets, and the full tool catalog.

---

## 📚 Documentation & Project Structure

```text
MeshBaton/
├── src/agent_board/     # Zero-dependency Python 3.11+ core & vanilla Cockpit UI
├── brand/               # MeshBaton logos, live recordings & screenshots
├── docs/                # MCP reference, Capability Matrix & Changelog
├── tests/               # Standalone unit tests & cockpit selftest
├── .github/             # CI workflow, Security policy & Contributing guide
└── pyproject.toml       # PEP 621 package metadata & CLI entrypoints
```

---

<div align="center">
  Built by <a href="https://github.com/arien-max">@arien-max</a> (arienluckly) · Released under the <a href="LICENSE">MIT License</a>
</div>
