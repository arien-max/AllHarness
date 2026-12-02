# AllHarness Harness Capability Matrix

AllHarness separates **discovery** (detecting an installed tool), **launch** (spawning a turn), and **first-class collaboration** (existing-session attach, delegation, cancellation, permission approval, and cross-restart resume).

| Harness | Tier | Protocol | Existing Session Attach | Delegate | Cancel | Permission Approval | Cross-Restart Resume | Min Verified Version |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `claude-code` (Claude Code) | `first-class` | `cli-stream-json` | Yes | handoff, exec, chat | process-terminate | cli-permission-mode | Yes | `1.0.0` |
| `codex` (Codex / ChatGPT) | `first-class` | `cli-exec-jsonl` | Yes | handoff, exec, chat | process-terminate | cli-sandbox-mode | Yes | `0.20.0` |
| `opencode` (OpenCode) | `first-class` | `acp+cli-json` | Yes | handoff, exec, chat, acp | acp-session-cancel + process-terminate | acp-inline-approval + plan/auto | Yes | `0.1.0` |
| `devin` (Devin CLI) | `supported` | `acp+cli-exec` | Yes | handoff, exec, chat, acp | acp-session-cancel + process-terminate | acp-inline-approval | Yes | `-` |
| `gemini-cli` (Gemini CLI) | `supported` | `cli-stream-json` | Yes | handoff, exec, chat | process-terminate | cli-approval-mode | Yes | `-` |
| `agy` (Antigravity CLI (agy)) | `supported` | `cli-stream-json` | Yes | handoff, exec, chat | process-terminate | No | Yes | `-` |
| `aider` (Aider) | `supported` | `cli-exec` | No | handoff, exec, chat | process-terminate | No | No | `-` |
| `codebuddy` (CodeBuddy CLI) | `supported` | `cli-stream-json` | Yes | handoff, exec, chat | process-terminate | cli-permission-mode | Yes | `-` |
| `deepseek-harness` (DeepSeek Harness) | `supported` | `cli-jsonl` | Yes | handoff, exec, chat | process-terminate | DSH_PERMISSION_MODE sandbox preset | Yes | `-` |
| `zcode` (GLM ZCode) | `supported` | `cli-stream-json` | Yes | handoff, exec, chat | process-terminate | No | Yes | `-` |
| `minimax-code` (MiniMax Code (mcode)) | `supported` | `acp+cli-exec` | Yes | handoff, exec, chat, acp | acp-session-cancel + process-terminate | acp-inline-approval | Yes | `-` |
| `grok` (Grok Build) | `supported` | `acp+cli-stream-json` | Yes | handoff, exec, chat, acp | acp-session-cancel + process-terminate | acp-inline-approval | Yes | `-` |
| `openai-api` (OpenAI-Compatible API) | `supported` | `http-sse` | No | chat, compress | http-stream-cancel | No | Yes | `-` |
| `antigravity` (antigravity) | `discovery-only` | `cli-custom` | No | handoff | No | No | No | `-` |
| `cursor` (cursor) | `discovery-only` | `cli-custom` | No | handoff | No | No | No | `-` |
| `windsurf` (windsurf) | `discovery-only` | `cli-custom` | No | handoff | No | No | No | `-` |
| `trae` (trae) | `discovery-only` | `cli-custom` | No | handoff | No | No | No | `-` |
| `workbuddy` (workbuddy) | `discovery-only` | `cli-custom` | No | handoff | No | No | No | `-` |
| `vscode` (vscode) | `discovery-only` | `cli-custom` | No | handoff | No | No | No | `-` |
| `zed` (zed) | `discovery-only` | `cli-custom` | No | handoff | No | No | No | `-` |
| `minimax-mmx` (minimax-mmx) | `discovery-only` | `cli-custom` | No | handoff | No | No | No | `-` |

## Verification Boundary

- **Tier 1 (`first-class`)**: `claude-code`, `codex`, and `opencode` are end-to-end verified in CI/local tests with real subprocess protocol drivers (stream-json, exec-jsonl, run-json/ACP, `--resume`/`exec resume`/`--session`, cancellation, and permission flags).
- **Tier 2 (`supported`)**: Command-line & ACP drivers are contract-tested; live vendor behavior depends on local CLI installation and provider credentials.
- **Registry (`registry-only`)**: ACP Registry entries have curated distribution metadata and can be launched through the generic ACP runtime, but their local initialize/session/permission capabilities are not yet marked verified.
- **Tier 3 (`discovery-only`)**: IDE/utility entries support workspace detection, rule injection, and clipboard/manual Markdown handoff.
