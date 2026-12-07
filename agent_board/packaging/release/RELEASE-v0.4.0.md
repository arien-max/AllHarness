## AllHarness v0.4.0 — Flagship Open-Source Release

**Run Claude Code, Codex, OpenCode, Gemini CLI, Cursor, and Zed in the same repository without silent file overwrites, 40k-token cold-start grep storms, or hallucinated `"tests pass"` handoffs.**

AllHarness `v0.4.0` delivers a local-first, zero-runtime-dependency (`dependencies = []`, Python 3.11+ standard library + SQLite WAL) coordination daemon, CLI, Streamable HTTP & stdio MCP server, Zed ACP server, and optional 2x Retina Web Cockpit across **Linux**, **Windows 11**, and **macOS**.

### Try It in 3 Seconds (Zero API Keys Required)

```sh
uvx allharness demo
# or from a local clone / wheel:
python -m agent_board.cli demo
```

Executes a deterministic 3-agent relay exercising live file-lock contention, `HTTP 409 STALE_EXECUTION` zombie worker fencing, daemon restart recovery, SSE `Last-Event-ID` event replay, and `gateway_verified` cross-model review in under 3 seconds.

### What's New in v0.4.0

- **Pre-Edit File & Glob Scope Arbitration**: Real-time advisory claims, exclusive FIFO lock queues (`allharness lock`), and contention-aware Git worktree isolation (`refs/allharness/*` immutable snapshots + safe read-only shared `node_modules`/`.venv` caches).
- **Zombie Worker Fencing & Atomic CAS Mutations**: Monotonic execution fence tokens reject late commits from timed-out retries with `HTTP 409 STALE_EXECUTION`; MCP file edits enforce SHA-256 Compare-And-Swap (`expectedSha256`) and syntax gates before writing bytes.
- **`<= 2k`-Token 4D Context Packer (`allharness context`)**: Combines SQLite FTS5 BM25 ranking, AST symbol entrypoints, Git co-change blast radius, and active peer-lock warnings so cold-start agents stop burning 40k tokens on blind tree scans.
- **Anti-Hallucination Review Gate & Cryptographic Provenance**: Distinguishes daemon-executed `gateway_verified` subprocess checks from caller `self_reported` assertions, anchors receipts in an append-only `HMAC-SHA256` ledger (`hmac-sha256-chain-v1`), enforces distinct-reviewer sign-off (`author != reviewer`), and exports verifiable Git notes (`refs/notes/allharness`) for CI (`allharness provenance verify-pr`).
- **5-Workspace MCP Control Center & Supply-Chain Firewall**: Pins upstream MCP tool schemas against silent `"rug-pull"` prompt injections, blocks cloud-metadata SSRF (`169.254.169.254`), and brokers short-lived quota-bounded virtual tokens (`ahvtok_*`) so raw API keys never enter agent prompts.
- **First-Class Linux, Windows 11 & macOS Parity**:
  - **Linux**: `~/.local/bin` discovery, `systemd --user` service installer (`allharness daemon install-service`), and loopback-strict SSH port-forwarding support.
  - **Windows 11**: `PATHEXT` (`.exe`/`.cmd`/`.bat`) discovery across `%APPDATA%\npm`, WinGet `Links`, and Scoop; `CREATE_NO_WINDOW` zero-popup subprocess execution; windowless `pythonw.exe` Startup background service.
  - **macOS**: Apple Silicon `/opt/homebrew/bin` & Intel `/usr/local/bin` discovery plus native `launchd` agent (`~/Library/LaunchAgents/dev.allharness.gateway.plist`).
- **Cleanroom Dual-Profile Packaging (`core` & `full`)**: Export a zero-coupling standalone distribution anytime via `allharness export-oss --profile core|full --strict`.

### One-Command Agent Setup

```sh
# Start local daemon (auto-pairs via ~/.allharness/state/<workspace-hash>)
allharness serve --workspace .

# Connect Claude Code over Streamable HTTP MCP
claude mcp add --transport http allharness http://127.0.0.1:8790/_board/mcp
```

## AllHarness v0.4.0 中文发行说明

**多智能体同仓协作协议层：让 Claude Code、Codex、OpenCode、Gemini CLI、Cursor 与 Zed 在同一个代码仓并行工作，终结静默改坏文件、冷启动 40k Token 盲搜与“口头测试通过”幻觉。**

1. **写前文件级互斥仲裁与智能 Worktree 隔离**：支持文件/目录级 Scope 认领、FIFO 公平锁等待队列，以及带只读依赖缓存共享（`node_modules`/`.venv` 安全解绑防误删）的自动 Git Worktree 隔离与三方合并。
2. **僵尸进程 `HTTP 409` 单调栅栏与 CAS 原子写盘**：每次执行分配单调递增栅栏令牌，超时晚到的后台重试提交直接返回 `HTTP 409 STALE_EXECUTION`；文件编辑强制校验 `expectedSha256` 与写前语法门禁。
3. **`<= 2k` Token 4D 上下文打包器**：融合 SQLite FTS5 全文检索、AST 符号入口、Git 历史共变耦合度与实时同行锁冲突预警。
4. **防幻觉独立评审与 `HMAC-SHA256` 证据链**：严格区分守护进程实跑的 `gateway_verified` 证据与模型自报的 `self_reported` 声明，强制异构评审人（`author != reviewer`）验收，并支持挂载至 `refs/notes/allharness` 供 GitHub Actions PR 校验。
5. **5 工作区 MCP 控制台与供应链安全防火墙**：内建工具 Schema 篡改锁定（防 Rug-Pull 提示词注入）、云元数据 SSRF 出站拦截与带次数/TTL 配额的虚拟凭据令牌（`ahvtok_*`）。
6. **Linux · Windows 11 · macOS 原生三端适配**：纯 Python 3.11+ 标准库零第三方运行时依赖（`dependencies = []`），一键注册系统用户态后台服务（`allharness daemon install-service`）。
