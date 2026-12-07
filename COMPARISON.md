# Honest comparison — AllHarness v0.2

Scope note: this comparison is based on the projects' public positioning and README/documentation reviewed on 2026-11-29. It is not a benchmark and does not claim feature parity matrix completeness. Adjacent projects are moving quickly.

AllHarness should not try to be “the big cockpit that does everything”. Its defensible niche is narrower: **a local, zero-runtime-dependency coordination protocol for heterogeneous coding harnesses, with explicit scope/lock/handoff semantics, evidence provenance, recovery, and Windows-friendly operation**.

| Project | What it appears to optimize for | Where it is strong | How AllHarness should be different |
|---|---|---|---|
| [Kith](https://github.com/connorhriley/kith) | Local coordination for parallel coding agents | Closest overlap: scoped claims, isolated Git worktrees, shared-resource mutexes, verified integration, MCP and editor hooks | Do not claim invention of scoped coordination. Differentiate on zero-Python-runtime dependency, explicit handoff evidence/provenance, restart/fencing recovery, and a small embeddable daemon+CLI+MCP contract rather than editor/hook installation breadth. |
| [aghub](https://github.com/AkaraChen/aghub) | Unified configuration management for many AI coding assistants | Configuration distribution, MCP management, portable skills, broad assistant coverage, polished desktop/CLI ecosystem | aghub is primarily a configuration/control hub. AllHarness should not compete on managing 20+ agent config formats; it should focus on live collaboration semantics: who owns this scope, who is queued, what evidence came with the handoff, and what can be resumed after a crash. |
| [Orbit](https://github.com/constellation-works/orbit) | Local-first runtime for durable agent tasks | Durable queue, sandboxed worktrees, locks, gated delivery pipeline, audit records, approval workflow | Orbit is closer to a governed execution/delivery runtime. AllHarness should stay lighter: coordination primitives that existing agents can adopt without moving their whole workflow into a task execution platform. If users need end-to-end gated delivery, Orbit may be the better tool. |
| [Orchestrator](https://github.com/OrchestratorInc/agent-orchestrator) | Fleet-scale agent orchestration | Orchestrator agent plans work, spawns workers in isolated worktrees, routes CI/review/merge feedback, supports many agents and desktop/mobile surfaces | Orchestrator is a much larger operational cockpit. AllHarness should explicitly not compete on fleet management, PR lifecycle ownership, or mobile/desktop breadth. Its value is the narrow local protocol and evidence handoff layer that can be embedded or run beside existing tools. |
| [enowX](https://github.com/enowdev/enowx) | Native desktop app for running many agents locally or on user servers | Parallel sessions, worktrees, remote hosts, model routing, comparison fan-out, native lightweight app, GOD of Agents control session | enowX is a rich operator surface and remote-host orchestrator. AllHarness should not imitate that surface. The cockpit must remain optional; the core is the daemon/CLI/MCP collaboration contract plus verifiable handoff/recovery evidence. |
| [Codex App](https://openai.com/codex/) | Desktop multi-thread coding agent with per-thread worktrees | Local ↔ Worktree thread handoff, `.codex/setup.sh` local env bootstrap, rolling retention cap (15), session snapshots on archive | Codex App is a single-vendor desktop UI where users pick Local vs Worktree per thread. AllHarness coordinates heterogeneous harnesses via an adaptive scoring engine (`readonly`/`direct`/`worktree`/`serialize`), proactive conflict radar, speculative pre-merge verification, and zero-token deterministic union/regenerate integration (see [WORKTREES.md](WORKTREES.md)). |

## Positioning rule

Say this:

> AllHarness is a small local collaboration protocol and control plane for heterogeneous coding agents: scope claims, lock queueing, evidence-backed handoff, execution recovery, and a tamper-evident verification ledger.

Do not say this:

> AllHarness is a complete agent operating system, fleet manager, sandbox, audit system, or replacement for CI/Git review.

## Current maturity honesty

- The narrow core exists in source and has protocol/unit tests.
- The cockpit is optional and should not block v0.2.
- Public release is not ready until CI is green, package metadata is consistent, and the dogfooding ledger remains reproducible.
- Evidence is tamper-evident, not audit-grade; see [SECURITY.md](SECURITY.md).
