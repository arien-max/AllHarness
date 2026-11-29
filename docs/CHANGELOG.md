# Changelog

## 0.2.0 — ScopeBaton Top-Tier Lightweight Collaboration Gateway

- **Standalone Product & Auto-Pairing (`scopebaton`)**:
  - Added MIT `LICENSE`, updated `pyproject.toml` to `scopebaton` `0.2.0` with `scopebaton`, `scopebaton-server`, `scopebaton-mcp`, and `agentmux` entry points.
  - Added `pairing.py`: per-workspace private state in `~/.scopebaton/state/<hash>`, `runtime.json` + `~/.scopebaton/instances.json` discovery, per-instance random `console-password` on first standalone boot, and zero-env auto-pairing for `cli.py`, `boardq.py`, and `mcp_server.py`.
- **First-Class Harness Capability Matrix (`harness_matrix.py`, `CAPABILITY-MATRIX.md`)**:
  - Tiered capability matrix (`first-class`: `claude-code`, `codex`, `opencode`; `supported`; `discovery-only`) with bounded `--version` probing and `GET /_board/api/v1/harnesses/matrix`.
- **Execution Recovery, Fencing & Resumable SSE (`execution_recovery.py`)**:
  - Per-attempt `executionId` + `fenceToken`, idempotency deduplication, HTTP 409 `STALE_EXECUTION` fencing for late commits, `GET /_board/api/v1/recovery` (`stillRunning` / `resumable` / `needsRequeue`), and SSE `Last-Event-ID` / `sinceRev` replay with `id:` frames.
- **Evidence Provenance Ledger, 3-Stage Workflow & Unified CLI/MCP (`evidence_ledger.py`, `cli.py`, `mcp_server.py`, `demo_relay.py`)**:
  - Separated `gateway_verified` vs `self_reported` verification provenance across API and `git_evidence.py`.
  - Added `implement -> independent_review -> rework -> accepted` workflow with independent-reviewer enforcement.
  - Added `scopebaton_*` MCP tools, unified `scopebaton` CLI, and self-contained `scopebaton demo` 3-harness relay.

## 0.1.0 — local release candidate

- Package the standalone cockpit as `agentmux-local` for Python 3.11+ with an `agentmux` command and no runtime package dependencies.
