# AllHarness v0.4.0 Community Launch Kit (HN / X / Reddit)

## 1. Hacker News (`Show HN`)

**Title (`78` chars):**
`Show HN: AllHarness – Local coordination protocol for multi-agent coding (0 deps)`

**URL:**
`https://github.com/arien-max/AllHarness`

**First Author Comment:**

Hi HN,

Over the past few months I’ve been running Claude Code, Codex CLI, OpenCode, and Gemini CLI concurrently on the same repository. Running 2–4 heterogeneous coding agents in parallel consistently broke in four boring, systems-level ways:

1. Silent byte clobbering: Agent A refactors `src/auth/pkce.py` while Agent B overwrites the same lines 30 seconds later from a stale context window.
2. Zombie retries: A timed-out worker wakes up late and commits stale edits over already-accepted code.
3. Cold-start token burn: Every fresh agent turn burns 30k–60k tokens re-grepping the tree with zero awareness of who is currently editing what.
4. "Trust-me" handoffs: One agent says "all 18 tests pass," and the reviewing agent has no way to distinguish a real test execution from a hallucinated assertion.

AllHarness (`v0.4.0`, MIT) is a local-first coordination daemon, CLI, MCP server (Streamable HTTP + stdio), and Zed ACP server built purely on the Python 3.11+ standard library (`dependencies = []`, SQLite WAL + FTS5) across Linux, Windows 11, and macOS.

What it enforces at the protocol layer:
- Pre-edit file/glob scope claims, FIFO lock queues, and smart Git worktree isolation (with safe read-only dependency cache sharing so worktree cleanup never `rmtree`s your host `node_modules` or `.venv`).
- Monotonic execution fence tokens (`HTTP 409 STALE_EXECUTION`) + SHA-256 Compare-And-Swap (`expectedSha256`) file edits.
- A `<= 2k`-token 4D context packer combining SQLite FTS5 BM25, AST symbol entrypoints, Git co-change coupling, and live peer-lock warnings.
- Daemon-executed `gateway_verified` test proofs chained with `HMAC-SHA256` (distinct from caller `self_reported` claims) + `author != reviewer` gates + optional `refs/notes/allharness` Git provenance anchoring for CI.
- An MCP firewall that pins upstream tool schemas against rug-pull prompt injections, blocks metadata SSRF, and issues quota-bounded virtual tokens (`ahvtok_*`).

Honest boundary:
It is cooperative protocol coordination, not an OS kernel sandbox. It governs agents acting through AllHarness MCP/CLI/ACP/HTTP, not an uncooperative raw shell redirect bypassing the protocol.

Try the full 3-agent collision, HTTP 409 zombie fence, daemon restart, SSE replay, and verified review loop without configuring any LLM API key:

```sh
uvx allharness demo
```

## 2. X (Twitter) 6-Post Launch Thread

1. Running Claude Code, Codex, and Gemini CLI in the same repo sounds great until Codex overwrites Claude's uncommitted file, cold starts burn 40k tokens on grep, or an agent hallucinates "tests pass". Open-sourcing AllHarness v0.4.0 (MIT): 0-dep Python 3.11+ stdlib + SQLite WAL. *(Attach `docs/assets/hero-relay-dark.svg`)*
2. Instead of locking into one vendor's cloud runner, AllHarness gives Claude Code, Codex, OpenCode, Gemini CLI, Cursor & Zed a shared local protocol via MCP, ACP & CLI: pre-edit file locks, FIFO queues, HTTP 409 zombie worker fencing & SHA-256 CAS edits. *(Attach `docs/assets/cockpit-overview-dark.webp`)*
3. Cold-start token burn is solved before agents read full files: `allharness context "oauth pkce refresh" --budget 1800` packs `<= 2k` tokens using SQLite FTS5 BM25, AST symbol entrypoints, Git co-change coupling & active peer-lock warnings.
4. No more "trust-me" handoffs: AllHarness separates `self_reported` claims from daemon-executed `gateway_verified` runs, chains receipts with HMAC-SHA256, and enforces cross-model review (`author != reviewer`). *(Attach `docs/assets/cockpit-collab-dark.webp`)*
5. Built-in 5-Workspace MCP Control Center & Security Firewall: tool schema rug-pull pinning, cloud metadata SSRF blocking, quota virtual tokens (`ahvtok_*`), plus native Linux (`systemd`), Windows 11 (`pythonw.exe` Startup) & macOS (`launchd`) services. *(Attach `docs/assets/cockpit-mcp-dark.webp`)*
6. Try the 3-agent relay in 3s (0 API keys): `uvx allharness demo` | Connect Claude Code: `claude mcp add --transport http allharness http://127.0.0.1:8790/_board/mcp` | Repo: https://github.com/arien-max/AllHarness

## 3. Reddit (`r/ClaudeAI` / `r/LocalLLaMA` / `r/coding`)

**Title:** `I built an open-source, zero-dependency local protocol so Claude Code, Codex, and OpenCode stop overwriting each other's files in the same repo (Linux / Win11 / macOS)`

Repo: https://github.com/arien-max/AllHarness
