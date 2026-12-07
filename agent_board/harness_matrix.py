"""First-class Harness Capability Matrix & bounded version probing for AllHarness."""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from typing import Any

from . import circuit_breaker, env_compat

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_VERSION_CACHE: dict[str, tuple[float, str]] = {}
_VERSION_LOCK = threading.Lock()
_VERSION_TTL_SEC = 300.0

FIRST_CLASS_IDS = ("claude-code", "codex", "opencode")

MATRIX_SPECS: dict[str, dict[str, Any]] = {
    "claude-code": {
        "tier": "first-class",
        "label": "Claude Code",
        "protocol": "cli-stream-json",
        "existingSessionAttach": {
            "supported": True,
            "mechanism": "--resume <session_id> + ~/.claude/projects native discovery",
        },
        "delegate": {
            "supported": True,
            "modes": ["handoff", "exec", "chat"],
        },
        "cancel": {
            "supported": True,
            "mechanism": "process-terminate",
        },
        "permissionApproval": {
            "supported": True,
            "mechanism": "cli-permission-mode",
            "modes": ["plan", "manual", "acceptEdits", "dontAsk", "auto", "bypassPermissions"],
        },
        "resume": {
            "supported": True,
            "crossRestart": True,
            "nativeSessionPersistence": True,
        },
        "minVerifiedVersion": "1.0.0",
        "versionArgs": ["--version"],
        "verificationScope": "fake-cli-e2e + stream-json/resume contract",
    },
    "codex": {
        "tier": "first-class",
        "label": "Codex / ChatGPT",
        "protocol": "cli-exec-jsonl",
        "existingSessionAttach": {
            "supported": True,
            "mechanism": "exec resume <thread_id> + ~/.codex/sessions native discovery",
        },
        "delegate": {
            "supported": True,
            "modes": ["handoff", "exec", "chat"],
        },
        "cancel": {
            "supported": True,
            "mechanism": "process-terminate",
        },
        "permissionApproval": {
            "supported": True,
            "mechanism": "cli-sandbox-mode",
            "modes": ["read-only", "workspace-write", "approve-for-me", "danger-full-access", "bypass"],
        },
        "resume": {
            "supported": True,
            "crossRestart": True,
            "nativeSessionPersistence": True,
        },
        "minVerifiedVersion": "0.20.0",
        "versionArgs": ["--version"],
        "verificationScope": "fake-cli-e2e + exec-jsonl/resume contract",
    },
    "opencode": {
        "tier": "first-class",
        "label": "OpenCode",
        "protocol": "acp+cli-json",
        "existingSessionAttach": {
            "supported": True,
            "mechanism": "--session <session_id> + ACP persistent session + native discovery",
        },
        "delegate": {
            "supported": True,
            "modes": ["handoff", "exec", "chat", "acp"],
        },
        "cancel": {
            "supported": True,
            "mechanism": "acp-session-cancel + process-terminate",
        },
        "permissionApproval": {
            "supported": True,
            "mechanism": "acp-inline-approval + plan/auto",
            "modes": ["plan", "auto"],
        },
        "resume": {
            "supported": True,
            "crossRestart": True,
            "nativeSessionPersistence": True,
        },
        "minVerifiedVersion": "0.1.0",
        "versionArgs": ["--version"],
        "verificationScope": "fake-cli-e2e + acp-handshake + run-json/session contract",
    },
    "devin": {
        "tier": "supported",
        "label": "Devin CLI",
        "protocol": "acp+cli-exec",
        "existingSessionAttach": {"supported": True, "mechanism": "ACP persistent session + local session discovery"},
        "delegate": {"supported": True, "modes": ["handoff", "exec", "chat", "acp"]},
        "cancel": {"supported": True, "mechanism": "acp-session-cancel + process-terminate"},
        "permissionApproval": {"supported": True, "mechanism": "acp-inline-approval"},
        "resume": {"supported": True, "crossRestart": True, "nativeSessionPersistence": True},
        "minVerifiedVersion": "",
        "versionArgs": ["--version"],
        "verificationScope": "acp-fake-agent contract",
    },
    "gemini-cli": {
        "tier": "supported",
        "label": "Gemini CLI",
        "protocol": "cli-stream-json",
        "existingSessionAttach": {"supported": True, "mechanism": "--resume <session_id>"},
        "delegate": {"supported": True, "modes": ["handoff", "exec", "chat"]},
        "cancel": {"supported": True, "mechanism": "process-terminate"},
        "permissionApproval": {"supported": True, "mechanism": "cli-approval-mode"},
        "resume": {"supported": True, "crossRestart": True, "nativeSessionPersistence": True},
        "minVerifiedVersion": "",
        "versionArgs": ["--version"],
        "verificationScope": "argv + driver contract",
    },
    "agy": {
        "tier": "supported",
        "label": "Antigravity CLI (agy)",
        "protocol": "cli-stream-json",
        "existingSessionAttach": {"supported": True, "mechanism": "--resume <session_id>"},
        "delegate": {"supported": True, "modes": ["handoff", "exec", "chat"]},
        "cancel": {"supported": True, "mechanism": "process-terminate"},
        "permissionApproval": {"supported": False, "mechanism": "cli-defaults"},
        "resume": {"supported": True, "crossRestart": True, "nativeSessionPersistence": True},
        "minVerifiedVersion": "",
        "versionArgs": ["--version"],
        "verificationScope": "argv + driver contract",
    },
    "aider": {
        "tier": "supported",
        "label": "Aider",
        "protocol": "cli-exec",
        "existingSessionAttach": {"supported": False, "mechanism": "stateless-turn"},
        "delegate": {"supported": True, "modes": ["handoff", "exec", "chat"]},
        "cancel": {"supported": True, "mechanism": "process-terminate"},
        "permissionApproval": {"supported": False, "mechanism": "cli-flags"},
        "resume": {"supported": False, "crossRestart": False, "nativeSessionPersistence": False},
        "minVerifiedVersion": "",
        "versionArgs": ["--version"],
        "verificationScope": "argv contract",
    },
    "codebuddy": {
        "tier": "supported",
        "label": "CodeBuddy CLI",
        "protocol": "cli-stream-json",
        "existingSessionAttach": {"supported": True, "mechanism": "--resume <session_id>"},
        "delegate": {"supported": True, "modes": ["handoff", "exec", "chat"]},
        "cancel": {"supported": True, "mechanism": "process-terminate"},
        "permissionApproval": {"supported": True, "mechanism": "cli-permission-mode"},
        "resume": {"supported": True, "crossRestart": True, "nativeSessionPersistence": True},
        "minVerifiedVersion": "",
        "versionArgs": ["--version"],
        "verificationScope": "argv + driver contract",
    },
    "deepseek-harness": {
        "tier": "supported",
        "label": "DeepSeek Harness",
        "protocol": "cli-jsonl",
        "existingSessionAttach": {"supported": True, "mechanism": "--session-id <id>"},
        "delegate": {"supported": True, "modes": ["handoff", "exec", "chat"]},
        "cancel": {"supported": True, "mechanism": "process-terminate"},
        "permissionApproval": {"supported": True, "mechanism": "DSH_PERMISSION_MODE sandbox preset", "modes": ["plan", "auto"]},
        "resume": {"supported": True, "crossRestart": True, "nativeSessionPersistence": True},
        "minVerifiedVersion": "",
        "versionArgs": ["--version"],
        "verificationScope": "argv contract",
    },
    "zcode": {
        "tier": "supported",
        "label": "GLM ZCode",
        "protocol": "cli-stream-json",
        "existingSessionAttach": {"supported": True, "mechanism": "--resume <session_id>"},
        "delegate": {"supported": True, "modes": ["handoff", "exec", "chat"]},
        "cancel": {"supported": True, "mechanism": "process-terminate"},
        "permissionApproval": {"supported": False, "mechanism": "cli-defaults"},
        "resume": {"supported": True, "crossRestart": True, "nativeSessionPersistence": True},
        "minVerifiedVersion": "",
        "versionArgs": ["--version"],
        "verificationScope": "argv contract",
    },
    "minimax-code": {
        "tier": "supported",
        "label": "MiniMax Code (mcode)",
        "protocol": "acp+cli-exec",
        "existingSessionAttach": {"supported": True, "mechanism": "--session <session_id> + ACP"},
        "delegate": {"supported": True, "modes": ["handoff", "exec", "chat", "acp"]},
        "cancel": {"supported": True, "mechanism": "acp-session-cancel + process-terminate"},
        "permissionApproval": {"supported": True, "mechanism": "acp-inline-approval"},
        "resume": {"supported": True, "crossRestart": True, "nativeSessionPersistence": True},
        "minVerifiedVersion": "",
        "versionArgs": ["--version"],
        "verificationScope": "argv contract",
    },
    "grok": {
        "tier": "supported",
        "label": "Grok Build",
        "protocol": "acp+cli-stream-json",
        "existingSessionAttach": {"supported": True, "mechanism": "--resume <session_id> + ACP"},
        "delegate": {"supported": True, "modes": ["handoff", "exec", "chat", "acp"]},
        "cancel": {"supported": True, "mechanism": "acp-session-cancel + process-terminate"},
        "permissionApproval": {"supported": True, "mechanism": "acp-inline-approval"},
        "resume": {"supported": True, "crossRestart": True, "nativeSessionPersistence": True},
        "minVerifiedVersion": "",
        "versionArgs": ["--version"],
        "verificationScope": "argv contract",
    },
    "openai-api": {
        "tier": "supported",
        "label": "OpenAI-Compatible API",
        "protocol": "http-sse",
        "existingSessionAttach": {"supported": False, "mechanism": "gateway-transcript"},
        "delegate": {"supported": True, "modes": ["chat", "compress"]},
        "cancel": {"supported": True, "mechanism": "http-stream-cancel"},
        "permissionApproval": {"supported": False, "mechanism": "read-only-chat"},
        "resume": {"supported": True, "crossRestart": True, "nativeSessionPersistence": False},
        "minVerifiedVersion": "",
        "versionArgs": [],
        "verificationScope": "http-stream contract",
    },
}

_DISCOVERY_ONLY_IDS = ("antigravity", "cursor", "windsurf", "trae", "workbuddy", "vscode", "zed", "minimax-mmx")


def parse_semver(text: str) -> tuple[int, int, int] | None:
    match = _SEMVER_RE.search(str(text or ""))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def version_meets(detected: str, minimum: str) -> bool | None:
    if not minimum:
        return None
    det = parse_semver(detected)
    req = parse_semver(minimum)
    if det is None or req is None:
        return None
    return det >= req


def probe_binary_version(resolved_path: str, args: list[str] | None = None, *, force: bool = False) -> str:
    path = str(resolved_path or "").strip()
    if not path:
        return ""
    cmd_args = list(args) if args is not None else ["--version"]
    if not cmd_args:
        return ""
    cache_key = f"{path}|{' '.join(cmd_args)}"
    now = time.monotonic()
    with _VERSION_LOCK:
        cached = _VERSION_CACHE.get(cache_key)
        if not force and cached and (now - cached[0]) < _VERSION_TTL_SEC:
            return cached[1]
    version_text = ""
    try:
        proc = subprocess.run(
            [path, *cmd_args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.0,
            creationflags=_CREATE_NO_WINDOW,
        )
        combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
        for line in combined.splitlines():
            line = line.strip()
            if line:
                parsed = parse_semver(line)
                version_text = ".".join(str(x) for x in parsed) if parsed else line[:64]
                break
    except Exception:
        version_text = ""
    with _VERSION_LOCK:
        if len(_VERSION_CACHE) > 128:
            _VERSION_CACHE.clear()
        _VERSION_CACHE[cache_key] = (now, version_text)
    return version_text


def entry_for(
    harness_id: str,
    *,
    label: str = "",
    kind: str = "",
    resolved_path: str = "",
    available: bool = False,
    probe_version: bool = False,
    acp_registry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    hid = str(harness_id or "").strip().lower()
    spec = MATRIX_SPECS.get(hid)
    if spec is None and acp_registry:
        return {
            "id": hid,
            "label": label or str(acp_registry.get("name") or hid),
            "tier": "registry-only",
            "protocol": "acp-registry",
            "existingSessionAttach": {"supported": False, "mechanism": "unknown-until-acp-initialize"},
            "delegate": {"supported": True, "modes": ["handoff", "chat", "acp"]},
            "cancel": {"supported": True, "mechanism": "acp-session-cancel-or-process-terminate"},
            "permissionApproval": {"supported": False, "mechanism": "unknown-until-acp-initialize"},
            "resume": {"supported": False, "crossRestart": False, "nativeSessionPersistence": False},
            "minVerifiedVersion": "",
            "detectedVersion": str(acp_registry.get("version") or ""),
            "meetsMinVersion": None,
            "available": bool(available),
            "verificationScope": "acp-registry metadata; local handshake not yet verified",
            "acpRegistry": dict(acp_registry),
        }
    if spec is None:
        tier = "discovery-only" if hid in _DISCOVERY_ONLY_IDS or kind == "ide" else "supported"
        return {
            "id": hid,
            "label": label or hid,
            "tier": tier,
            "protocol": "ide-handoff" if kind == "ide" else "cli-custom",
            "existingSessionAttach": {"supported": False, "mechanism": "clipboard-or-native-discovery"},
            "delegate": {"supported": kind != "ide", "modes": ["handoff"]},
            "cancel": {"supported": False, "mechanism": "manual"},
            "permissionApproval": {"supported": False, "mechanism": "host-ide"},
            "resume": {"supported": False, "crossRestart": False, "nativeSessionPersistence": False},
            "minVerifiedVersion": "",
            "detectedVersion": "",
            "meetsMinVersion": None,
            "available": bool(available),
            "verificationScope": "discovery-only" if tier == "discovery-only" else "custom",
        }

    detected_ver = ""
    if probe_version and resolved_path and spec.get("versionArgs"):
        detected_ver = probe_binary_version(resolved_path, spec["versionArgs"])
    min_ver = str(spec.get("minVerifiedVersion") or "")
    return {
        "id": hid,
        "label": label or spec["label"],
        "tier": spec["tier"],
        "protocol": spec["protocol"],
        "existingSessionAttach": dict(spec["existingSessionAttach"]),
        "delegate": dict(spec["delegate"]),
        "cancel": dict(spec["cancel"]),
        "permissionApproval": dict(spec["permissionApproval"]),
        "resume": dict(spec["resume"]),
        "minVerifiedVersion": min_ver,
        "detectedVersion": detected_ver,
        "meetsMinVersion": version_meets(detected_ver, min_ver),
        "available": bool(available),
        "verificationScope": spec.get("verificationScope", ""),
    }


def build_capability_matrix(
    harnesses_items: list[dict[str, Any]] | None = None,
    *,
    probe_versions: bool = False,
) -> dict[str, Any]:
    by_id = {str(item.get("id") or "").lower(): item for item in (harnesses_items or []) if item.get("id")}
    ordered_ids: list[str] = list(FIRST_CLASS_IDS)
    for hid in MATRIX_SPECS:
        if hid not in ordered_ids:
            ordered_ids.append(hid)
    for hid in _DISCOVERY_ONLY_IDS:
        if hid not in ordered_ids:
            ordered_ids.append(hid)
    for hid in by_id:
        if hid not in ordered_ids:
            ordered_ids.append(hid)

    rows: list[dict[str, Any]] = []
    tiers = {"firstClass": [], "supported": [], "registryOnly": [], "discoveryOnly": []}
    for hid in ordered_ids:
        item = by_id.get(hid) or {}
        row = entry_for(
            hid,
            label=str(item.get("label") or ""),
            kind=str(item.get("kind") or ""),
            resolved_path=str(item.get("resolvedPath") or ""),
            available=bool(item.get("available")),
            probe_version=probe_versions,
            acp_registry=item.get("acpRegistry") or None,
        )
        rows.append(row)
        if row["tier"] == "first-class":
            tiers["firstClass"].append(hid)
        elif row["tier"] == "supported":
            tiers["supported"].append(hid)
        elif row["tier"] == "registry-only":
            tiers["registryOnly"].append(hid)
        else:
            tiers["discoveryOnly"].append(hid)

    return {
        "ok": True,
        "version": env_compat.VERSION,
        "tiers": tiers,
        "items": rows,
    }


def equivalent_harnesses(
    harness_id: str,
    available_ids: list[str] | set[str] | None = None,
) -> list[str]:
    """Return capability-equivalent fallback harnesses ordered by verification tier."""
    cur = str(harness_id or "").strip().lower()
    pool = (
        {str(x).strip().lower() for x in available_ids if str(x).strip()}
        if available_ids is not None
        else set(MATRIX_SPECS.keys())
    )
    pool.discard(cur)
    ordered: list[str] = []
    remaining = set(pool)
    while remaining:
        cand = circuit_breaker.select_fallback_harness(cur, remaining)
        if not cand:
            break
        ordered.append(cand)
        remaining.discard(cand)
    return ordered


def render_capability_matrix_md(matrix: dict[str, Any] | None = None) -> str:
    data = matrix or build_capability_matrix()
    lines = [
        "# AllHarness Harness Capability Matrix",
        "",
        "AllHarness separates **discovery** (detecting an installed tool), **launch** (spawning a turn), and **first-class collaboration** (existing-session attach, delegation, cancellation, permission approval, and cross-restart resume).",
        "",
        "| Harness | Tier | Protocol | Existing Session Attach | Delegate | Cancel | Permission Approval | Cross-Restart Resume | Min Verified Version |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in data.get("items") or []:
        attach = "Yes" if item["existingSessionAttach"]["supported"] else "No"
        delegate = ", ".join(item["delegate"].get("modes") or []) or "No"
        cancel = item["cancel"]["mechanism"] if item["cancel"]["supported"] else "No"
        perm = item["permissionApproval"]["mechanism"] if item["permissionApproval"]["supported"] else "No"
        resume = "Yes" if item["resume"]["crossRestart"] else "No"
        min_v = item.get("minVerifiedVersion") or "-"
        lines.append(
            f"| `{item['id']}` ({item['label']}) | `{item['tier']}` | `{item['protocol']}` | {attach} | {delegate} | {cancel} | {perm} | {resume} | `{min_v}` |"
        )
    lines.extend([
        "",
        "## Verification Boundary",
        "",
        "- **Tier 1 (`first-class`)**: `claude-code`, `codex`, and `opencode` are end-to-end verified in CI/local tests with real subprocess protocol drivers (stream-json, exec-jsonl, run-json/ACP, `--resume`/`exec resume`/`--session`, cancellation, and permission flags).",
        "- **Tier 2 (`supported`)**: Command-line & ACP drivers are contract-tested; live vendor behavior depends on local CLI installation and provider credentials.",
        "- **Registry (`registry-only`)**: ACP Registry entries have curated distribution metadata and can be launched through the generic ACP runtime, but their local initialize/session/permission capabilities are not yet marked verified.",
        "- **Tier 3 (`discovery-only`)**: IDE/utility entries support workspace detection, rule injection, and clipboard/manual Markdown handoff.",
    ])
    return "\n".join(lines) + "\n"
