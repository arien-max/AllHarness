# Contributing to AllHarness

AllHarness is an MIT-licensed open-source package (`dependencies = []`, Python 3.11+ standard library only). Contributions should preserve the clean protocol core — local daemon, CLI, MCP/ACP adapters, scope & lock arbitration, tamper-evident `gateway_verified` evidence ledger, cross-harness review gates, and cross-platform compatibility across **Linux, Windows 11, and macOS**. The browser cockpit is an optional visual surface and must never add third-party runtime dependencies.

## Before editing

1. Read [SECURITY.md](SECURITY.md) and [README.md](README.md) first; do not widen the trust or enforcement boundary in docs or code.
2. Claim concrete file scopes in the local coordination board before editing when working in this repository.
3. Keep changes small and compatible with Python 3.11+ standard-library-only runtime dependencies.

## Validation

From the repository root:

```bash
# Zero-dependency checks (pure Python 3.11+ stdlib + Node JS syntax check)
python -m agent_board.cli export-oss --profile full --strict
python -m agent_board.cli export-oss --profile core --strict
python -m agent_board.cli demo
python agent_board/cockpit_selftest.py
python -m unittest discover -s tests -p "test_*.py" -v

# Optional distribution packaging check
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
```

`twine check` validates metadata only; it does not upload or prove a running deployment. Install and start the built wheel in a disposable workspace before release.

## Evidence and security expectations

- Label synthetic demos as synthetic. Do not present them as production dogfooding.
- Distinguish `gateway_verified` subprocess evidence from `self_reported` caller claims.
- The evidence chain is tamper-evident local evidence, not audit-grade proof. Do not claim non-repudiation without external anchoring.
- Scope locks coordinate cooperating clients; they do not stop arbitrary local processes from writing files.
- Never commit private state, tokens, runtime descriptors, logs, production config, or unredacted board evidence.

## Release hygiene

- Do not commit `dist/` outputs, `.allharness/` runtime state, `gateway-token`, `admin-token`, or private telemetry snapshots.
- Include only reviewed source and assets in distributions; never export Git history or production state as part of a release.
- Update [CHANGELOG.md](CHANGELOG.md) and the relevant contract docs with user-visible behavior changes.
