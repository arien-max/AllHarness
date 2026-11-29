# Security — local release candidate

## Trust boundary

Run AgentMux on `127.0.0.1` as your regular user in an explicitly selected,
trusted workspace. It is a local coordination tool, not a sandbox or a
multi-tenant service. The operator can coordinate or invoke local tools with
that user's permissions; a file scope or a Git worktree is not an OS security
boundary. Loopback limits network access, not access by other local software.
Keep the state directory outside the workspace and accessible only to your
account. Treat board data, logs, evidence, and `admin-token` as private.

Use the unlock form for browser access. Keep credentials out of URLs (including
query strings), command lines, logs, chat, and screenshots. For an existing
FlowOps integration, configure `FLOWOPS_MAINT_KEY` explicitly rather than
falling back to any old default. `FLOWOPS_BOARD_VIEW_KEY` is optional and grants
read-only access; give it a different secret. Read-only access can still expose
private task metadata, so do not share it publicly.

## Secret-bearing local files

`admin-token`, `.flowops/gateway-token`, and `openai_providers.json` are local
secret-bearing files. Provider API keys in `openai_providers.json` are stored as
plaintext so configured local tools can use them; the board masks them in API/UI
responses but the file itself must be protected. New state and `.flowops`
directories are created user-only where the platform supports POSIX permissions.
Windows depends on the user-profile ACL; verify that ACL and do not move these
files into shared or synchronized folders. Existing directories are never
chmodded automatically. On POSIX, reusing a state directory accessible by group
or other users fails closed with a clear error; choose a new private directory
or tighten ownership/permissions yourself before starting.

If any of these files may have been exposed, rotate the affected maintenance,
project, viewer, and provider keys, update authorized local clients, and remove
the old state copies securely. Never read or copy a real production state file
for a demo or bug report.

Do not forward `/_board` or any of its subpaths through an edge proxy, expose
the listener to a LAN or the internet, or rely on forwarded client headers to
grant local privileges. Remote hosting, tunnels, and Docker are outside the
default local setup. Do not load production credentials, configurations, or
state into a demo.

## Report privately

Tell the local project owner or the maintainer who provided your checkout using
an already established private channel. Do not open a public issue or post it in
shared channels. If you do not have a private channel, keep the report local
and ask the person who provided the checkout to connect you with the owner.

Include the version or revision, affected OS and Python version, expected and
observed behavior, and the smallest safe reproduction in a disposable
workspace. Redact credentials, paths that identify users, and real board
records. Do not attach a state directory, Git history, or production exports.
If a credential may have leaked, stop the affected local instance, notify the
owner, and coordinate rotation and client updates before restarting it.
