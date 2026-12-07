# Changelog

## Unreleased — Global Open-Source Competitiveness Architecture (P0–P2)

- **Cleanroom & Micro-Kernel Refactor (`project_policy.py`, `cleanroom_export.py`, `api_auth.py`, `chat_runtime_stream.py`, `collaboration_docs.py`)**:
  - Replaced host-specific ports, module names, and deploy script assumptions with layered declarative `.allharness/policy.json` + env resolution and static `scan_host_coupling` checks.
  - Split `api.py`, `chat_runtime.py`, and `collaboration.py` well below the 2,200-line ceiling while keeping 100% symbol compatibility.
  - Added `allharness export-oss` cleanroom packaging pipeline (`core` / `full`).
- **4D Code Graph Context Engine (`context_cochange.py`, `repo_context.py`)**:
  - Added Git historical co-change coupling (`CochangeAnalyzer`), upstream/downstream AST/import blast radius, and indirect `companionConflicts` lock warnings strictly within token budget.
- **Git-Native Cryptographic Provenance (`git_provenance.py`, `pr_bridge.py`)**:
  - Anchors `allharness.provenance.v1` attestations (including `gateway_verified` counts, distinct-reviewer gate, and optional OpenSSH `ssh-keygen -Y sign` + HMAC signatures) into `refs/notes/allharness`, with offline CI gate `allharness verify-pr`.
- **MCP Security Firewall & Credential Broker (`mcp_security.py`, `mcp_auto_adapt.py`)**:
  - Added SQLite-backed SHA-256 Schema Hash Pinning (rug-pull blocking), Tool Poisoning / hidden-Unicode injection scanning, and `CredentialBroker` short-lived virtual tokens (`ahvtok_*`).
- **Worktree Cache Sharing & Pluggable Sandboxes (`worktree_mgr.py`, `sandbox_runner.py`, `evidence_ledger.py`)**:
  - Added zero-copy `node_modules`/`.venv` Junction/symlink sharing (`link_shared_caches`) with safe pre-delete unlinking (`unlink_shared_caches`), plus `local` env-sanitized and `docker`/`podman`/`bwrap` sandbox backends.
- **Bidirectional Open Protocols (`acp_server.py`, `protocol_bridges.py`, `mcp_server.py`)**:
  - Added native ACP v1 stdio server (`allharness acp-serve`), MCP `2025-11-25`+ `roots/list`, async `tasks/*`, `elicitation/create` (`form`/`url`), W3C `traceparent` forwarding, and Linux Foundation A2A Agent Card + JSON-RPC endpoints.
- **OTel GenAI, Cross-Family Routing, Quickstart & MARB (`otel_genai.py`, `quickstart.py`, `marb_benchmark.py`)**:
  - Added zero-dependency OTLP/JSON `gen_ai.*` trace export, cross-family implementer+reviewer recommendation, `allharness doctor` / `allharness quickstart`, and reproducible 4-scenario `MARB-v1` benchmark (`allharness benchmark`).

## 0.4.0 — Autonomous Self-Healing, Zero-Barrier Multi-Agent DAG & 10x Throughput Engine

- **Closed-loop engine self-healing (`auto_heal.py`, `worktree_mgr.py`, `execution_recovery.py`, `agent_mesh.py`, `circuit_breaker.py`, `managed.py`)**:
  - Graded orphan Git worktree GC (`gc_orphan_worktrees`) safely prunes clean idle worktrees while archiving uncommitted diffs into `<state_dir>/orphan-patches/` before cleanup; never touches external user worktrees.
  - Cross-restart execution recovery (`auto_reconcile_on_boot`, `requeue_or_resume_interrupted`) preserves resumable Agent Mesh dispatches (`status='interrupted'`) instead of hard-failing them, re-emits interrupted permission approvals, and enforces monotonic `fenceToken` fencing.
  - Jittered exponential-backoff 3-state circuit breaker (`EngineCircuitBreaker`) with capability-equivalent fallback routing across first-class/supported CLI harnesses and OpenAI-compatible API providers.
  - Managed deploy live-port auto-calibration (`_auto_calibrate_upstream_port`) fixes port drift (e.g. Vite `:5173` vs live backend `:8788`) before healthchecks and synthesizes fallback `autoRollback` recovery on healthcheck timeout.
- **Extreme zero-barrier multi-agent concurrency (`collaboration_exec.py`, `collaboration.py`, `collaboration_store.py`, `worktree_mgr.py`)**:
  - Unified dynamic topological DAG scheduler executes independent `api` and `cli` nodes concurrently with zero inter-kind stage barriers, immediately unlocking downstream dependents as soon as upstream predecessors finish, plus upfront batch CLI permission pre-approval.
  - Multi-lane (`lane`) room concurrency allows independent topics/workflows to run in parallel inside the same Collaboration room without `409 Conflict` blocking.
  - Warm `--no-checkout` Git worktree pool (`warm_worktree_pool` / `acquire_pooled_worktree`) + `git merge-tree --write-tree` non-overlapping hunk 3-way integration (`3way-worktree-patch`) even when uncommitted edits exist on non-overlapping files.
- **10x+ throughput & sub-100ms latency architecture (`repo_context_fts.py`, `context_engine.py`, `storage_perf.py`, `storage.py`, `store.py`, `http_fast.py`, `server.py`)**:
  - Persistent SQLite WAL + FTS5 (`unicode61`) incremental repository index + `os.scandir` cached-stat scanner + Stale-While-Revalidate (SWR) refresh cuts `context_pack` latency on 3,100+ file monorepos from `~15,900 ms` to `< 50 ms` warm / `< 400 ms` cold.
  - Single-transaction incremental dirty-row WAL sync (`sync_state_atomic` merging state + audit event into 1 commit and skipping untouched archived tasks in `O(1)`) + zero-polling `Board.wait` on `_rev_cond` (`600 ms` -> `< 1 ms` lock wakeup).
  - Elastic warm daemon HTTP worker pool (`BoundedDaemonPoolMixin`) with `503 Service Unavailable` + `Retry-After: 1` overload shedding.
- **Open-source upgrade foundation (`schema_migrations.py`, `env_compat.py`, `mcp_fs.py`, `openapi.json`)**:
  - Ordered checksummed SQLite WAL `schema_migrations` (`v1 -> v2`) with automatic online `conn.backup()` snapshot (`board.db.bak-vN`) and opt-in `ALLHARNESS_ALLOW_NEWER_SCHEMA=1` forward compatibility.
  - Unified `ALLHARNESS_*` environment/config layer (`env_compat.py`, `.allharness/` workspace directory, `:8790` default port), `0.4.0` version SSOT, strict cleanroom export pipeline (`allharness export-oss --strict`), cross-platform Linux / Windows 11 / macOS CLI discovery & daemon service installers, and `fullScope` verification in `mcp_fs.py` for `>8` file claims.

## 0.3.0 — Context Packing, Hardened Review Gate, Core Profile & P0-P2 Enhancements

- **Slim `core` profile & extension gating (`extensions.py`, `packaging/build_core_wheel.py`)**: `ALLHARNESS_PROFILE=core` / `--profile core` runs the narrow collaboration core without optional `collaboration`, `kb`, or `research` extensions; removed remaining host defaults in `agent-trace.js` and `mcp_fs.py`; aligned `pyproject.toml` to `0.3.0` and added multi-OS CI + release artifacts.
- **Pre-edit & pre-commit hook guardrails + conflict-to-worktree auto-fork (`hooks.py`, `worktree_api.py`)**: `allharness hook check-edit|pre-commit|templates|install` for Claude Code, Codex, OpenCode, and Git; `claim --fork-worktree` / `POST /_board/api/worktrees/fork-conflict` automatically isolates conflicting edits into a Git worktree.
- **Turn snapshots, collapsible line-level diff review & evidence-backed PR bridge (`turn_snapshots.py`, `pr_bridge.py`, `cockpit/diff-review.js`)**: Non-invasive temporary-index Git tree snapshots with automatic pre-revert backup, line-level diff comments, and `allharness pr` / `gh`/`glab` PR reports carrying `gateway_verified` chain head hashes.
- **Light single-use remote approval channel (`remote_approval.py`, `cockpit/remote-approval.js`)**: Short-lived HMAC-bound single-use approval cards for Feishu, WeCom, Telegram, and Webhooks without exposing remote `operator` authority.
- **Zero-build frontend type-checking & Orca/T3 Code integrations (`cockpit_typecheck.py`, `integrations.py`, `INTEGRATIONS.md`)**: `node --check` + `tsc --noEmit` JSDoc verification and `allharness integrate orca|t3code`.

- **Universal token-budgeted context packer (`repo_context.py`)**: `allharness context`, `GET /_board/api/v1/context/pack`, HTTP MCP `context_pack`, and stdio MCP `allharness_context_pack`. Uses `git ls-files --exclude-standard` for fast `.gitignore`-aware scanning on large monorepos, prioritizes source trees, strictly trims final markdown to `<= budgetTokens`, overlays active Board scope conflicts, and is enabled for project-scoped tokens.
- **Hardened independent-review gate (`evidence_ledger.py` + `allharness review`)**: `accepted` now strictly requires prior `independent_review` (or `rework` with an assigned reviewer), a distinct designated reviewer (`actor != author`), and at least one passing `gateway_verified` check (unless `allowSameReviewer=true`).
- **Tamper-evident partial evidence verification**: `verify_chain(task_id=...)` now validates full hash-chain continuity and head anchoring server-side without leaking other tasks' IDs, detects deleted rows inside or across tasks, reports `empty`, and `allharness review` / `allharness evidence-verify` exit with code `1` on `INVALID`.
- **Windows UTF-8 & MCP auto-discovery hardening**: UTF-8 `reconfigure(errors="replace")` across `cli.py`, `server.py`, and `cockpit_selftest.py`; `allharness mcp-proxy --workspace .` now auto-discovers standalone dynamic ports and connects directly to `/_board/mcp`.
- **Brand & contract alignment**: unified `ALLHARNESS_*` defaults across `cli.py`, `openapi.json`, `README.md`, and `MCP.md`.

## 0.2.0 — AllHarness narrow collaboration core

- Canonical public brand and package name: `allharness`; executable entry points are `allharness`, `allharness-server`, and `allharness-mcp`.
- Per-workspace private state in `~/.allharness/state/<hash>`, `runtime.json` auto-pairing, and per-instance console password. Selected pre-release `SCOPEBATON_*` settings and legacy state directories are read only as migration aliases.
- Local daemon + CLI + MCP contract for advisory claims, exclusive coordination locks, ordered queues, handoff, workflow, recovery, and evidence.
- Execution fencing and idempotency: per-attempt `executionId`/`fenceToken`, HTTP 409 stale-execution fencing, recovery inspection, and SSE replay.
- Evidence provenance: `gateway_verified` subprocess execution is separated from `self_reported` caller claims.
- Tamper-evident evidence ledger: hash-linked rows plus local HMAC signatures, migration/backfill for existing rows, committed head anchoring, concurrent-write hardening, and `GET /_board/api/v1/evidence/verify` / `allharness evidence-verify` / MCP evidence verification tools.
- Three-stage implement → independent-review → rework → accepted workflow with distinct-reviewer enforcement.
- Optional browser cockpit; it is not part of the narrow core release contract.

## 0.1.0 — pre-release local candidate

- Initial standalone cockpit packaging, local HTTP API, and collaboration board prototypes.
