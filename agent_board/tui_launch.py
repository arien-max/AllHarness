"""TUI Agent preflight workspace trust, draft-prompt seeding & Enter-retry recipes (P0-4).

Inspired by ``stablyai/orca`` (``src/shared/agent-launch/catalog/tui-agent.ts`` &
``tui-agent-config-types.ts``):
- Pre-writes workspace trust entries before PTY spawn so interactive trust
  prompts ("Trust this folder?") never swallow bracketed-paste prompts.
- Prefers race-free ``draftPromptFlag`` / ``draftPromptEnvVar`` seeding over
  blind stdin paste.
- Provides bounded ``enter_retry_budget_ms`` and line-settle heuristics.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import tempfile
from typing import Any


@dataclass(frozen=True)
class TuiLaunchRecipe:
    harness: str
    prompt_injection_mode: str = "argv"  # argv | flag-prompt | flag-interactive | stdin-after-start
    draft_prompt_flag: str = ""
    draft_prompt_env: str = ""
    preflight_trust_kind: str = ""  # claude | codex | ""
    submit_line_settle_ms: int = 80
    enter_retry_delay_ms: int = 250
    enter_retry_budget_ms: int = 1500
    suppress_osc_color_replies: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


TUI_RECIPES: dict[str, TuiLaunchRecipe] = {
    "claude-code": TuiLaunchRecipe(
        harness="claude-code",
        prompt_injection_mode="argv",
        preflight_trust_kind="claude",
        enter_retry_budget_ms=1500,
    ),
    "codex": TuiLaunchRecipe(
        harness="codex",
        prompt_injection_mode="argv",
        preflight_trust_kind="codex",
        enter_retry_budget_ms=1500,
    ),
    "opencode": TuiLaunchRecipe(
        harness="opencode",
        prompt_injection_mode="flag-prompt",
        draft_prompt_flag="--prompt",
        enter_retry_budget_ms=1200,
    ),
    "gemini-cli": TuiLaunchRecipe(
        harness="gemini-cli",
        prompt_injection_mode="flag-interactive",
        draft_prompt_flag="-i",
        enter_retry_budget_ms=1200,
    ),
    "devin": TuiLaunchRecipe(
        harness="devin",
        prompt_injection_mode="argv",
        enter_retry_budget_ms=1200,
    ),
    "aider": TuiLaunchRecipe(
        harness="aider",
        prompt_injection_mode="flag-prompt",
        draft_prompt_flag="--message",
        enter_retry_budget_ms=800,
    ),
    "codebuddy": TuiLaunchRecipe(
        harness="codebuddy",
        prompt_injection_mode="argv",
        enter_retry_budget_ms=1200,
    ),
    "deepseek-harness": TuiLaunchRecipe(
        harness="deepseek-harness",
        prompt_injection_mode="flag-prompt",
        draft_prompt_flag="-p",
        enter_retry_budget_ms=1000,
    ),
    "grok": TuiLaunchRecipe(
        harness="grok",
        prompt_injection_mode="flag-prompt",
        draft_prompt_flag="-p",
        enter_retry_budget_ms=1000,
    ),
}

_ALIASES = {
    "claude": "claude-code",
    "gemini": "gemini-cli",
    "deepseek": "deepseek-harness",
}


def get_tui_recipe(harness: str) -> TuiLaunchRecipe:
    key = str(harness or "").strip().lower()
    key = _ALIASES.get(key, key)
    return TUI_RECIPES.get(key) or TuiLaunchRecipe(harness=key or "generic")


def _norm_cwd_key(cwd: str | Path) -> str:
    return str(Path(cwd).resolve()).replace("\\", "/")


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def preflight_workspace_trust(
    harness: str,
    cwd: str | Path,
    *,
    home_dir: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Pre-seed workspace trust config before spawning an interactive TUI."""
    recipe = get_tui_recipe(harness)
    kind = recipe.preflight_trust_kind
    if not kind:
        return {"ok": True, "harness": recipe.harness, "action": "none", "modified": False}

    home = Path(home_dir).resolve() if home_dir else Path.home()
    cwd_norm = _norm_cwd_key(cwd)
    cwd_raw = str(Path(cwd).resolve())

    if kind == "claude":
        cfg_path = home / ".claude.json"
        data: dict[str, Any] = {}
        if cfg_path.is_file():
            try:
                loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                return {"ok": False, "harness": recipe.harness, "path": str(cfg_path), "error": "invalid_json"}
        projects = data.setdefault("projects", {})
        if not isinstance(projects, dict):
            projects = {}
            data["projects"] = projects
        entry = projects.get(cwd_raw) if cwd_raw in projects else projects.get(cwd_norm)
        if isinstance(entry, dict) and entry.get("hasTrustDialogAccepted") is True:
            return {"ok": True, "harness": recipe.harness, "path": str(cfg_path), "action": "already_trusted", "modified": False}
        if not isinstance(entry, dict):
            entry = {}
        entry["hasTrustDialogAccepted"] = True
        projects[cwd_raw] = entry
        if not dry_run:
            _atomic_write_text(cfg_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return {"ok": True, "harness": recipe.harness, "path": str(cfg_path), "action": "claude_trust_seeded", "modified": not dry_run}

    if kind == "codex":
        if any(ch in cwd_raw for ch in ("\r", "\n", "\x00")):
            return {"ok": False, "harness": recipe.harness, "error": "unsafe_cwd_characters"}
        cfg_path = home / ".codex" / "config.toml"
        existing = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
        escaped_raw = cwd_raw.replace("\\", "\\\\").replace('"', '\\"')
        escaped_norm = cwd_norm.replace('"', '\\"')
        if f'[projects."{escaped_raw}"]' in existing or f'[projects."{escaped_norm}"]' in existing:
            return {"ok": True, "harness": recipe.harness, "path": str(cfg_path), "action": "already_trusted", "modified": False}
        block = f'\n[projects."{escaped_raw}"]\ntrust_level = "trusted"\n'
        updated = (existing.rstrip() + "\n" + block) if existing.strip() else block.lstrip()
        if not dry_run:
            _atomic_write_text(cfg_path, updated)
        return {"ok": True, "harness": recipe.harness, "path": str(cfg_path), "action": "codex_trust_seeded", "modified": not dry_run}

    return {"ok": True, "harness": recipe.harness, "action": "none", "modified": False}


def build_prompt_seed_plan(harness: str, prompt: str, cwd: str | Path = ".") -> dict[str, Any]:
    """Build a race-free prompt seeding plan using flag/env before stdin fallback."""
    recipe = get_tui_recipe(harness)
    text = str(prompt or "").strip()
    extra_args: list[str] = []
    extra_env: dict[str, str] = {}
    mode = recipe.prompt_injection_mode

    if text:
        if recipe.draft_prompt_env:
            extra_env[recipe.draft_prompt_env] = text
            mode = "env"
        elif recipe.draft_prompt_flag:
            extra_args = [recipe.draft_prompt_flag, text]
            mode = "flag"
        elif mode == "argv":
            extra_args = ["--", text] if text.startswith("-") else [text]

    return {
        "harness": recipe.harness,
        "mode": mode,
        "extraArgs": extra_args,
        "extraEnv": extra_env,
        "enterRetryDelayMs": recipe.enter_retry_delay_ms,
        "enterRetryBudgetMs": recipe.enter_retry_budget_ms,
        "submitLineSettleMs": recipe.submit_line_settle_ms,
        "cwd": str(cwd),
    }
