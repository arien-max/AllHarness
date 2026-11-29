# Contributing to the local candidate

Coordinate with the local owner or lead through the team's existing private
workflow. Read the [Code of Conduct](CODE_OF_CONDUCT.md); use
[SECURITY.md](SECURITY.md) for sensitive findings.

1. Claim a concrete path scope on the board before editing. Record the task,
   assigned files, intended validation, and base revision.
2. Work in a dedicated Git worktree from that base. Avoid changing another
   lane's files, importing their unfinished work, or building from a dirty
   shared checkout.
3. Hand off only a scoped, reviewable patch, its base revision, the changed
   paths, exact check commands and actual results, and any gaps. Distinguish
   what you ran from what you inferred. Let the lead review and integrate it.

## Build and check without publishing

From the root of the integrated checkout, use Bash (including Git Bash on
Windows), a Python 3.11+ development environment, and Node.js 22 for the
cockpit JavaScript checks. Use a clean worktree so old artifacts do not affect
the results:

```bash
python -m pip install pytest build twine
python -m pytest -q tools/tests/test_agent_board_*.py
python tools/agent_board/cockpit_selftest.py
python -m build tools/agent_board
python -m twine check tools/agent_board/dist/*
```

The build creates a source archive and wheel under `tools/agent_board/dist/`.
Inspect their file lists and verify that the cockpit and served brand assets
are present and that no config or state slipped in. `twine check` validates
distribution metadata; it does not upload or prove the installed service
works. Confirm install and startup separately on a disposable workspace with
fresh private state after integration. Keep artifacts local.

## Rights and release scope

Do not publicly redistribute the source, wheel, archive, or brand assets.
Before any external release, the owner must verify the provenance and rights
for included code, artwork, and third-party material; confirm contributor
permissions, required notices, and any license obligations; and explicitly
approve the release scope and license. Any later approved export must be a
reviewed snapshot, not an export of Git history or `.git`. Never export
production configs or state, secrets, private logs, or unredacted task evidence.
