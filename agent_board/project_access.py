"""Project-token read authorization and response minimization helpers.

Project tokens are collaboration credentials, not operator credentials. The
centralized allowlist here is deliberately small: anything not needed by
allharness/MCP project collaboration stays operator/viewer-only. Keeping the
matrix in one module avoids the legacy/v1 route drift that previously let
unversioned endpoints bypass stricter v1 checks.
"""
from __future__ import annotations

# GET/HEAD routes a project token may use. Write permissions remain in
# api._PROJECT_WRITE_ROUTES because they need payload/task-ownership checks.
PROJECT_READ_ROUTES = frozenset({
    "/_board/api/session",
    "/_board/api/brief",
    "/_board/api/board",
    "/_board/api/tasks",
    "/_board/api/task",
    "/_board/api/locks",
    "/_board/api/harnesses/matrix",
    "/_board/api/recovery",
    "/_board/api/tasks/verifications",
    "/_board/api/tasks/workflow",
    "/_board/api/evidence/verify",
    "/_board/api/projects/join",
    "/_board/api/skills/detail",
    "/_board/api/mcp-errors",
    "/_board/api/shared/context",
    "/_board/api/context/pack",
    "/_board/api/kb/brief",
    "/_board/api/kb/search",
    "/_board/api/kb/entry",
    "/_board/api/kb/health",
    "/_board/api/kb/autonomy",
    "/_board/api/kb/graph",
    "/_board/api/kb/wiki/tree",
    "/_board/api/kb/wiki/note",
    "/_board/api/traces",
    "/_board/api/traces/detail",
    "/_board/api/traces/guide",
    "/_board/api/notices",
    "/_board/api/liveness",
})


def read_allowed(route: str) -> bool:
    return str(route or "") in PROJECT_READ_ROUTES


def project_task_owned(board, task_id, project: str) -> bool:
    """Fail closed when task ownership cannot be established."""
    try:
        return board.storage.task_project(task_id) == str(project or "")
    except Exception:
        return False


def minimized_harness_matrix(data: dict) -> dict:
    """Capability matrix is safe collaboration metadata; never add host paths.

    entry_for() already omits resolvedPath, but this extra whitelist protects
    the project-facing contract if the matrix builder grows operational fields
    later. Probe versions stay operator-only and are not requested here.
    """
    out = dict(data or {})
    rows = []
    for row in out.get("items") or []:
        if not isinstance(row, dict):
            continue
        rows.append({key: row.get(key) for key in (
            "id", "label", "tier", "protocol", "existingSessionAttach", "delegate",
            "cancel", "permissionApproval", "resume", "minVerifiedVersion",
            "meetsMinVersion", "available", "verificationScope",
        ) if key in row})
    out["items"] = rows
    out.pop("detectedVersion", None)
    return out


def minimized_shared_context(data: dict, project: str) -> dict:
    """Remove host/operator-only details while preserving invocation metadata."""
    out = dict(data or {})
    proj = dict(out.get("project") or {})
    # A project credential proves membership in this project, but it does not
    # need injection bookkeeping or token-state metadata to collaborate.
    proj.pop("injection", None)
    proj.pop("hasToken", None)
    proj.pop("meta", None)
    out["project"] = proj
    out["projectKey"] = str(project or proj.get("key") or "")
    return out
