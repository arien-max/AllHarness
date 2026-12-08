<div align="center">

<img src="docs/assets/allharness-logo.svg" alt="AllHarness Constellation-A Logo" width="84" height="84" />

# AllHarness

**The Local-First Coordination Protocol for Multi-Agent Software Engineering**

Run **Claude Code**, **Codex**, **OpenCode**, **Gemini CLI**, **Cursor**, and **Zed** inside the same repository without silent file overwrites, 40k-token cold-start grep storms, or hallucinated `"tests pass"` handoffs.

多智能体同仓协作协议层：文件级互斥仲裁 · `<= 2k` Token 4D 上下文打包 · 僵尸进程 `HTTP 409` 栅栏 · 可验证 `HMAC-SHA256` 独立评审证据链

[![CI](https://github.com/arien-max/AllHarness/actions/workflows/ci.yml/badge.svg)](https://github.com/arien-max/AllHarness/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Zero Runtime Dependencies](https://img.shields.io/badge/dependencies-0%20(stdlib%20only)-10B981)](pyproject.toml)
[![Platforms](https://img.shields.io/badge/platform-Linux%20%7C%20Windows%2011%20%7C%20macOS-0EA5E9)](INTEGRATIONS.md)
[![Protocols](https://img.shields.io/badge/protocols-MCP%20%7C%20ACP%20%7C%20A2A%20%7C%20CLI-8B5CF6)](MCP.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-F59E0B)](LICENSE)

<br/>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/hero-banner-light.svg">
  <img alt="AllHarness — Local-First Multi-Agent Coordination Protocol Animated Banner" src="docs/assets/hero-banner-dark.svg" width="100%">
</picture>

</div>

## Why AllHarness Exists

Running two or more AI coding agents concurrently on one codebase breaks in four predictable ways:

1. **Silent byte clobbering** — Agent A refactors `src/auth/pkce.py` while Agent B overwrites the same lines from a stale snapshot 30 seconds later.
2. **Zombie retry corruption** — A timed-out background worker wakes up late and commits stale edits on top of accepted code.
3. **Cold-start token hemorrhage** — Every new agent turn burns `30,000–60,000` tokens re-scanning directory trees with zero visibility into active peer locks or co-change blast radius.
4. **Unverifiable `"trust-me"` handoffs** — An implementer asserts *"all 18 unit tests pass"*, and the reviewer has no cryptographic way to distinguish a real daemon-executed test run (`gateway_verified`) from an LLM hallucination (`self_reported`).

**AllHarness** solves coordination at the **protocol layer** — shipping a pure-Python (`dependencies = []`) local daemon, CLI, Streamable HTTP & stdio MCP server, Zed ACP server, and optional 2x Retina Web Cockpit backed by SQLite WAL.

## 5 Architectural Moats

| Capability | Single-Vendor Agent SDKs | `tmux` / Worktree Wrappers | Cloud Agent Sandboxes | **AllHarness** |
| :--- | :--- | :--- | :--- | :--- |
| **Cross-vendor interoperability** | Locked to 1 model vendor | Manual copy-paste | Proprietary cloud runners | **Claude Code + Codex + OpenCode + Gemini + Cursor + Zed** |
| **Pre-edit scope arbitration** | None | Late Git merge conflicts | None | **Real-time file/glob locks, FIFO wait queue & smart worktree advice** |
| **Zombie worker protection** | Last-write-wins overwrite | None | Container kill only | **Monotonic fence tokens + `HTTP 409 STALE_EXECUTION` + CAS `expectedSha256`** |
| **Cold-start context efficiency** | Full-repo grep every turn | None | Proprietary vector index | **`<= 2k`-token 4D SQLite FTS5 + AST + Git co-change context pack** |
| **Anti-hallucination review gate** | Self-reported prose | Manual human check | CI after push | **`gateway_verified` vs `self_reported` HMAC-SHA256 chain + `author != reviewer`** |
| **MCP supply-chain defense** | Raw unvetted tool calls | None | Vendor-specific | **Tool schema rug-pull pinning, SSRF firewall & quota virtual tokens (`ahvtok_*`)** |
| **Install & OS footprint** | Node / Docker / API keys | macOS/Linux bash scripts | SaaS subscription | **Python 3.11+ stdlib (`0` third-party deps) · Linux · Windows 11 · macOS** |

## 30-Second Tryout (Zero API Keys Required)

Experience a real 3-harness collision interception, `HTTP 409` zombie fence, daemon restart, SSE event replay, and `gateway_verified` independent review loop in under 3 seconds:

```sh
# Run directly from source or an installed wheel
python -m agent_board.cli demo

# Or once published / installed globally via uv or pipx:
uvx allharness demo
```

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-relay-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/hero-relay-light.svg">
  <img alt="AllHarness 3-Agent Collision Prevention, HTTP 409 Zombie Fencing, and HMAC-Verified Handoff" src="docs/assets/hero-relay-dark.svg" width="100%">
</picture>

## Cross-Platform Installation & Native Background Service

AllHarness treats **Linux**, **Windows 11**, and **macOS** as first-class citizens — automatically normalizing filesystem case sensitivity, NTFS/POSIX file locks, windowless subprocess flags, and user CLI search paths.

### Linux (Ubuntu · Debian · Arch · Fedora · Homebrew · Remote SSH)

```sh
# Option A: Homebrew (Linuxbrew)
brew tap arien-max/tap
brew install allharness

# Option B: From source or PyPI wheel (uv / pipx / pip)
uv tool install .          # or: pipx install . / pip install -e .

allharness doctor          # probes Python 3.11+, Git merge-tree, SQLite FTS5 & ~/.local/bin CLIs
allharness serve --workspace .
```

- **User-level `systemd` service** (`~/.config/systemd/user/allharness.service`, or `brew services start allharness`):
  ```sh
  allharness daemon install-service --workspace .
  systemctl --user enable --now allharness.service
  ```
- **Headless Remote SSH workflow**: AllHarness binds strictly to loopback (`127.0.0.1:8790`) by default. Forward the port over SSH (`ssh -L 8790:127.0.0.1:8790 devbox`) to use the full Web Cockpit and local MCP bridge with zero public port exposure.

### Windows 11 (Scoop · Standalone Portable ZIP · WinGet · PowerShell 7)

```powershell
# Option A: Scoop (official bucket — isolated venv shim, < 2s offline install)
scoop bucket add allharness https://github.com/arien-max/scoop-bucket
scoop install allharness

# Option B: Standalone Portable EXE (zero Python installation required!)
# Download allharness-0.4.0-windows-x64.zip from GitHub Releases, extract allharness.exe, and run:
.\allharness.exe demo

# Option C: From source or Python wheel
uv tool install .          # or: py -3.11 -m pip install -e .

allharness doctor          # resolves .exe/.cmd/.bat across %APPDATA%\npm, WinGet Links & Scoop
allharness serve --workspace .
```

- **Standalone Portable ZIP & WinGet 1.9 manifests**: Prebuilt single-file [`allharness-0.4.0-windows-x64.zip`](https://github.com/arien-max/AllHarness/releases/latest) (plus `winget-manifests-0.4.0.zip` and `SHA256SUMS.txt`) are published on [GitHub Releases](https://github.com/arien-max/AllHarness/releases/latest).
- **Zero console popups**: Background Git, verification, and CLI probes execute with `CREATE_NO_WINDOW` and UTF-8 stdio discipline.
- **Windowless Startup background service** (`pythonw.exe` launcher under `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup`, zero admin UAC prompt required):
  ```powershell
  allharness daemon install-service --workspace .
  allharness daemon status
  ```

### macOS (Apple Silicon & Intel · Homebrew Tap)

```sh
# Option A: Official Homebrew Tap (recommended)
brew tap arien-max/tap
brew install allharness
brew services start allharness

# Option B: From source or PyPI wheel
uv tool install .          # or: pipx install .

allharness doctor          # auto-discovers /opt/homebrew/bin, /usr/local/bin & ~/.local/bin
allharness serve --workspace .
```

- **Native `launchd` agent** (`brew services start allharness`, or `~/Library/LaunchAgents/dev.allharness.gateway.plist` when installed from source):
  ```sh
  allharness daemon install-service --workspace .
  launchctl load -w ~/Library/LaunchAgents/dev.allharness.gateway.plist
  ```

## Connect Every Agent in One Command

On first boot, AllHarness writes private runtime state outside your repository under `~/.allharness/state/<workspace-hash>` and auto-pairs local CLI and stdio MCP clients with zero manual token copying.

**Claude Code (Streamable HTTP MCP):**

```sh
claude mcp add --transport http allharness http://127.0.0.1:8790/_board/mcp
```

**Codex CLI / OpenCode / Cursor / Windsurf / Claude Desktop (`.mcp.json` stdio auto-pairing):**

```json
{
  "mcpServers": {
    "allharness": {
      "command": "allharness-mcp",
      "args": ["--workspace", "."]
    }
  }
}
```

**Zed & ACP-native editors (`settings.json`):**

```json
{
  "agent_servers": {
    "AllHarness": {
      "command": "allharness",
      "args": ["acp-serve", "--workspace", "."]
    }
  }
}
```

## Product Walkthrough & Live Cockpit in Action

Every capability in AllHarness is accessible headless via CLI/MCP **and** observable live in the built-in browser Cockpit (`http://127.0.0.1:8790/_board`) with instant Dark/Light theme and EN/ZH bilingual switching.

### 1. Real-Time Scope Lock Arbitration & Task Control Workbench

Before touching disk, agents request a `<= 2k`-token 4D context pack and claim explicit file or glob scopes. Contending edits enter a deterministic FIFO wait queue (or spin up an isolated Git worktree with shared read-only dependency caches) instead of clobbering bytes:

```sh
# 1. Pack ranked AST entrypoints, Git co-change coupling & active lock warnings in <= 1,800 tokens
allharness context "oauth pkce refresh rotation" --budget 1800

# 2. Acquire an exclusive lock before editing (contending agents queue safely or isolate in a worktree)
allharness lock --agent claude-code --title "Harden OAuth 2.1 PKCE replay guard" --scope src/auth/pkce.py
```

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/cockpit-overview-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/cockpit-overview-light.webp">
  <img alt="AllHarness Task Control Workbench (Animated Walkthrough) — Active Exclusive Locks, FIFO Contention Queue, and 6-Channel Liveness" src="docs/assets/cockpit-overview-dark.webp" width="100%">
</picture>

### 2. Cross-Vendor Multi-Agent Collaboration Room & `gateway_verified` Gate

Combine heterogeneous models by strength — e.g., **Claude Code** as Lead Architect, **Gemini CLI** as Cross-Platform Systems Worker, and **Codex** as Independent Security Reviewer. Self-reported claims cannot unlock `accepted`; the daemon executes the verification command itself and anchors the exit code into an append-only `HMAC-SHA256` chain:

```sh
# Hand off to a distinct model family with a daemon-executed verification proof
allharness review 1 --to codex-reviewer \
  --verify-cmd "python -m unittest tests/test_pkce.py" \
  --note "PKCE refresh rotation verified; ready for cross-model audit"

# Independent reviewer (author != reviewer enforced) accepts and releases queued contenders
allharness review 1 --accept --agent codex-reviewer --note "HMAC proof #01 & diff verified"
allharness done 1 --note "Merged cleanly"
```

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/cockpit-collab-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/cockpit-collab-light.webp">
  <img alt="AllHarness Multi-Agent Collaboration Room (Animated Walkthrough) — Cross-Vendor Lead, Worker, and Independent Security Reviewer Relay" src="docs/assets/cockpit-collab-dark.webp" width="100%">
</picture>

### 3. 5-Workspace MCP Control Center & Supply-Chain Security Firewall

Inspect federated MCP servers, auto-generate copy-paste client configs, pin tool schemas against silent `"rug-pull"` prompt injections, block cloud-metadata SSRF (`169.254.169.254`), and issue short-lived quota-bounded virtual tokens (`ahvtok_*`) so raw upstream API keys never enter agent prompts:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/cockpit-mcp-dark.webp">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/cockpit-mcp-light.webp">
  <img alt="AllHarness 5-Workspace MCP Control Center (Animated Walkthrough) and Default-Deny Security Firewall" src="docs/assets/cockpit-mcp-dark.webp" width="100%">
</picture>

## Reproducible Reliability Benchmark (MARB) & Cleanroom Packaging

Verify every protocol guarantee or regenerate the product showcase locally:

```sh
# Run the 4-scenario Multi-Agent Reliability Benchmark (collision, hallucination, MCP rug-pull, token budget)
allharness marb

# Export a zero-coupling standalone open-source repository (`core` or `full` profile)
allharness export-oss --profile full --out ./dist-allharness-oss --apply --strict
```

## Honest Enforcement Boundary

AllHarness is **cooperative protocol coordination, not an OS kernel sandbox**:

- **Protocol-layer locking**: Scope claims, FIFO locks, monotonic execution fencing (`HTTP 409`), and CAS (`expectedSha256`) file mutations govern agents operating through AllHarness MCP tools, CLI, ACP, or HTTP API. They cannot stop an uncooperative raw shell command from writing directly to the filesystem.
- **Worktrees isolate edits, not OS privilege**: Managed Git worktrees (`refs/allharness/*`) eliminate working-tree collisions, while optional container/bubblewrap runners (`sandbox_runner`) should be enabled when executing untrusted code.
- **Cryptographic provenance vs. external CI**: `gateway_verified` entries are executed and HMAC-chained by the local daemon (`evidence-chain-key`) and can be anchored to Git notes (`refs/notes/allharness`) via `allharness provenance anchor` for independent GitHub Actions PR verification (`allharness provenance verify-pr`).

## Contracts & Documentation

- **[MCP.md](MCP.md)** — Streamable HTTP (`/_board/mcp`), SSE, and `allharness-mcp` stdio transport contracts.
- **[INTEGRATIONS.md](INTEGRATIONS.md)** — Setup recipes for Claude Code, Codex, OpenCode, Gemini CLI, Cursor, and Zed.
- **[WORKTREES.md](WORKTREES.md)** — Smart worktree isolation policy, immutable Git snapshots, and 3-way auto-integration.
- **[CAPABILITY-MATRIX.md](CAPABILITY-MATRIX.md)** — Measured capability tiers across CLI and GUI coding harnesses.
- **[openapi.json](openapi.json)** — Versioned OpenAPI schema for `/_board/api/v1/*`.
- **[SECURITY.md](SECURITY.md)** — Loopback trust boundary, virtual credential broker, and vulnerability disclosure policy.
- **[COMPARISON.md](COMPARISON.md)** — Architectural trade-offs vs. single-vendor SDKs and worktree wrappers.
- **[DOGFOODING.md](DOGFOODING.md)** — Real multi-agent collision, worktree, and evidence metrics from active development.
- **[CONTRIBUTING.md](CONTRIBUTING.md)** & **[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)** — Cleanroom contribution standards.
- **[CHANGELOG.md](CHANGELOG.md)** — Release history.
- **[LICENSE](LICENSE)** — MIT License.
