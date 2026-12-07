## Summary

- **What problem does this solve?**
- **Which layer is touched?** (`core` protocol / `cockpit` UI / optional extension / OS packaging)

## Guardrail Checklist

- [ ] **Zero third-party runtime dependencies preserved** (`pyproject.toml` `dependencies = []`, Python 3.11+ standard library only)
- [ ] **Cross-platform parity checked** (Linux, Windows 11 PowerShell/Terminal, macOS — no POSIX-only `fcntl`/`tmux` assumptions without `os.name == "nt"` equivalents)
- [ ] **Cleanroom strict gate passes**: `python -m agent_board.cli export-oss --profile full --strict` and `--profile core --strict` (`violationCount == 0`)
- [ ] **7-stage multi-agent relay smoke passes**: `python -m agent_board.cli demo`
- [ ] **No private tokens, local runtime paths, or unredacted board state included**
