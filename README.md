<div align="center">

<a href="https://github.com/arien-max/AllHarness">
  <img src="brand/allharness-logo.svg" alt="AllHarness Logo" width="88" height="88" />
</a>

<h1>AllHarness (All-Harness)</h1>

<p>
  <strong>The zero-dependency universal control plane for 36+ AI coding CLIs &amp; IDEs — MCP Remote Dev, Multi-Agent Collaboration Rooms, File-Scope Locks &amp; Knowledge Wiki.</strong><br />
  Connect Claude Code, Codex CLI, Gemini CLI, Devin, OpenCode, Cursor, Cline &amp; Web MCP clients to the same codebase with sandboxed remote file/git tools, multi-agent rooms, tamper-evident reviews, and token-budgeted context packing — 100% local-first.
</p>

<p>
  <a href="https://github.com/arien-max/AllHarness/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/arien-max/AllHarness/ci.yml?style=flat-square&label=CI&logo=github" alt="CI" /></a>
  <img src="https://img.shields.io/badge/Version-0.3.0-818CF8?style=flat-square" alt="Version 0.3.0" />
  <img src="https://img.shields.io/badge/Harnesses-36%2B%20CLIs%20%26%20IDEs-818CF8?style=flat-square" alt="36+ CLIs & IDEs" />
  <img src="https://img.shields.io/badge/MCP-Remote%20Dev%20%2B%20OAuth%202.1-C084FC?style=flat-square" alt="MCP Remote Dev + OAuth 2.1" />
  <img src="https://img.shields.io/badge/Dependencies-0%20Runtime-34D399?style=flat-square" alt="Zero Dependencies" />
  <img src="https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-38BDF8?style=flat-square" alt="Windows | macOS | Linux" />
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-818CF8?style=flat-square" alt="MIT License" /></a>
</p>

<p>
  <a href="#-core-advantages">Core Advantages</a> ·
  <a href="#-mcp-remote-development--oauth-21">MCP Remote Dev</a> ·
  <a href="#-multi-agent-collaboration-rooms">Multi-Agent Rooms</a> ·
  <a href="#-live-cockpit-ai-chat-handoff--multi-agent-showcase">Live Demo</a> ·
  <a href="#-3-minute-quickstart">Quickstart</a> ·
  <a href="docs/MCP.md">MCP Docs</a> ·
  <a href=".github/SECURITY.md">Security</a>
</p>

<br />

<a href="https://github.com/arien-max/AllHarness">
  <img src="brand/allharness-hero.svg" alt="AllHarness — Universal Control Plane for 36+ AI Coding CLIs &amp; IDEs" width="100%" />
</a>

</div>

---

## ✨ Core Advantages

Most AI coding tools trap you inside a single vendor's CLI, or let parallel agents silently overwrite each other's files. **AllHarness** turns your machine into a unified, **zero-dependency local-first control plane** (`Python 3.11+` stdlib only):

| Pillar | What It Solves | How AllHarness Does It |
|---|---|---|
| **🌐 MCP Remote Development** | Coding from web/mobile AI clients or remote harnesses without exposing raw shell | **Streamable HTTP/SSE + Stdio Proxy + OAuth 2.1 Discovery** with sandboxed `fs_list/read/search/edit`, safe `git_*`, `project_check`, per-project ACLs & secret redaction |
| **🤝 Multi-Agent Collaboration Rooms** | One agent can't do architecture, coding, and independent review well alone | **Role-Matched Expert Rooms** with smart avatar orchestration, tiered long-term room memory, peer `@` inquiries, context compression & Git worktree isolation |
| **🔒 File-Scope Arbitration** | Two agents editing `src/auth.py` at once and clobbering changes | **Advisory Scope Claims & Exclusive Locks** normalize path aliases and block/queue collisions before a byte is written |
| **⚡ Token-Budgeted Context Pack** | Agents burning 50k+ tokens grepping docs & repos on every turn | **`allharness context` (`context_pack` MCP)** delivers a `.gitignore`-aware `<= 2k`-token task pack with code entrypoints + live lock conflicts |
| **✅ 3-Stage Independent Review** | Agents marking their own unverified edits as "done" | **Hash-Chained + HMAC-Signed Evidence Ledger** enforcing `implement → independent_review (distinct actor) → accepted` with `gateway_verified` test receipts |
| **🧠 Project Knowledge Base & Wiki** | Repeated pitfalls and undocumented architecture drift | **L0/L1/L2 Knowledge Briefs (`<= 300` tokens)**, Git hotspot & drift detection, plus **zero-CDN interactive HTML5 Architecture Diagrams** |

---

## 🌐 MCP Remote Development & OAuth 2.1

Turn any local workspace into a **secure, remote-accessible MCP development server** — usable from **Claude Code**, **Codex**, **Gemini CLI**, **Cursor**, **OpenCode**, AND **Web MCP clients** (such as Gemini Web Custom Connections or Claude Web):

- **Dual Transport**:
  - **Streamable HTTP / SSE**: `http://127.0.0.1:8790/_board/mcp` (supports toolset filtering, read-only mode, and session termination from the Cockpit).
  - **Stdio Auto-Discovery Proxy**: `allharness mcp-proxy --workspace .` automatically discovers running standalone ports via `runtime.json`.
- **OAuth 2.1 Authorization Server + Dynamic Client Registration (`mcp_oauth.py`)**:
  Built-in `/.well-known/oauth-authorization-server` discovery and PKCE/token exchange so web-based AI clients can connect securely without pasting static admin keys.
- **Sandboxed Remote File & Git Toolset (`mcp_fs.py` + `mcp_dev.py`)**:
  - `fs_list`, `fs_find`, `fs_read`, `fs_search`, `fs_edit`, `fs_multi_edit` — path-jailed to registered project roots, with write-impact assessment and automatic worktree cache invalidation.
  - `project_info`, `git_log`, `git_show`, `git_branch`, `git_restore`, `git_commit`, `project_check` — safe remote dev intelligence with automatic **API key / token redaction** (`sk-*`, `ghp_*`, etc.).
- **MCP Hub Governance (`mcp_settings.py`)**:
  5-tab Web Cockpit (**Catalog · Inspector · Security · Monitor · Diagnostics**) with per-project read/write policies, scoped tokens, and full audit logs.

---

## 🤝 Multi-Agent Collaboration Rooms

Orchestrate heterogeneous AI agents (**Claude Code, Codex, Gemini CLI, Devin, OpenCode, DeepSeek, etc.**) inside structured **Collaboration Rooms** instead of ad-hoc copy-pasting:

- **Role-Matched Expert Avatars**: Built-in specialist personas (Architect, Backend Engineer, Frontend Reviewer, Security Auditor, etc.) matched automatically to your prompt and role.
- **Tiered Long-Term Room Memory & Context Compression**: Automatically distills `coreFacts`, `decisions`, `constraints`, `openQuestions`, and `risks` across rounds — bridging directly into the configured context compressor.
- **Peer `@` Inquiry & Immutable Run Snapshots**: Agents can `@mention` peers for cross-checks; every run captures an immutable context snapshot (`collaboration_context.py`) and writes back structured review findings.
- **Git Worktree Isolation & Agent Trace**: Run parallel lanes in isolated Git worktrees (`worktree_mgr.py`) with dry-run merge checks and a multi-project **Agent Trace Inspector** (`trace_api.py`).

---

## 🎬 Live Cockpit, AI Chat Handoff & Multi-Agent Showcase

### 1. Live Cross-Harness AI Chat Handoff & Context Compression

Watch **AllHarness** pass context across harnesses in real time (**Task Control & Scope Locks → Cross-Harness AI Chat Handoff → Multi-Agent Collaboration Room**):

<div align="center">
  <img src="brand/ai-handoff-demo.gif" alt="AllHarness Live Cross-Harness AI Chat Handoff &amp; Context Compression Demo" width="100%" />
</div>

### 2. Full Control Plane Walkthrough

Explore all 5 flagship consoles (**Task Control → AI Chat Handoff → Multi-Agent Rooms → MCP Remote Dev Hub → 36+ Harnesses Matrix**):

<div align="center">
  <img src="brand/allharness-demo.gif" alt="AllHarness Full Control Plane Walkthrough" width="100%" />
</div>

### 3. Flagship Consoles

<div align="center">
  <strong>Cross-Harness AI Chat Handoff (3-Column Session Switcher · Rich Markdown/Diff · 1-Click Compression &amp; Global Session Index)</strong><br /><br />
  <img src="brand/ai-handoff-preview.png" alt="AllHarness 3-Column AI Chat Handoff Console" width="100%" />
</div>

<br />

<div align="center">
  <strong>Multi-Agent Collaboration Rooms (Role-Matched Avatars · Tiered Room Memory · Independent Review &amp; Acceptance)</strong><br /><br />
  <img src="brand/collaboration-room-preview.png" alt="AllHarness Multi-Agent Collaboration Room" width="100%" />
</div>

<br />

<div align="center">
  <strong>MCP Remote Development Hub &amp; OAuth 2.1 (Sandboxed File/Git Tools · PKCE S256 · Client Connect Studio)</strong><br /><br />
  <img src="brand/mcp-remote-dev-preview.png" alt="AllHarness MCP Remote Development Hub" width="100%" />
</div>

<br />

<div align="center">
  <strong>36+ Multi-Client Harness Matrix (Auto-Probe, Model Pinning &amp; Reasoning Effort Control)</strong><br /><br />
  <img src="brand/harnesses-matrix-preview.png" alt="AllHarness 36+ Harnesses Matrix" width="100%" />
</div>

<br />

<div align="center">
  <strong>Task Control &amp; Scope Workbench (Real-Time Overlap Alerts &amp; Exclusive Locks)</strong><br /><br />
  <img src="brand/cockpit-preview.png" alt="AllHarness Task Control Cockpit" width="100%" />
</div>

### 4. Multi-Harness CLI Relay (Animated)

<div align="center">
  <img src="brand/allharness-demo.svg" alt="AllHarness 3-Harness Collaboration Relay Demo" width="92%" />
</div>

---

## 🧩 36+ Supported AI Coding CLIs, IDEs & Harnesses

AllHarness ships with built-in discovery, icon badges, ACP registry integration (`acp_registry.py`), and handoff adapters for **36 mainstream harnesses** (plus **`+ Manual CLI`** for any custom tool):

- **AI Coding CLIs (26)**:
  `Codex / ChatGPT` · `Claude Code` · `Gemini CLI` · `Devin CLI` · `OpenCode` · `Antigravity CLI (agy)` · `Aider` · `DeepSeek Harness (dsh)` · `GitHub Copilot CLI` · `Kilo Code CLI` · `Cline CLI` · `Roo Code` · `Goose CLI` · `Qwen Code CLI` · `Amp CLI` · `Factory Droid` · `Kiro` · `Amazon Q CLI` · `Continue CLI` · `Augment Auggie` · `OpenHands` · `ZCode / GLM` · `MiniMax Code (mcode)` · `MiniMax CLI (mmx)` · `CodeBuddy CLI` · `Grok Build`
- **AI IDEs & Editors (8)**:
  `Cursor` · `Windsurf` · `Antigravity` · `Trae` · `VS Code` · `Zed` · `IntelliJ IDEA` · `WorkBuddy`
- **Streaming APIs & Custom (2 + Extensible)**:
  `OpenAI-Compatible Streaming API` · `Mimo Harness` · **`+ Manual CLI`**

See [docs/CAPABILITY-MATRIX.md](docs/CAPABILITY-MATRIX.md) for Tier-1 `first-class` capabilities (`claude-code`, `codex`, `opencode`) and per-harness protocol support.

---

## ⚡ 3-Minute Quickstart

Requires **Python 3.11+** (zero third-party runtime dependencies).

```sh
git clone https://github.com/arien-max/AllHarness.git
cd AllHarness
pip install -e .
```

1. **Start AllHarness for your workspace** (defaults to `127.0.0.1:8790`, stores private state outside your repo under `~/.allharness/state/<workspace-hash>`):
   ```sh
   allharness serve --workspace .
   ```
   - **Web Cockpit**: `http://127.0.0.1:8790/_board`
   - **First-Run Security**: Guides you through setting a local console password on first launch (no hardcoded default password).
   - **CLI / MCP Auto-Pairing**: Automatically pairs via `runtime.json` + `admin-token` — zero manual token copy-paste.

2. **Coordinate agents & pack context from any terminal**:
   ```sh
   allharness status
   allharness context "auth refresh" --budget 1800
   allharness claim --title "Fix auth refresh" --scope src/auth.py
   allharness review 1 --to codex-reviewer --verify-cmd "python -m pytest tests/test_auth.py" --note "Ready for review"
   allharness review 1 --accept --agent codex-reviewer --note "Verified diff and tests"
   allharness done 1 --note "Accepted"
   ```

3. **Run the built-in 3-Harness Collaboration Relay Demo**:
   ```sh
   allharness demo
   ```

---

## 🔌 MCP Quick Setup

Connect any MCP-compatible client in one command:

```sh
# Claude Code (stdio auto-discovery proxy)
claude mcp add allharness -- allharness mcp-proxy --workspace .

# Or Streamable HTTP / SSE (supports remote dev & OAuth 2.1)
claude mcp add --transport http allharness "http://127.0.0.1:8790/_board/mcp" --header "Authorization: Bearer <TOKEN>"
```

See [docs/MCP.md](docs/MCP.md) for Codex/Gemini/Cursor snippets, OAuth 2.1 Web Client pairing, and the full remote-dev & collaboration tool catalog.

---

## 📚 Documentation & Project Structure

```text
AllHarness/
├── src/agent_board/     # Zero-dependency Python 3.11+ core, MCP remote dev, Multi-Agent Rooms, KB/Wiki & Cockpit UI
├── brand/               # AllHarness logos, social preview, live recordings & screenshots
├── docs/                # MCP reference, Capability Matrix, Comparison & Changelog
├── tests/               # Standalone unit tests, v0.3 feature tests & cockpit selftest
├── .github/             # CI workflow, Security policy & Contributing guide
└── pyproject.toml       # PEP 621 package metadata & CLI entrypoints
```

- [docs/MCP.md](docs/MCP.md) — MCP stdio, Streamable HTTP/SSE, OAuth 2.1 & Remote Dev tools
- [docs/CAPABILITY-MATRIX.md](docs/CAPABILITY-MATRIX.md) — Per-harness capability matrix
- [docs/COMPARISON.md](docs/COMPARISON.md) — Honest positioning against adjacent tools
- [docs/CHANGELOG.md](docs/CHANGELOG.md) — Release history

---

<div align="center">
  Built by <a href="https://github.com/arien-max">@arien-max</a> · Released under the <a href="LICENSE">MIT License</a>
</div>
