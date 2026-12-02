# Changelog

## 0.3.0 — Context Packing, Hardened Review Gate & Evidence Chain Closure

- **Universal token-budgeted context packer (`repo_context.py`)**: `allharness context`, `GET /_board/api/v1/context/pack`, HTTP MCP `context_pack`, and stdio MCP `allharness_context_pack`. Uses `git ls-files --exclude-standard` for fast `.gitignore`-aware scanning on large monorepos, prioritizes source trees, strictly trims final markdown to `<= budgetTokens`, overlays active Board scope conflicts, and is enabled for project-scoped tokens.
- **Hardened independent-review gate (`evidence_ledger.py` + `allharness review`)**: `accepted` now strictly requires prior `independent_review` (or `rework` with an assigned reviewer), a distinct designated reviewer (`actor != author`), and at least one passing `gateway_verified` check (unless `allowSameReviewer=true`).
- **Tamper-evident partial evidence verification**: `verify_chain(task_id=...)` now validates full hash-chain continuity and head anchoring server-side without leaking other tasks' IDs, detects deleted rows inside or across tasks, reports `empty`, and `allharness review` / `allharness evidence-verify` exit with code `1` on `INVALID`.
- **Windows UTF-8 & MCP auto-discovery hardening**: UTF-8 `reconfigure(errors="replace")` across `cli.py`, `server.py`, and `cockpit_selftest.py`; `allharness mcp-proxy --workspace .` now auto-discovers standalone dynamic ports and connects directly to `/_board/mcp`.
- **Brand & contract alignment**: unified `ALLHARNESS_*` defaults in `boardq.py`, updated `openapi.json`, `README.md`, and `MCP.md`.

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
