"""ACP session configuration matching, intelligence-tier alignment, and process-tree cleanup.

Why a dedicated module:
- Different ACP harnesses expose heterogeneous `configOptions` schemas:
  * Devin: `mode` (`accept-edits/smart/ask/plan/bypass`), `model`, `thought_level` (`low/medium/high/xhigh/max`)
  * OpenCode: `model`, `effort` (`low/high/max/default`), `mode` (`build/plan`)
  * DeepSeek Harness: grouped `model` (JSON array values like `["deepseek-official","deepseek-v4-pro"]`),
    `reasoning_effort` (`off/low/high/max`)
- Centralizing matching + intelligence-preserving fallback keeps `chat_runtime.py`
  concise and under the single-file line budget.
"""
from __future__ import annotations

import json
import os
import subprocess
from typing import Any

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def kill_process_tree(pid: int | None) -> None:
    """Terminate a process and all descendants (critical on Windows for cmd/npx wrappers)."""
    if not pid or int(pid) <= 0:
        return
    p = int(pid)
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(p)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
                timeout=5,
            )
            return
        except Exception:
            pass
    else:
        import signal
        try:
            os.killpg(os.getpgid(p), signal.SIGKILL)
            return
        except (ProcessLookupError, OSError):
            pass
    try:
        os.kill(p, 9)
    except OSError:
        pass


def flatten_config_options(opt: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Flatten both flat `options` and grouped `[{group, options:[...]}]` schemas."""
    out: list[dict[str, Any]] = []
    if not isinstance(opt, dict):
        return out
    for item in opt.get("options") or []:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("options"), list):
            for sub in item.get("options") or []:
                if isinstance(sub, dict) and sub.get("value") is not None:
                    out.append(sub)
        elif item.get("value") is not None:
            out.append(item)
    return out


def _option_category(opt: dict[str, Any]) -> str:
    cat = str(opt.get("category") or "").strip().lower()
    oid = str(opt.get("id") or "").strip().lower()
    if cat in ("mode", "model", "thought_level"):
        return cat
    if oid in ("mode", "permission_mode"):
        return "mode"
    if oid == "model":
        return "model"
    if oid in ("thought_level", "effort", "reasoning_effort", "thinking_level"):
        return "thought_level"
    return cat or oid


def _extract_value_tail(raw_val: str) -> str:
    s = str(raw_val or "").strip()
    if s.startswith("[") and s.endswith("]"):
        try:
            arr = json.loads(s)
            if isinstance(arr, list) and arr:
                return str(arr[-1] or "").strip()
        except Exception:
            pass
    return s


def match_model_option(requested: str, opt: dict[str, Any] | None) -> str:
    """Match a user/configured model name to an ACP model configOption value."""
    req = str(requested or "").strip()
    if not req:
        return ""
    items = flatten_config_options(opt)
    if not items:
        return ""
    req_low = req.lower()
    req_tail = req_low.rsplit("/", 1)[-1]

    # 1. Exact value match
    for item in items:
        val = str(item.get("value") or "")
        if val == req or val.lower() == req_low:
            return val
    # 2. Display name match (case-insensitive)
    for item in items:
        val = str(item.get("value") or "")
        name = str(item.get("name") or "").strip().lower()
        if name and name == req_low:
            return val
    # 3. JSON-encoded tuple/list tail match (e.g. ["deepseek-official","deepseek-v4-pro"])
    for item in items:
        val = str(item.get("value") or "")
        tail = _extract_value_tail(val).lower()
        if tail and (tail == req_low or tail == req_tail):
            return val
    # 4. Provider/model suffix match (e.g. opencode "deepseek/deepseek-v4-pro" vs "deepseek-v4-pro")
    for item in items:
        val = str(item.get("value") or "")
        val_tail = _extract_value_tail(val).lower().rsplit("/", 1)[-1]
        if val_tail and val_tail == req_tail:
            return val
    return ""


def match_effort_option(requested: str, opt: dict[str, Any] | None) -> str:
    """Match requested reasoning effort; upgrade rather than downgrade when exact tier is absent."""
    req = str(requested or "").strip().lower()
    if not req:
        return ""
    items = flatten_config_options(opt)
    values = [str(x.get("value") or "").strip() for x in items if str(x.get("value") or "").strip()]
    if not values:
        return ""
    low_map = {v.lower(): v for v in values}
    if req in low_map:
        return low_map[req]

    # Intelligence-preserving fallback ladders: prefer equal or higher capability.
    ladders: dict[str, tuple[str, ...]] = {
        "max": ("max", "xhigh", "high", "medium", "default"),
        "xhigh": ("xhigh", "max", "high", "medium", "default"),
        "high": ("high", "xhigh", "max", "medium", "default"),
        "medium": ("medium", "high", "default", "low"),
        "low": ("low", "minimal", "off", "default"),
        "minimal": ("minimal", "low", "off", "default"),
        "off": ("off", "minimal", "low"),
        "default": ("default", "medium", "high"),
    }
    for cand in ladders.get(req, (req,)):
        if cand in low_map:
            return low_map[cand]
    return ""


def match_mode_option(requested: str, values: list[str]) -> str:
    """Map FlowOps permissionMode to agent-specific ACP mode values."""
    vals = [str(v).strip() for v in (values or []) if str(v).strip()]
    req = str(requested or "default").strip().lower()
    low_map = {v.lower(): v for v in vals}
    if req in low_map:
        return low_map[req]

    # Standard Devin / multi-mode ACP aliases
    aliases = {
        "default": ("accept-edits", "build", "smart", "code"),
        "auto": ("smart", "build", "accept-edits"),
        "accept-edits": ("accept-edits", "build", "smart"),
        "acceptedits": ("accept-edits", "build", "smart"),
        "smart": ("smart", "build", "accept-edits"),
        "ask": ("ask", "plan"),
        "plan": ("plan", "ask"),
        "read-only": ("plan", "ask"),
        "workspace-write": ("accept-edits", "build", "smart"),
        "dangerous": ("bypass", "build", "accept-edits"),
        "bypass": ("bypass", "build", "accept-edits"),
        "bypasspermissions": ("bypass", "build", "accept-edits"),
        "danger-full-access": ("bypass", "build", "accept-edits"),
        "yolo": ("bypass", "build", "accept-edits"),
        "full-auto": ("bypass", "build", "accept-edits"),
    }
    for cand in aliases.get(req, ()):
        if cand in low_map:
            return low_map[cand]
    return ""


def apply_session_config(
    client: Any,
    sid: str,
    config_options: list[dict[str, Any]] | None,
    modes: dict[str, Any] | None = None,
    *,
    model: str = "",
    effort: str = "",
    permission_mode: str = "",
    default_effort: str = "",
) -> dict[str, Any]:
    """Push mode, model, and thought_level/effort to an active ACP session."""
    latest = list(config_options or [])
    applied: dict[str, Any] = {"configOptions": latest}
    if not client or not sid:
        return applied

    def _find_opt(category: str) -> dict[str, Any] | None:
        for opt in latest:
            if isinstance(opt, dict) and _option_category(opt) == category:
                return opt
        return None

    # 1. Permission / Session Mode
    req_perm = str(permission_mode or "").strip()
    if req_perm and req_perm.lower() != "default":
        mode_opt = _find_opt("mode")
        if mode_opt:
            vals = [str(x.get("value") or "") for x in flatten_config_options(mode_opt)]
            target_mode = match_mode_option(req_perm, vals)
            if target_mode and target_mode != str(mode_opt.get("currentValue") or ""):
                try:
                    res = client.set_config_option(sid, str(mode_opt.get("id") or "mode"), target_mode)
                    if isinstance(res, dict) and res.get("configOptions"):
                        latest = list(res["configOptions"])
                    applied["appliedPermissionMode"] = target_mode
                except Exception:
                    pass
            elif target_mode:
                applied["appliedPermissionMode"] = target_mode
        elif isinstance(modes, dict) and modes.get("availableModes"):
            avail = [str(m.get("id") or "") for m in (modes.get("availableModes") or []) if isinstance(m, dict)]
            target_mode = match_mode_option(req_perm, avail)
            if target_mode and hasattr(client, "set_mode"):
                try:
                    client.set_mode(sid, target_mode)
                    applied["appliedPermissionMode"] = target_mode
                except Exception:
                    pass

    # 2. Model selection
    req_model = str(model or "").strip()
    if req_model:
        model_opt = _find_opt("model")
        if model_opt:
            target_model = match_model_option(req_model, model_opt)
            if target_model and target_model != str(model_opt.get("currentValue") or ""):
                try:
                    res = client.set_config_option(sid, str(model_opt.get("id") or "model"), target_model)
                    if isinstance(res, dict) and res.get("configOptions"):
                        latest = list(res["configOptions"])
                    applied["appliedModel"] = target_model
                except Exception:
                    pass
            elif target_model:
                applied["appliedModel"] = target_model

    # 3. Reasoning / Thought Effort (always honor user effort or configured default)
    req_effort = str(effort or default_effort or "").strip()
    if req_effort:
        eff_opt = _find_opt("thought_level")
        if eff_opt:
            target_eff = match_effort_option(req_effort, eff_opt)
            if target_eff and target_eff != str(eff_opt.get("currentValue") or ""):
                try:
                    res = client.set_config_option(sid, str(eff_opt.get("id") or "thought_level"), target_eff)
                    if isinstance(res, dict) and res.get("configOptions"):
                        latest = list(res["configOptions"])
                    applied["appliedEffort"] = target_eff
                except Exception:
                    pass
            elif target_eff:
                applied["appliedEffort"] = target_eff

    applied["configOptions"] = latest
    return applied
