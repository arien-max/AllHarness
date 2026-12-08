"""Extracted topology, conflict cluster & cockpit aggregation helpers for Board (keeps store.py well under 2200 lines)."""
from __future__ import annotations

from typing import Any


def build_cockpit_snapshot(board: Any, data: dict[str, Any], iso_fn) -> dict[str, Any]:
    """Assemble full cockpit payload (agents, projects, links, hub stats, capabilities)."""
    from . import gateway_turbo
    rev = int(getattr(board, "revision", 0) or 0)
    has_pending = bool(data.get("tasks") or data.get("queue"))
    if not has_pending:
        # Fallback if caller passed empty data dict; still safe to compute directly
        pass
    cache_key = ("cockpit_snap", id(board), rev, len(data.get("tasks") or ()), len(data.get("queue") or ()))

    def _build() -> dict[str, Any]:
        return _build_cockpit_snapshot_uncached(board, data, iso_fn)

    cached = gateway_turbo.GLOBAL_CACHE.get_or_compute("cockpit", cache_key, _build, ttl=3.0, swr=4.0)
    return dict(cached)


def _build_cockpit_snapshot_uncached(board: Any, data: dict[str, Any], iso_fn) -> dict[str, Any]:
    from . import gateway_turbo
    active = list(data.get("tasks") or [])
    queued = list(data.get("queue") or [])
    agents: dict[str, dict] = {}
    projects: dict[str, dict] = {}

    def agent_bucket(name: str) -> dict:
        return agents.setdefault(name, {
            "name": name, "label": "", "model": "", "harness": "",
            "modelSource": "", "modelEvidence": "", "modelUpdatedAt": "",
            "active": 0, "waiting": 0, "locks": 0, "stale": 0,
            "projects": set(), "modules": set(), "taskIds": [], "scopeCount": 0,
            "lastSeen": None,
        })

    def project_bucket(key: str) -> dict:
        return projects.setdefault(key, {
            "key": key, "label": board.project_label(key), "active": 0, "waiting": 0,
            "locks": 0, "stale": 0, "agents": set(), "modules": set(),
            "taskIds": [], "scopeCount": 0,
        })

    for task in active + queued:
        name = task.get("agent") or "unknown"
        client = task.get("client") or {}
        a = agent_bucket(name)
        a["label"] = a["label"] or client.get("label", "")
        a["model"] = a["model"] or client.get("model", "")
        a["harness"] = a["harness"] or client.get("harness", "")
        for key in ("modelSource", "modelEvidence", "modelUpdatedAt"):
            a[key] = a[key] or client.get(key, "")
        is_active = task.get("status") == "active"
        a["active" if is_active else "waiting"] += 1
        if is_active and task.get("mode") == "exclusive":
            a["locks"] += 1
        if task.get("stale"):
            a["stale"] += 1
        a["taskIds"].append(task.get("id"))
        a["scopeCount"] += int(task.get("scopeCount") or 0)
        project = task.get("project") or board.default_project
        a["projects"].add(project)
        for module in task.get("modules") or []:
            a["modules"].add(module)

        p = project_bucket(project)
        p["active" if is_active else "waiting"] += 1
        if is_active and task.get("mode") == "exclusive":
            p["locks"] += 1
        if task.get("stale"):
            p["stale"] += 1
        p["agents"].add(name)
        p["taskIds"].append(task.get("id"))
        p["scopeCount"] += int(task.get("scopeCount") or 0)
        for module in task.get("modules") or []:
            p["modules"].add(module)

    registry = []
    with board.lock:
        for name, rec in sorted((board.state.get("agents") or {}).items()):
            row = {"name": name, "label": rec.get("label", ""),
                   "model": rec.get("model", ""), "harness": rec.get("harness", ""),
                   "modelSource": rec.get("modelSource", ""),
                   "modelEvidence": rec.get("modelEvidence", ""),
                   "modelUpdatedAt": rec.get("modelUpdatedAt", ""),
                   "tasks": int(rec.get("tasks") or 0), "done": int(rec.get("done") or 0),
                   "lastSeen": iso_fn(rec.get("last_seen"))}
            registry.append(row)
            a = agent_bucket(name)
            a["label"] = row["label"] or a["label"]
            a["model"] = row["model"] or a["model"]
            a["harness"] = row["harness"] or a["harness"]
            for key in ("modelSource", "modelEvidence", "modelUpdatedAt"):
                a[key] = row[key] or a[key]
            a["lastSeen"] = row["lastSeen"]

    def finish_agent(row: dict) -> dict:
        out = dict(row)
        out["projects"] = sorted(out["projects"])
        out["modules"] = sorted(out["modules"])
        out["busy"] = bool(out["active"] or out["waiting"])
        return out

    def finish_project(row: dict) -> dict:
        out = dict(row)
        out["agents"] = sorted(out["agents"])
        out["modules"] = sorted(out["modules"])
        return out

    agent_rows = sorted((finish_agent(a) for a in agents.values()),
                        key=lambda a: (-a["active"], -a["locks"], a["name"]))
    project_rows = sorted((finish_project(p) for p in projects.values()),
                          key=lambda p: (-p["active"], -p["locks"], p["key"]))
    links = [{"agent": a["name"], "project": p, "tasks": a["active"] + a["waiting"],
              "locks": a["locks"], "stale": a["stale"]}
             for a in agent_rows for p in a["projects"]]
    hub_counts = gateway_turbo.fast_hub_counts(board.storage)
    if hub_counts is None:
        hub_counts = {
            "projectsTotal": len(board.storage.list_projects()),
            "skillsTotal": len(board.storage.list_skills()),
            "skillsShared": len(board.storage.list_skills(shared=True)),
            "mcpErrorsTotal": len(board.storage.list_mcp_errors()),
            "mcpErrorsShared": len(board.storage.list_mcp_errors(shared=True)),
        }
    data.update({
        "defaultProject": board.default_project,
        "workspace": str(board.repo_root),
        "directory": registry,
        "agents": agent_rows,
        "projects": project_rows,
        "links": links,
        "revision": board.revision,
        "storage": board.storage.stats(),
        "activeRuns": board.storage.active_runs(),
        "harnesses": board.runner.list_harnesses(),
        "registeredProjects": board.hub.list_projects().get("items") or [],
        "hub": hub_counts,
        "capabilities": {
            "multiProject": True,
            "interactiveClaim": True,
            "takeover": True,
            "deployQueue": True,
            "skillSharing": "ccp+local",
            "sqliteStorage": True,
            "sseEvents": True,
            "harnessSwitch": True,
            "projectRegistry": True,
            "ruleInjection": True,
            "clientSkillSharing": True,
            "mcpErrorSharing": True,
        },
        "model": "agent-board-cockpit/v1",
    })
    return data
