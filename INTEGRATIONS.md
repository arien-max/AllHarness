# Using AllHarness with Orca & T3 Code (Complementary Stack)

AllHarness does not compete with Electron desktop ADEs (**Orca**) or cross-device control panels (**T3 Code**). Instead, it plugs in underneath them as the **zero-dependency governance, context-packing, and evidence-handoff protocol layer**.

| Layer | Orca / T3 Code handles | AllHarness adds |
| --- | --- | --- |
| **Workspace & UX** | Parallel Git worktrees, Design Mode, WebGL PTYs, mobile companion apps | Optional zero-build cockpit + Windows tray + same-repo advisory/exclusive locks |
| **Context Efficiency** | Raw prompts & terminal streams | `allharness_context_pack` (`<= 2k` tokens) + live scope conflict overlay |
| **Anti-Hallucination Gate** | None (trusts agent output) | `gateway_verified` vs `self_reported` hash-chained ledger + `reviewer != author` gate |
| **Hooks & Recovery** | Per-session controls | Pre-edit / Git pre-commit guardrails + conflict-to-worktree auto-fork + turn snapshots |
| **PR Delivery** | Diff review & PR creation | Evidence-backed PR Markdown with chain head hash & independent review summary |

## 3-Minute Setup

1. **Start the slim core daemon** (zero third-party runtime dependencies):
   ```sh
   allharness serve --workspace . --profile core
   ```

2. **Generate ready-to-use configs** for your orchestrator:
   ```sh
   # For Orca worktrees (MCP + env snippet):
   allharness integrate orca

   # For T3 Code underlying CLIs (Claude Code / Codex hooks + MCP):
   allharness integrate t3code --apply
   ```

3. **Run the complementary loop**:
   - Let **Orca** or **T3 Code** drive your parallel agent sessions.
   - Inside any session, agents call `allharness_context_pack` instead of blind repo-wide grep.
   - Before accepting a branch or opening a PR, enforce a gateway-verified check and cross-model review:
     ```sh
     allharness review <taskId> --to codex-reviewer --verify-cmd "pytest -q"
     allharness pr <taskId> --preview
     ```
