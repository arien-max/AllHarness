# AllHarness dogfooding evidence

Evidence level: **logs / local telemetry**. These are real coordination events observed while this repository was developed by multiple agents; they are not the synthetic `allharness demo` relay. Privacy note: file scopes, task text, and repo-private details are intentionally omitted.

Collection window: events retained in local board telemetry through 2026-11-29. Counts below were derived from the structured SQLite board event log (the same source queried by `allharness metrics`).

## Summary

- Real board claims analyzed: at least 148 in the most recent metrics window; 400 board events were inspectable in the detailed event window.
- Real conflict outcomes: 12 `blocked` scope-claim conflicts plus 1 explicit `queued` conflict.
- Real disconnect/expiry handling: 26 `reap` events in the detailed window, including 5 consecutive stale `devin-main` tasks recovered on 2026-11-29 and 1 stale `agy-pkg-release` task recovered later that evening.
- Real takeovers: 9 `take` events, of which 3 are clearly cross-harness Codex → Devin takeovers.
- Harness/client families present in the real event stream: Devin, Codex, Antigravity/`agy`, and gateway/operator actions.

## Concrete cross-harness takeovers

| Time (local) | Evidence | From | To | Result |
|---|---|---|---|---|
| 2026-11-27 12:32:01 | task #273 → takeover task #279 | `codex-board-client-handoff` | `devin-agentboard-tags` | takeover recorded |
| 2026-11-27 12:32:13 | task #274 → takeover task #280 | `codex-board-client-handoff` | `devin-agentboard-tags` | takeover recorded |
| 2026-11-27 12:32:20 | task #275 → takeover task #281 | `codex-board-client-handoff` | `devin-agentboard-tags` | takeover recorded |

## Concrete conflict queue / collision evidence

| Time (local) | Agent | Outcome | Notes |
|---|---|---|---|
| 2026-11-26 10:27:09 | `devin-main` | blocked | same-file write conflict, 4 scope entries |
| 2026-11-27 12:01:52 | `devin-ui` | blocked | same-file write conflict, 3 scope entries |
| 2026-11-27 12:18:15 | `devin-context-handoff` | blocked | same-file write conflict, 2 scope entries |
| 2026-11-27 12:25:44 | `devin-context-handoff` | queued | same-file conflict automatically queued as task #277 |
| 2026-11-27 17:11:31 | `agy-topology` | blocked | same-file write conflict, 2 scope entries |
| 2026-11-27 17:13:41 | `antigravity-brave-lynx` | blocked | same-file write conflict, 3 scope entries |
| 2026-11-27 18:33:05 | `antigravity-swift-auk` | blocked | same-file write conflict, 13 scope entries |
| 2026-11-27 18:35:16 | `devin-main` | blocked | same-file write conflict, 5 scope entries |
| 2026-11-29 17:44:03 | `agy-mcp` | blocked | same-file write conflict, 10 scope entries |
| 2026-11-29 17:45:55 | `devin-harness-center` | blocked | same-file write conflict, 7 scope entries |
| 2026-11-29 17:54:05 | `devin-main` | blocked | same-file write conflict, 8 scope entries |
| 2026-11-29 18:02:35 | `devin-harness-center` | blocked | same-file write conflict, 1 scope entry |
| 2026-11-29 21:42:13 | `antigravity-tidy-moth` | blocked | same-file write conflict, 5 scope entries |

## Concrete disconnect / stale-owner recovery evidence

| Time (local) | Agent owner | Task | Outcome |
|---|---|---:|---|
| 2026-11-29 22:29:01 | `devin-main` | #422 | stale/no-heartbeat owner automatically recovered |
| 2026-11-29 22:58:01 | `devin-main` | #423 | lease expired and automatically recovered |
| 2026-11-29 23:00:22 | `devin-main` | #424 | lease expired and automatically recovered |
| 2026-11-29 23:07:42 | `devin-main` | #425 | lease expired and automatically recovered |
| 2026-11-29 23:10:52 | `devin-main` | #426 | lease expired and automatically recovered |
| 2026-11-29 23:46:01 | `agy-pkg-release` | #431 | stale/no-heartbeat owner automatically recovered |

## Reproduction / audit procedure

Do not copy production state into the repository. To refresh this file, run read-only aggregation from the repository root and paste only aggregated/redacted rows:

```bash
allharness metrics --json
```
