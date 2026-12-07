# Security policy

AllHarness is a **local coordination tool**, not a sandbox, not a multi-tenant service, and not an audit system. Keep this boundary visible in code, documentation, demos, and UI copy.

## Trust boundary

Run AllHarness on `127.0.0.1` as your regular user in an explicitly selected, trusted workspace. The daemon can run local verification commands with that user's permissions. A file scope, task claim, or Git worktree is a collaboration primitive, not an OS security boundary. Cooperating clients are rejected or queued at the coordination layer; a non-cooperating local process can still write files directly. Loopback reduces network exposure but does not protect against other software already running as the same user.

Keep the state directory outside the workspace and private to your account. Treat board data, logs, evidence, `runtime.json`, `admin-token`, project tokens, MCP tokens, and provider configuration as private.

## Credentials and local files

`admin-token`, `evidence-chain-key`, project token files, `.allharness/gateway-token`, and provider configuration are secret-bearing local files. New private state directories are created user-only (`0700` / `0600`) where the platform supports POSIX permissions. Windows 11 relies on the user-profile NTFS ACL; do not move state into shared or cloud-synchronized folders. Existing directories are never chmodded automatically.

Use distinct operator, viewer, project, and MCP credentials. Read-only access can still expose task metadata. Do not place credentials in URLs, shell history, logs, screenshots, issues, or examples. If a credential or state file may have been exposed, rotate affected tokens and remove stale copies securely.

Canonical installs use `ALLHARNESS_KEY` / `ALLHARNESS_VIEW_KEY` (stored automatically in `admin-token` inside the private per-workspace state directory).

## Network exposure

Do not forward `/_board` or any subpath through an edge proxy, expose the listener to a LAN or the internet, or trust forwarded client headers to grant local privileges. Remote hosting, tunnels, Docker, and multi-user operation are outside the default threat model.

## Evidence ledger boundary

Verification records are hash-linked and HMAC-signed with `evidence-chain-key` in the private state directory. A committed head/count anchor is stored beside the rows so partial row deletion is detectable while that metadata survives; complete destruction of the state directory cannot be proven by a self-contained local ledger. `GET /_board/api/v1/evidence/verify` can detect accidental corruption, deletion, reordering, or casual editing of local SQLite rows. This is **tamper evidence**, not audit-grade non-repudiation: anyone who can write both the database and key can recompute a plausible chain. Stronger audit use requires external anchoring and separated key custody.

`gateway_verified` means the local daemon executed the command as the operator's user; it does not mean the command was sandboxed. `self_reported` means only that a caller reported the outcome. Both labels must remain visible in API, MCP, CLI, and UI output.

## Reporting a vulnerability

Do not open a public issue with exploit details, credentials, private paths, production state, or unredacted board evidence. Use the maintainer-designated private vulnerability channel for the repository from which you obtained AllHarness. If you do not have that channel, keep the report local and ask the maintainer through an existing non-public contact path.

Include the version or revision, OS, Python version, expected/observed behavior, and the smallest safe reproduction in a disposable workspace. Redact credentials, user-identifying paths, and board records. Never attach a state directory, Git history, production exports, or real tokens.
