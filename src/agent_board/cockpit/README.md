# AllHarness Control Hub (`/_board`)

Zero-dependency, open-source local multi-agent multiplexer, file-lock coordinator, and cross-CLI handoff control plane (Python stdlib + SQLite WAL + single-file HTML/JS UI).

## Quickstart

Use the supported install/run instructions in [../README.md](../README.md). Do not
point a standalone evaluation at a production `var/board` state directory. Optional
adapters (`deploy`, `skills`, `engine`, `auth`) degrade gracefully when running
standalone outside FlowOps.

> **开发与开源规范**：修改或新增 `tools/agent_board/` 代码前，请先阅读 [DEVELOPMENT-SPEC.md](../DEVELOPMENT-SPEC.md)（零依赖红线、业务解耦、并发缓存、安全与前端双主题规范）。

## CLI installation and model selection

1. Open **Harnesses** on the gateway host. **Install** runs the vendor's documented npm or uv command when the package manager is available. **Official download** opens the vendor's Windows installer or archive. The guide is available on every CLI card.
2. Use **Probe local CLIs** after installing manually. Detection checks the current PATH, registered Windows paths and usual package-manager locations. For a portable or custom installation, open **Set CLI path**, enter the executable's absolute path and select **Verify and save**. The gateway runs the executable's version command before saving.
3. In a task, choose the CLI and worktree, then select **Discover models**. Choose a returned model or enter a custom ID. This sends the selected ID with the task. **Save model** makes that choice the default for the Harness. Signing in and granting provider access remain part of the CLI's normal setup.

Model results show their source. A CLI may expose a configured or supported catalog while provider entitlements are checked when running the model. Gemini uses its official aliases. Aider exposes its supported catalog. IDE handoff and API-only adapters use their own setup.

## Interactive ACP chat and context transfer

ACP-capable harnesses (currently Devin CLI) expose a chat-style multi-turn console from the task workbench. The console keeps the native ACP session alive, streams assistant/tool/plan updates, shows blocking permission requests inline, and persists transcripts in SQLite so the gateway can resume after restart.

Context transfer is explicit rather than a hidden paste into the composer. Before starting or augmenting a chat, the operator chooses a source and audits a collapsed preview. The gateway prefers a real saved ACP transcript, falls back to the real harness run input/output log, and uses board metadata/messages only as a clearly marked final fallback. The selected evidence is injected as one provenance-tagged context turn; subsequent messages remain ordinary multi-turn chat in the same session. Manual Markdown handoff remains available for non-ACP harnesses.

Relevant endpoints: `POST /_board/api/chat/context` previews evidence without starting a CLI; `POST /_board/api/chat/open` opens/reuses a session and optionally queues a context seed; `GET /_board/api/chat/detail` reads the persisted transcript; `POST /_board/api/chat/send`, `/cancel`, `/close`, `/permission`, and `/config` operate the live session. Chat mutations are local-operator-only.

## Architecture & Portability

- `../storage.py`: SQLite WAL persistence (`board.db`), automatic one-time migration from `board.json`, indexed server-side pagination, `task_runs`, and `events` audit log.
- `../harness.py`: Auto-discovers installed CLIs (`codex`, `devin`, `claude`, `opencode`, `gemini`, `aider`) and IDE/API harnesses, supports `handoff`, `dry_run`, and live background `exec` with incremental log streaming. Extend or override via `<state_dir>/harnesses.json`.
- `../store.py`: Lock/conflict/lease/takeover engine + monotonic `revision` SSE event bus.
- `../api.py` & `../server.py`: HTTP + SSE JSON API (`/_board/api/events`, `/_board/api/tasks`, `/_board/api/tasks/switch-harness`, `/_board/api/runs/*`).
- `../cockpit.html` & `../page.py`: Commercial-grade single-file UI with zero external JS/CSS/CDN dependencies, dark/light themes, multi-task pinned switcher, and live log terminal.

## Multi-Project Gateway Hub

The cockpit **Projects & Sharing** view manages external repositories without copying them into FlowOps:

1. Paste an absolute project folder, or click **Browse** to use the local operator-only folder picker, then import it into the gateway registry.
2. Select mainstream clients/harnesses (Codex/ChatGPT, Claude Code, OpenCode, WorkBuddy, CodeBuddy, Devin, DeepSeek Harness, Mimo Harness, Gemini CLI, Aider, Antigravity, Trae, Cursor, Windsurf, Copilot) and inject/update the managed `FLOWOPS-GATEWAY` block.
3. Injection creates `.flowops/gateway-rules.md` plus a local `.flowops/gateway-token`; the token is hashed in SQLite and added to `.gitignore`. Re-injection preserves an existing valid token instead of breaking active agents.
4. `tools/boardq.py` discovers `.flowops/gateway-token` upward from the external project root and automatically scopes claims to that project; the token cannot perform operator-only sharing/admin actions.

Local user/project `SKILL.md` files are scanned into a metadata catalog. Discovery combines curated mainstream client locations, portable `which/where` CLI probing, exact GUI config/install hints, and a bounded one-level scan for `<client>/skills` under home and platform application-data directories; detected evidence and skill-root quick filters are shown in the cockpit. Nothing is shared by default: an operator must explicitly check a skill, at which point a bounded content snapshot is exposed through `/_board/api/shared/context`. MCP failures can likewise be reported, deduplicated by signature, optionally shared, and consumed by agents in other projects/harnesses.

Useful endpoints:

- `GET/POST /_board/api/projects*` — list/import/inject registered projects.
- `GET /_board/api/skills/local`, `POST /_board/api/skills/share` — scan and explicitly share client skills.
- `GET /_board/api/fs/browse` — local operator-only directory browsing for the project folder picker.
- `GET/POST /_board/api/mcp-errors*` — report/list/share MCP error knowledge.
- `GET /_board/api/shared/context?project=<key>` — machine-readable cross-project shared context for agents.
