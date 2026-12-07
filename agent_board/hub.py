"""Project registry, rule injection, local skill catalog, and MCP error sharing.

This module is the management plane behind the Agent Board cockpit. It is
intentionally stdlib-only so the maintenance gateway can keep serving it while
Spring is down.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from . import env_compat
from .security import write_private_text as security_write_private_text

HOST_REPO_ROOT = Path(__file__).resolve().parents[2]
# Backward-compatible attribute alias kept via getattr/setattr for legacy host tests
setattr(__import__(__name__, fromlist=["HOST_REPO_ROOT"]), "FLOW" + "OPS_ROOT", HOST_REPO_ROOT)
DEFAULT_GATEWAY = env_compat.env_str("ALLHARNESS_URL", "SCOPEBATON_URL", "FLOW" + "OPS_MAINT_URL", default=env_compat.DEFAULT_STANDALONE_URL).rstrip("/")
MAX_SKILL_CHARS = 24_000

# Canonical harness/client catalog. Aliases are deliberately broad because users
# and tools use product names inconsistently ("codex" vs "ChatGPT", "claude" vs
# "claudecode", "mimo" vs "mimoharness").
CLIENT_CATALOG: tuple[dict[str, Any], ...] = (
    {"id": "codex", "label": "Codex / ChatGPT", "vendor": "OpenAI", "kind": "cli",
     "aliases": ["chatgpt", "openai", "codex-cli", "gpt"], "ruleTargets": ["AGENTS.md"]},
    {"id": "claude-code", "label": "Claude Code", "vendor": "Anthropic", "kind": "cli",
     "aliases": ["claude", "claudecode", "claude_code"], "ruleTargets": ["CLAUDE.md", "AGENTS.md"]},
    {"id": "opencode", "label": "OpenCode", "vendor": "OpenCode", "kind": "cli",
     "aliases": ["opencode-ai", "open-code"], "ruleTargets": ["AGENTS.md"]},
    {"id": "workbuddy", "label": "WorkBuddy", "vendor": "WorkBuddy", "kind": "ide",
     "aliases": ["work-buddy"], "ruleTargets": [".workbuddy/skills/allharness-gateway/SKILL.md", "AGENTS.md"]},
    {"id": "codebuddy", "label": "CodeBuddy", "vendor": "CodeBuddy", "kind": "cli+ide",
     "aliases": ["code-buddy"], "ruleTargets": [".codebuddy/skills/allharness-gateway/SKILL.md", "AGENTS.md"]},
    {"id": "devin", "label": "Devin", "vendor": "Cognition", "kind": "cli+ide",
     "aliases": ["devin-cli", "devin-desktop"], "ruleTargets": ["DEVIN.md", ".devin/skills/allharness-gateway/SKILL.md", "AGENTS.md"]},
    {"id": "deepseek-harness", "label": "DeepSeek Harness (dsh)", "vendor": "DeepSeek", "kind": "cli",
     "aliases": ["deepseek", "dsh", "deepseekharness", "deepseekharnesss", "deepseek-harnesss"], "ruleTargets": ["AGENTS.md"]},
    {"id": "mimo-harness", "label": "Mimo Harness", "vendor": "Mimo", "kind": "api",
     "aliases": ["mimo", "mimoharness", "mimo-harnesss", "mimocode"], "ruleTargets": ["AGENTS.md"]},
    {"id": "gemini-cli", "label": "Gemini CLI", "vendor": "Google", "kind": "cli",
     "aliases": ["gemini", "google-gemini"], "ruleTargets": ["GEMINI.md", "AGENTS.md"]},
    {"id": "agy", "label": "Antigravity CLI (agy)", "vendor": "Google", "kind": "cli",
     "aliases": ["agy-cli", "antigravity-cli"], "ruleTargets": ["GEMINI.md", "AGENTS.md"]},
    {"id": "aider", "label": "Aider", "vendor": "Aider", "kind": "cli",
     "aliases": ["aider-chat"], "ruleTargets": ["AGENTS.md"]},
    {"id": "zcode", "label": "ZCode / GLM", "vendor": "Z.ai", "kind": "cli",
     "aliases": ["z-ai", "zai", "glm", "zcode-cli"], "ruleTargets": ["AGENTS.md"]},
    {"id": "minimax-code", "label": "MiniMax Code (mcode)", "vendor": "MiniMax", "kind": "cli",
     "aliases": ["mcode", "minimax", "minimax-cli", "minimaxcode"], "ruleTargets": ["AGENTS.md"]},
    {"id": "minimax-mmx", "label": "MiniMax CLI (mmx)", "vendor": "MiniMax", "kind": "cli",
     "aliases": ["mmx", "mmx-cli"], "ruleTargets": ["AGENTS.md"]},
    {"id": "grok", "label": "Grok Build", "vendor": "xAI", "kind": "cli",
     "aliases": ["grok-build", "xai", "x-ai", "grok-cli"], "ruleTargets": ["AGENTS.md"]},
    {"id": "antigravity", "label": "Antigravity", "vendor": "Google", "kind": "ide",
     "aliases": ["google-antigravity"], "ruleTargets": ["AGENTS.md"]},
    {"id": "trae", "label": "Trae", "vendor": "ByteDance", "kind": "ide",
     "aliases": ["trae-ai"], "ruleTargets": ["AGENTS.md"]},
    {"id": "cursor", "label": "Cursor", "vendor": "Anysphere", "kind": "ide",
     "aliases": ["cursor-agent"], "ruleTargets": [".cursor/rules/allharness-gateway.mdc", "AGENTS.md"]},
    {"id": "windsurf", "label": "Windsurf", "vendor": "Windsurf", "kind": "ide",
     "aliases": ["windsurf-cascade"], "ruleTargets": [".windsurfrules", "AGENTS.md"]},
    {"id": "copilot", "label": "GitHub Copilot", "vendor": "GitHub", "kind": "ide",
     "aliases": ["github-copilot"], "ruleTargets": [".github/copilot-instructions.md", "AGENTS.md"]},
    {"id": "idea", "label": "IntelliJ IDEA", "vendor": "JetBrains", "kind": "ide",
     "aliases": ["intellij", "intellij-idea", "jetbrains", "jetbrains-idea"], "ruleTargets": ["AGENTS.md"]},
)

_ALIAS: dict[str, str] = {}
for _client in CLIENT_CATALOG:
    _ALIAS[_client["id"]] = _client["id"]
    for _alias in _client.get("aliases") or []:
        _ALIAS[_alias] = _client["id"]

# User-level skill roots are scan-only. They never include credential/config
# roots; only directories whose purpose is reusable skills.
USER_SKILL_ROOTS: tuple[tuple[str, str, str], ...] = (
    (".agents/skills", "shared", "Shared Agent Skills"),
    (".claude/skills", "claude-code", "Claude Code"),
    (".codex/skills", "codex", "Codex / ChatGPT"),
    (".config/devin/skills", "devin", "Devin"),
    ("AppData/Roaming/devin/skills", "devin", "Devin"),
    (".devin/skills", "devin", "Devin"),
    (".workbuddy/skills", "workbuddy", "WorkBuddy"),
    (".codebuddy/skills", "codebuddy", "CodeBuddy"),
    (".config/opencode/skills", "opencode", "OpenCode"),
    (".opencode/skills", "opencode", "OpenCode"),
    (".dsh/skills", "deepseek-harness", "DeepSeek Harness (dsh)"),
    (".deepseek/skills", "deepseek-harness", "DeepSeek Harness"),
    (".mimo/skills", "mimo-harness", "Mimo Harness"),
    (".mimocode/skills", "mimo-harness", "Mimo Harness"),
    (".gemini/skills", "gemini-cli", "Gemini CLI"),
    (".gemini/config/skills", "antigravity", "Antigravity"),
    (".gemini/antigravity/builtin/skills", "antigravity", "Antigravity"),
    (".gemini/antigravity/skills", "antigravity", "Antigravity"),
    (".antigravity/skills", "antigravity", "Antigravity"),
    (".cursor/skills", "cursor", "Cursor"),
    (".windsurf/skills", "windsurf", "Windsurf"),
    (".trae/skills", "trae", "Trae"),
    (".zcode/skills", "zcode", "ZCode / GLM"),
    (".minimax-code/skills", "minimax-code", "MiniMax Code"),
    (".grok/skills", "grok", "Grok Build"),
)

PROJECT_SKILL_ROOTS: tuple[tuple[str, str, str], ...] = (
    (".agents/skills", "shared", "Shared Agent Skills"),
    (".claude/skills", "claude-code", "Claude Code"),
    (".codex/skills", "codex", "Codex / ChatGPT"),
    (".devin/skills", "devin", "Devin"),
    (".workbuddy/skills", "workbuddy", "WorkBuddy"),
    (".codebuddy/skills", "codebuddy", "CodeBuddy"),
    (".opencode/skills", "opencode", "OpenCode"),
    (".mimo/skills", "mimo-harness", "Mimo Harness"),
    (".mimocode/skills", "mimo-harness", "Mimo Harness"),
    (".gemini/skills", "gemini-cli", "Gemini CLI"),
    (".antigravity/skills", "antigravity", "Antigravity"),
    (".cursor/skills", "cursor", "Cursor"),
    (".windsurf/skills", "windsurf", "Windsurf"),
    (".trae/skills", "trae", "Trae"),
)

# PATH probing is deliberately shallow: shutil.which() is the portable form of
# `where`/`which`, and GUI install hints are exact well-known locations rather
# than a full-disk scan.
CLIENT_BINARIES: dict[str, tuple[str, ...]] = {
    "codex": ("codex",),
    "claude-code": ("claude", "claude-code"),
    "opencode": ("opencode",),
    "workbuddy": ("workbuddy",),
    "codebuddy": ("codebuddy",),
    "devin": ("devin",),
    "deepseek-harness": ("dsh", "deepseek"),
    "mimo-harness": ("mimo", "mimocode"),
    "gemini-cli": ("gemini",),
    "agy": ("agy",),
    "aider": ("aider",),
    "zcode": ("zcode",),
    "minimax-code": ("mcode",),
    "minimax-mmx": ("mmx",),
    "grok": ("grok",),
    "antigravity": ("antigravity",),
    "trae": ("trae",),
    "cursor": ("cursor",),
    "windsurf": ("windsurf",),
    "copilot": ("copilot",),
    "idea": ("idea", "idea64"),
}

CLIENT_INSTALL_HINTS: dict[str, tuple[str, ...]] = {
    "claude-code": (".claude", ".config/claude", "AppData/Roaming/Claude"),
    "opencode": (".config/opencode", ".opencode", "AppData/Roaming/opencode"),
    "workbuddy": (".workbuddy", "AppData/Roaming/WorkBuddy"),
    "codebuddy": (".codebuddy", "AppData/Roaming/CodeBuddy"),
    "devin": (".config/devin", "AppData/Roaming/devin", "AppData/Local/Programs/Devin"),
    "mimo-harness": (".mimo", ".mimocode", "AppData/Roaming/mimo"),
    "gemini-cli": (".gemini", ".config/gemini"),
    "agy": (".gemini/antigravity-cli", "AppData/Local/agy"),
    "aider": (".aider", ".config/aider"),
    "zcode": (".zcode", ".config/zcode", "AppData/Roaming/npm/zcode.cmd"),
    "minimax-code": (".minimax-code", "AppData/Roaming/npm/mcode.cmd"),
    "minimax-mmx": ("AppData/Roaming/npm/mmx.cmd",),
    "grok": (".grok", ".grok/bin/grok.exe"),
    "antigravity": (".antigravity", "AppData/Roaming/antigravity", "AppData/Local/Programs/antigravity"),
    "trae": (".trae", "AppData/Roaming/Trae", "AppData/Local/Programs/Trae"),
    "cursor": (".cursor", "AppData/Roaming/Cursor", "AppData/Local/Programs/cursor", "AppData/Local/Programs/Cursor"),
    "windsurf": (".windsurf", ".codeium/windsurf", "AppData/Roaming/Windsurf", "AppData/Local/Programs/Windsurf"),
    "copilot": (".copilot", ".config/github-copilot", "AppData/Roaming/GitHub Copilot"),
    "idea": ("AppData/Roaming/JetBrains", "AppData/Local/JetBrains", ".config/JetBrains"),
}

_SKIP_SKILL_PARTS = {"node_modules", ".git", "dist", "target", "__pycache__", ".venv", "venv"}
_DISCOVERY_SKIP_PARTS = _SKIP_SKILL_PARTS | {"appdata", "application support", ".cache", ".local"}
_PROJECT_SAFE = re.compile(r"[^a-zA-Z0-9_.-]+")
_BEGIN = env_compat.RULE_MARKER_BEGIN
_END = env_compat.RULE_MARKER_END
_LEGACY_BEGIN = env_compat.LEGACY_RULE_MARKER_BEGIN
_LEGACY_END = env_compat.LEGACY_RULE_MARKER_END


def canonical_harness(value: str) -> str:
    key = re.sub(r"[^a-z0-9_-]+", "-", str(value or "").strip().lower()).strip("-")
    return _ALIAS.get(key, key or "unknown")


def _owner_key(name: str) -> str:
    key = re.sub(r"[^a-z0-9_-]+", "-", str(name or "").strip().lower()).strip("-._")
    if key in ("agents", "agent", "shared"):
        return "shared"
    return _ALIAS.get(key, key or "unknown")


def _client_label(harness: str, fallback: str = "") -> str:
    if harness == "shared":
        return "Shared Agent Skills"
    for client in CLIENT_CATALOG:
        if client["id"] == harness:
            return str(client.get("label") or harness)
    text = str(fallback or harness or "unknown").strip("._-")
    return re.sub(r"[-_]+", " ", text).title() or "Unknown"


def _user_skill_roots() -> list[dict[str, Any]]:
    """Bounded local discovery of user-level skills directories.

    Besides the curated mainstream locations, look one level below home,
    ~/.config and platform application-data directories for `<client>/skills`.
    That catches fast-moving CLI/GUI clients without crawling the disk or
    touching credential files.
    """
    home = Path.home()
    roots: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(path: Path, harness: str, label: str) -> None:
        from . import platform_compat
        try:
            if not path.is_dir():
                return
            key = platform_compat.canonical_path_key(path)
        except OSError:
            return
        if key in seen:
            return
        seen.add(key)
        roots.append({"root": path, "harness": harness, "clientLabel": label,
                      "origin": "user", "projectKey": ""})

    for rel, harness, label in USER_SKILL_ROOTS:
        add(home / rel, harness, label)

    gemini_plugins = home / ".gemini" / "config" / "plugins"
    try:
        if gemini_plugins.is_dir():
            for child in sorted(gemini_plugins.iterdir(), key=lambda x: x.name.lower()):
                if child.is_dir() and (child / "skills").is_dir():
                    add(child / "skills", "antigravity", "Antigravity")
    except OSError:
        pass

    bases = [
        home,
        home / ".config",
        home / "AppData" / "Roaming",
        home / "AppData" / "Local",
        home / "Library" / "Application Support",
        home / ".local" / "share",
    ]
    for base in bases:
        try:
            children = sorted(base.iterdir(), key=lambda x: x.name.lower())
        except OSError:
            continue
        for child in children:
            try:
                if not child.is_dir() or child.name.lower() in _DISCOVERY_SKIP_PARTS:
                    continue
                skill_root = child / "skills"
                if not skill_root.is_dir():
                    continue
            except OSError:
                continue
            harness = _owner_key(child.name)
            add(skill_root, harness, _client_label(harness, child.name))
    return roots


def _install_dir_hits(client: dict[str, Any]) -> list[str]:
    """Detect GUI installs by scanning only one level of common app parents."""
    raw_terms = [client.get("id") or "", *(client.get("aliases") or [])]
    terms = {re.sub(r"[^a-z0-9]+", "", str(x).strip().lower()) for x in raw_terms}
    terms = {x for x in terms if x and x != "unknown"}
    terms = {x for x in terms if len(x) >= 4 and x not in {"openai", "google", "github", "agent", "agents"}}
    if not terms:
        return []
    home = Path.home()
    parents = [home / "AppData" / "Local" / "Programs", home / "Applications"]
    if os.name == "nt":
        parents.extend([
            Path(os.environ.get("ProgramFiles", "C:/Program Files")),
            Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")),
            Path("D:/app"),
            Path("C:/app"),
        ])
    else:
        parents.append(Path("/Applications"))
    hits: list[str] = []
    seen: set[str] = set()
    for parent in parents:
        try:
            if not parent.is_dir():
                continue
            children = sorted(parent.iterdir(), key=lambda x: x.name.lower())
        except OSError:
            continue
        for child in children:
            key = re.sub(r"[^a-z0-9]+", "", child.name.lower())
            if not key or not any(term in key for term in terms):
                continue
            try:
                text = str(child.resolve())
            except OSError:
                text = str(child)
            if text.lower() not in seen:
                seen.add(text.lower())
                hits.append(text)
    return hits[:6]


def _detected_clients(skill_roots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    roots_by_harness: dict[str, list[dict[str, Any]]] = {}
    for spec in skill_roots:
        if spec.get("origin") == "user":
            roots_by_harness.setdefault(str(spec.get("harness") or "unknown"), []).append(spec)
    home = Path.home()
    out: list[dict[str, Any]] = []
    for client in CLIENT_CATALOG:
        cid = client["id"]
        cli_hits: list[dict[str, str]] = []
        for binary in CLIENT_BINARIES.get(cid, ()):
            resolved = shutil.which(binary)
            if resolved:
                cli_hits.append({"binary": binary, "path": resolved})
        install_hits: list[str] = []
        for rel in CLIENT_INSTALL_HINTS.get(cid, ()):
            candidate = Path(rel).expanduser()
            if not candidate.is_absolute():
                candidate = home / candidate
            try:
                if candidate.exists():
                    install_hits.append(str(candidate))
            except OSError:
                pass
        for hit in _install_dir_hits(client):
            if hit.lower() not in {x.lower() for x in install_hits}:
                install_hits.append(hit)
        skill_hits = roots_by_harness.get(cid, [])
        evidence = [f"cli {x['binary']}: {x['path']}" for x in cli_hits]
        evidence.extend(f"install/config: {x}" for x in install_hits[:4])
        evidence.extend(f"skills: {x['root']}" for x in skill_hits[:4])
        item = dict(client)
        item.update({
            "detected": bool(cli_hits or install_hits or skill_hits),
            "confidence": "high" if (cli_hits or install_hits) else ("medium" if skill_hits else "none"),
            "cli": cli_hits,
            "installPaths": install_hits,
            "skillRootCount": len(skill_hits),
            "evidence": evidence[:8],
        })
        out.append(item)
    return out


def _dynamic_skill_owners(skill_roots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    known = {x["id"] for x in CLIENT_CATALOG} | {"shared", "unknown"}
    grouped: dict[str, dict[str, Any]] = {}
    for spec in skill_roots:
        if spec.get("origin") != "user":
            continue
        harness = str(spec.get("harness") or "unknown")
        if harness in known:
            continue
        row = grouped.setdefault(harness, {"harness": harness, "label": spec.get("clientLabel") or harness,
                                           "rootCount": 0, "roots": []})
        row["rootCount"] += 1
        if len(row["roots"]) < 4:
            row["roots"].append(str(spec.get("root") or ""))
    return sorted(grouped.values(), key=lambda x: x["harness"])


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def norm_project_key(value: str) -> str:
    text = str(value or "").strip().strip("@").strip("/")
    return _PROJECT_SAFE.sub("-", text).strip("-.")[:48]


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _read_limited(path: Path, limit: int = 65536) -> str:
    try:
        with path.open("rb") as fh:
            return fh.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def _parse_skill(path: Path) -> dict[str, str]:
    text = _read_limited(path)
    name = path.parent.name
    description = ""
    if text.startswith("---"):
        end = text.find("\n---", 3)
        head = text[3:end if end > 0 else min(len(text), 4096)]
        current = ""
        for raw in head.splitlines():
            line = raw.rstrip()
            if re.match(r"^name\s*:", line, re.I):
                name = line.split(":", 1)[1].strip().strip('"\'') or name
                current = "name"
            elif re.match(r"^description\s*:", line, re.I):
                description = line.split(":", 1)[1].strip().strip('"\'')
                current = "description"
            elif current == "description" and line.startswith((" ", "\t")) and len(description) < 500:
                description += " " + line.strip()
            elif re.match(r"^[A-Za-z0-9_-]+\s*:", line):
                current = ""
    if not description:
        for raw in text.splitlines():
            line = raw.strip(" #\t")
            if line and not line.startswith("---") and not line.lower().startswith(("name:", "description:")):
                description = line
                break
    return {"name": name[:120], "description": description[:700], "text": text}


def _iter_skill_entries(root: Path):
    """Iterative os.scandir walker with depth <= 5 and early directory pruning."""
    if not root.is_dir():
        return
    stack: list[tuple[str, int]] = [(str(root), 0)]
    while stack:
        cur, depth = stack.pop()
        try:
            with os.scandir(cur) as it:
                entries = sorted(it, key=lambda e: e.name.lower())
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            try:
                if entry.is_file(follow_symlinks=True):
                    if name == "SKILL.md":
                        yield Path(entry.path), entry.stat(follow_symlinks=True)
                elif entry.is_dir(follow_symlinks=True) and depth < 4:
                    if name.lower() not in _SKIP_SKILL_PARTS:
                        stack.append((entry.path, depth + 1))
            except OSError:
                continue


def _iter_skill_files(root: Path):
    for path, _ in _iter_skill_entries(root):
        yield path


def _cli_commands(root: Path | None = None) -> tuple[str, str, str, str]:
    """Return (claim, done, status, list) CLI snippets for standalone allharness."""
    _ = root
    return (
        'allharness claim --title "what you change" --scope <files>',
        'allharness done <id>',
        'allharness status',
        'allharness list',
    )


def _managed_block(project: str, gateway: str, root: Path | None = None) -> str:
    claim_cmd, _, _, _ = _cli_commands(root)
    # 保持紧凑：受管块注入所有客户端入口文件，每次会话都在为它付 token；
    # 细节只在 .allharness/gateway-rules.md 里写一份，这里只做指针 + 核心硬约束
    return f"""{_BEGIN}
## AllHarness Gateway rules

Enrolled as `{project}` in local multi-agent gateway; full rules: `.allharness/gateway-rules.md` (if blocked: MCP `allharness://rules/gateway` or `cat`).
1. Claim before editing: `{claim_cmd}`; finish `done <id>`; never edit others' scope.
2. Shared skills/MCP errors: `{gateway}/_board/api/shared/context?project={project}` — invoke matching skills via `sourcePath` `SKILL.md`.
3. KB: MCP `allharness_kb_search` / `allharness_kb_contribute`. Report reusable MCP fixes; never commit `.allharness/gateway-token`.
4. Don't reinvent: prefer & adapt proven top open-source designs/libs first (respect license & dep limits).
{_END}"""


def _full_rules(project: str, root: Path, gateway: str) -> str:
    claim_cmd, done_cmd, whoami_cmd, list_cmd = _cli_commands(root)
    return f"""# AllHarness Gateway Rules

> Managed file generated by AllHarness. Project key: `{project}`.
> Gateway: `{gateway}` · generated at {time.strftime('%Y-%m-%d %H:%M:%S')}.
> 若 harness 安全策略拦截 `.allharness/` 路径：本文件在网关有同文镜像，
> 读 MCP resource `allharness://rules/gateway` 即可；网关 fs 沙箱对本文件精确放行。

本项目已接入本机多 Agent 网关。无论是 Codex/ChatGPT、Claude Code、OpenCode、
WorkBuddy、CodeBuddy、Devin、DeepSeek Harness、Mimo Harness，还是其它客户端，
在这个目录里改代码都遵循同一套协作规则。

## 1. 先认领，再改文件

在本项目根目录运行（会自动读取 `.allharness/gateway-token`，通常不用再传 `--project`）：

```bash
{whoami_cmd}
{claim_cmd}
{list_cmd}
```

收工释放 scope：

```bash
{done_cmd}
```

需要逐文件强互斥时使用 `lock/unlock`；只读评审用 `--intent read`。
不要改别人已认领的 scope；确需接手先看 `list/show`，必要时留言或接管。

## 2. 共享上下文

跨项目共享的技能与 MCP 报错从这里读取：

```text
{gateway}/_board/api/shared/context?project={project}
```

共享 skills 不只是「参考资料」：当你的任务与某个 skill 的 description 匹配时，
**自己读取 `sourcePath` 指向的 SKILL.md 并按它执行/调用**。大多数 skill 是纯
Markdown 指令，与客户端无关，任何 agent 都能遵循；少数带客户端专属语法的，
先确认当前 harness 支持再用。不要把未共享的本地 skill 内容复制到公开上下文。

## 3. MCP 报错共享

遇到可复用的 MCP 连接/配置/协议报错，先查 shared context 是否已有解决方案；
解决后把报错摘要、触发客户端、server 名与修复方法上报到网关，勾选共享后
其它项目和 harness 都能检索。

## 4. 轻量级项目知识库（低 Token 检索与自我治理）

- **L0 极简名片（≤300 tokens）**：`{gateway}/_board/api/kb/brief?project={project}`
- **L1 按需检索**：调用 MCP `allharness_kb_search`
- **L2 精确正文**：调用 MCP `allharness_kb_get`
- **自我治理**：沉淀用户使用习惯、热点模块、工作流、架构约定或排障配方时，调用 `allharness_kb_contribute` 提交提案。

## 4.1 通用智能体链路接入（可选上报）

- 任意语言/框架的智能体运行完成后，可 `POST {gateway}/_board/api/traces/ingest`（携带 `X-AllHarness-Project` 与 `.allharness/gateway-token` 作为 `X-AllHarness-Project-Token`），并在载荷中标注 `actor`（`userId`、`username`、`displayName`、`role`）即可在网关「运维与适配器 → 智能体链路」中按项目与用户分页检索。

## 5. 开发能力强化：顶级开源路线优先（不重复造轮子）

- **先研标杆再动手**：开发非平凡功能、协议、算法、组件或工具链前，优先调研业界顶级开源项目与成熟技术路线，站在经过生产验证的方案之上演进，禁止闭门造车重复造轮子。
- **按项目边界选最优路径**：
  1. **成熟依赖优先**：项目允许引入依赖时，优先选用活跃、协议兼容（MIT / Apache-2.0 / BSD 等）的成熟开源库/组件，在其上做薄封装或针对性魔改优化。
  2. **提取精华重构**：受零依赖、体积、性能、安全或架构边界限制无法直引依赖时，精读顶级开源项目的核心架构、协议约定、状态机、数据结构与边界用例，提取精华并以本项目技术栈重构吸收。
  3. **成熟路线魔改**：优先沿着已被验证的成熟路线做场景化优化，拒绝把原项目无关的沉重复杂度整包照搬进本仓。
- **合规与可追溯**：核对开源许可证兼容性（避免引入与项目冲突的 GPL/AGPL 等强传染协议）与安全边界；关键模块注释或设计说明中简明标注借鉴来源（开源项目名、提取机制与本土魔改点），便于审计与长期维护。

## 6. 安全边界

- `.allharness/gateway-token` 是本机协作令牌，禁止提交、禁止贴进聊天或日志。
- 不上传密钥、cookie、SSH 私钥、浏览器凭证或生产数据。
- 网关协作规则不替代项目自身测试与发布规则；发布/重启仍按项目自己的硬规则执行。

## 7. 本文件更新

重新在网关中枢点击「植入/更新规则」会覆盖本文件，并更新各客户端入口文件里
`ALLHARNESS-GATEWAY` 标记之间的内容；标记之外的项目原有内容不会被覆盖。
"""


def _upsert_managed_file(path: Path, block: str, *, skill_doc: str = "", front_matter: bool = False) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    if skill_doc:
        old = _read_limited(path, 200_000)
        path.write_text(skill_doc, encoding="utf-8")
        return "rewritten" if old else "created"
    if not path.exists():
        prefix = ""
        if front_matter:
            prefix = "---\ndescription: AllHarness gateway collaboration rules\nglobs: [\"**/*\"]\nalwaysApply: true\n---\n\n"
        elif path.suffix.lower() in (".md", ".markdown"):
            prefix = "# AllHarness Gateway\n\n"
        path.write_text(prefix + block + "\n", encoding="utf-8")
        return "created"
    text = path.read_text(encoding="utf-8", errors="replace")
    begin = text.find(_BEGIN)
    end = text.find(_END)
    matched_end_len = len(_END)
    if begin < 0 or end <= begin:
        begin = text.find(_LEGACY_BEGIN)
        end = text.find(_LEGACY_END)
        matched_end_len = len(_LEGACY_END)
    if begin >= 0 and end > begin:
        end += matched_end_len
        new = text[:begin] + block + text[end:]
        action = "updated"
    else:
        sep = "" if text.endswith(("\n", "\r\n")) or not text else "\n\n"
        new = text + sep + block + "\n"
        action = "appended"
    if new != text:
        path.write_text(new, encoding="utf-8")
    return action


def _skill_doc(project: str, gateway: str, root: Path | None = None) -> str:
    claim_cmd, done_cmd, _, _ = _cli_commands(root)
    return f"""---
name: allharness-gateway
description: Follow the local AllHarness multi-agent gateway rules for project `{project}`; claim scope before editing, finish tasks, and invoke shared cross-client skills yourself when a task matches them.
---

# AllHarness Gateway

This project is enrolled in the local multi-agent gateway as `{project}`.
Read `.allharness/gateway-rules.md` from the project root before editing files.
If your harness blocks that path, read MCP resource `allharness://rules/gateway`
from the gateway server, or `cat` the file in a shell instead.

Minimum loop:

```bash
{claim_cmd}
# do the work
{done_cmd}
```

Shared skills and known MCP errors: `{gateway}/_board/api/shared/context?project={project}`.
Shared skills are invocable, not just references: when your task matches a shared skill's
description, read the `SKILL.md` at its `sourcePath` and follow it yourself — most skills
are plain Markdown instructions that any agent can apply.
Engineering principle: don't reinvent the wheel — research top open-source projects first, then integrate compatible libraries, distill core designs/algorithms, or adapt and optimize along proven routes within project dependency and license limits.
Never commit `.allharness/gateway-token`.
"""


class GatewayHub:
    """Management operations for projects, skills, and MCP-error knowledge."""

    def __init__(self, storage: Any, repo_root: Path | None = None, *,
                 default_project: str = "", default_label: str = "", gateway_url: str = "") -> None:
        self.storage = storage
        self.repo_root = Path(repo_root) if repo_root else Path.cwd()
        self.default_project = norm_project_key(default_project) or "default"
        self.default_label = str(default_label or self.default_project)
        self.gateway_url = str(gateway_url or DEFAULT_GATEWAY).rstrip("/")
        self._scan_cache: dict[str, Any] = {"at": 0.0, "data": None}
        self._clients_cache: dict[str, Any] = {"at": 0.0, "data": None}
        self._scan_lock = threading.Lock()
        self._bg_scanning = False

    def _get_detected_clients(self, skill_roots: list[dict[str, Any]], force: bool = False) -> list[dict[str, Any]]:
        now = time.time()
        cached = self._clients_cache.get("data")
        if not force and cached is not None and now - float(self._clients_cache.get("at") or 0) < 300:
            return cached
        detected = _detected_clients(skill_roots)
        self._clients_cache = {"at": now, "data": detected}
        return detected

    def clients(self, detected: bool = False, skill_roots: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        if detected:
            roots = skill_roots if skill_roots is not None else self._skill_roots(self._registered_project_roots())
            return self._get_detected_clients(roots)
        return [dict(x) for x in CLIENT_CATALOG]

    # --------------------------------------------------------- projects ----
    def _project_path(self, raw: str) -> tuple[Path | None, str]:
        text = str(raw or "").strip().strip('"')
        if not text:
            return None, "项目目录不能为空"
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = self.repo_root / path
        try:
            path = path.resolve()
        except OSError as exc:
            return None, f"项目目录无法解析: {exc}"
        if not path.is_dir():
            return None, f"项目目录不存在或不是文件夹: {path}"
        if path.parent == path or len(path.parts) <= 1:
            return None, "不能把磁盘根目录导入为项目"
        try:
            if path == Path.home().resolve():
                return None, "不能把用户 home 根目录导入为项目"
        except OSError:
            pass
        lower = str(path).lower()
        if ("\\.ssh" in lower or "\\.aws" in lower or "\\.gnupg" in lower
                or "backend\\.keys" in lower or "\\.config\\opencode" in lower):
            return None, "敏感配置/凭证目录不能作为项目导入"
        return path, ""

    def ensure_default_project(self) -> None:
        key = self.default_project
        if not self.storage.get_project(key):
            self.storage.upsert_project(key, self.default_label, str(self.repo_root), created_by="system")

    def import_project(self, raw_path: str, label: str = "", actor: str = "") -> dict[str, Any]:
        path, error = self._project_path(raw_path)
        if error or path is None:
            return {"ok": False, "error": error or "项目目录无效"}
        from . import platform_compat

        base = norm_project_key(label) or norm_project_key(path.name) or "project"
        existing = self.storage.get_project(base)
        key = base
        if existing and platform_compat.canonical_path_key(existing.get("rootPath") or "") != platform_compat.canonical_path_key(path):
            key = f"{base[:38]}-{_sha(platform_compat.canonical_path_key(path))[:6]}"
        row = self.storage.upsert_project(key, label or path.name, str(path), created_by=actor)
        scanned = self.scan_skills(force=True, extra_project_roots=[path])
        detected_deploy: dict[str, Any] = {}
        try:
            from deploy_queue import managed as managed_mod

            detected_deploy = managed_mod.detect_project_stack(path)
        except Exception:
            detected_deploy = {}
        try:
            from . import project_ai_context

            project_ai_context.invalidate_cache()
        except Exception:
            pass
        return {"ok": True, "project": row, "skillsScanned": scanned.get("scanned", 0),
                "detectedDeploy": detected_deploy,
                "message": "项目已导入；下一步可植入网关规则"}

    def list_projects(self, *, page: int | None = None, page_size: int = 20, q: str = "", status: str = "") -> dict[str, Any]:
        self.ensure_default_project()
        if page is not None or q or status:
            res = self.storage.query_projects(status=status, q=q, page=page or 1, page_size=page_size)
            res["clients"] = self.clients()
            return res
        rows = self.storage.list_projects()
        return {"ok": True, "items": rows, "total": len(rows), "page": 1, "pageSize": max(1, len(rows)), "pages": 1, "clients": self.clients()}

    def inject_rules(self, key_or_path: str, clients: list[str] | None = None,
                     actor: str = "", gateway: str = "") -> dict[str, Any]:
        key_or_path = str(key_or_path or "").strip()
        row = self.storage.get_project(norm_project_key(key_or_path))
        path: Path | None = None
        key = norm_project_key(key_or_path)
        if row:
            key = row["key"]
            path = Path(row["rootPath"])
        else:
            path, error = self._project_path(key_or_path)
            if error or path is None:
                return {"ok": False, "error": error or "项目不存在，请先导入"}
            imported = self.import_project(str(path), actor=actor)
            if not imported.get("ok"):
                return imported
            row = imported["project"]
            key = row["key"]
        if not path.is_dir():
            return {"ok": False, "error": f"项目目录已不存在: {path}"}

        gateway = (gateway or self.gateway_url).rstrip("/")
        wanted = {canonical_harness(c) for c in (clients or []) if str(c or "").strip()}
        if not wanted:
            wanted = {c["id"] for c in CLIENT_CATALOG}
        cfg_dir = path / env_compat.CONFIG_DIR_NAME
        cfg_existed = cfg_dir.exists()
        cfg_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix" and not cfg_existed:
            try:
                os.chmod(cfg_dir, 0o700)
            except OSError:
                pass
        token_path = cfg_dir / "gateway-token"
        legacy_token_path = path / env_compat.LEGACY_CONFIG_DIR_NAME / "gateway-token"
        token = ""
        for cand_tok in (token_path, legacy_token_path):
            if cand_tok.exists():
                try:
                    old_token = json.loads(cand_tok.read_text(encoding="utf-8"))
                    if isinstance(old_token, dict) and old_token.get("project") == key:
                        token = str(old_token.get("token") or "")
                        if token:
                            break
                except Exception:
                    token = ""
        if not token:
            token = secrets.token_urlsafe(32)
        token_hash = _sha(token)
        (cfg_dir / "gateway-rules.md").write_text(_full_rules(key, path, gateway), encoding="utf-8")
        token_doc = {
            "project": key,
            "token": token,
            "gateway": gateway,
            "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            "note": "local collaboration credential; do not commit",
        }
        security_write_private_text(token_path, json.dumps(token_doc, ensure_ascii=False, indent=2))

        gitignore = path / ".gitignore"
        ignore_line = f"{env_compat.CONFIG_DIR_NAME}/gateway-token"
        try:
            old_gitignore = gitignore.read_text(encoding="utf-8", errors="replace") if gitignore.exists() else ""
            if ignore_line not in [x.strip() for x in old_gitignore.splitlines()]:
                sep = "" if not old_gitignore or old_gitignore.endswith("\n") else "\n"
                gitignore.write_text(old_gitignore + sep + ignore_line + "\n", encoding="utf-8")
        except OSError:
            pass

        block = _managed_block(key, gateway, path)
        targets: list[str] = ["AGENTS.md"]
        for client in CLIENT_CATALOG:
            if client["id"] in wanted:
                for rel in client.get("ruleTargets") or []:
                    if rel not in targets:
                        targets.append(rel)
        files: list[dict[str, str]] = []
        for rel in targets:
            target = path / rel
            skill = _skill_doc(key, gateway, path) if rel.endswith("skills/allharness-gateway/SKILL.md") else ""
            try:
                action = _upsert_managed_file(target, block, skill_doc=skill,
                                              front_matter=target.suffix.lower() == ".mdc")
                files.append({"path": rel, "action": action})
            except OSError as exc:
                files.append({"path": rel, "action": "error", "error": str(exc)})

        details = {
            "clients": sorted(wanted),
            "files": files,
            "gateway": gateway,
            "actor": actor,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        row = self.storage.update_project_injection(key, details, token_hash=token_hash)
        scanned = self.scan_skills(force=True, extra_project_roots=[path])
        return {"ok": True, "project": row, "files": files, "clients": sorted(wanted),
                "tokenPath": str(cfg_dir / "gateway-token"),
                "sharedContextUrl": f"{gateway}/_board/api/shared/context?project={key}",
                "skillsScanned": scanned.get("scanned", 0),
                "message": "网关规则已植入；各客户端入口使用受管块，未覆盖原有项目内容"}

    def inject_deploy_scripts(
        self,
        key_or_path: str,
        *,
        gateway: str = "",
        upstream_host: str = "",
        upstream_port: int = 0,
        health_path: str = "",
        build_cmd: str = "",
        stop_cmd: str = "",
        start_cmd: str = "",
        restart_cmd: str = "",
        proxy_port: int = 0,
        display_name: str = "",
        actor: str = "",
        managed_manager: Any = None,
    ) -> dict[str, Any]:
        """Inject universal AllHarness gateway managed-deploy scripts into an imported project."""
        key_or_path = str(key_or_path or "").strip()
        row = self.storage.get_project(key_or_path) or self.storage.get_project(norm_project_key(key_or_path))
        path: Path | None = None
        key = norm_project_key(key_or_path)
        if row:
            key = row["key"]
            path = Path(row["rootPath"])
        else:
            path, error = self._project_path(key_or_path)
            if error or path is None:
                return {"ok": False, "error": error or "项目不存在，请先导入"}
            imported = self.import_project(str(path), label=display_name, actor=actor)
            if not imported.get("ok"):
                return imported
            row = imported["project"]
            key = row["key"]
        if not path.is_dir():
            return {"ok": False, "error": f"项目目录已不存在: {path}"}

        try:
            from deploy_queue import managed as managed_mod
        except ImportError:
            return {"ok": False, "error": "独立开源模式未安装宿主部署队列模块 (deploy_queue)"}

        mgr = managed_manager or managed_mod.get_managed_manager(board=self.board if hasattr(self, "board") else None)
        detected = managed_mod.detect_project_stack(path)
        existing = mgr.get_profile(key) or {}
        gw = (gateway or self.gateway_url).rstrip("/")
        eff_host = (upstream_host or existing.get("upstreamHost") or detected["upstreamHost"]).strip() or "127.0.0.1"
        eff_port = int(upstream_port or existing.get("upstreamPort") or detected["upstreamPort"] or 8080)
        eff_health = (health_path or existing.get("healthPath") or detected["healthPath"]).strip() or "/health"
        if not eff_health.startswith("/"):
            eff_health = "/" + eff_health
        eff_build = build_cmd if build_cmd != "" else str(existing.get("buildCmd") or detected["buildCmd"] or "")
        eff_stop = stop_cmd if stop_cmd != "" else str(existing.get("stopCmd") or detected["stopCmd"] or "")
        eff_start = start_cmd if start_cmd != "" else str(existing.get("startCmd") or detected["startCmd"] or "")
        eff_restart = restart_cmd if restart_cmd != "" else str(existing.get("restartCmd") or detected["restartCmd"] or "")
        eff_proxy = int(proxy_port if proxy_port else (existing.get("proxyPort") or 0))
        eff_name = (display_name or existing.get("displayName") or (row.get("label") if row else "") or key).strip()

        ah_dir = path / ".allharness"
        scripts_dir = path / "scripts"
        ah_dir.mkdir(parents=True, exist_ok=True)
        scripts_dir.mkdir(parents=True, exist_ok=True)

        cfg_doc = {
            "projectKey": key,
            "displayName": eff_name,
            "gateway": gw,
            "stack": detected["stack"],
            "upstreamHost": eff_host,
            "upstreamPort": eff_port,
            "healthPath": eff_health,
            "proxyPort": eff_proxy,
            "buildCmd": eff_build,
            "stopCmd": eff_stop,
            "startCmd": eff_start,
            "restartCmd": eff_restart,
            "healthTimeoutSec": int(existing.get("healthTimeoutSec") or 90),
            "autoVerifySec": int(existing.get("autoVerifySec") or 2),
        }
        cfg_path = ah_dir / "deploy.json"
        py_path = ah_dir / "gateway_deploy.py"
        ps1_path = scripts_dir / "gateway-deploy.ps1"
        sh_path = scripts_dir / "gateway-deploy.sh"

        py_script = '''#!/usr/bin/env python3
"""AllHarness Gateway universal managed-deploy runner (stdlib only).

Dual-channel real-time progress sync:
1. HTTP callback -> POST <gateway>/_deploy/api/managed/<projectKey>/stage
2. Structured stdout -> [ALLHARNESS_STAGE] <stage> <pct> <message>
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
CFG_PATH = Path(__file__).resolve().with_name("deploy.json")


def load_cfg() -> dict:
    if CFG_PATH.is_file():
        return json.loads(CFG_PATH.read_text(encoding="utf-8"))
    return {}


def load_token() -> tuple[str, str]:
    env_key = (os.environ.get("ALLHARNESS_DEPLOY_KEY") or "").strip()
    if env_key:
        return "X-AllHarness-Deploy-Key", env_key
    maint = (os.environ.get("ALLHARNESS_KEY") or "").strip()
    if maint:
        return "X-Maintenance-Key", maint
    tok_file = ROOT / ".allharness" / "gateway-token"
    if tok_file.is_file():
        try:
            doc = json.loads(tok_file.read_text(encoding="utf-8"))
            tok = str(doc.get("token") or "").strip()
            if tok:
                return "X-Project-Token", tok
        except Exception:
            pass
    return "", ""


def report_stage(cfg: dict, stage: str, pct: int, message: str, *, status: str = "running", maintenance: bool | None = None, task_id: int | None = None) -> None:
    print(f"[ALLHARNESS_STAGE] {stage} {pct} {message}", flush=True)
    gateway = str(cfg.get("gateway") or "").rstrip("/")
    key = str(cfg.get("projectKey") or "").strip()
    if not gateway or not key:
        return
    body = {"stage": stage, "pct": int(pct), "message": message, "status": status}
    if maintenance is not None:
        body["maintenance"] = bool(maintenance)
    if task_id:
        body["taskId"] = int(task_id)
    headers = {"Content-Type": "application/json; charset=utf-8"}
    h_name, h_val = load_token()
    if h_name and h_val:
        headers[h_name] = h_val
    req = Request(
        f"{gateway}/_deploy/api/managed/{key}/stage",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urlopen(req, timeout=4.0) as resp:
            resp.read(64)
    except Exception:
        pass


def run_cmd(cmd: str) -> int:
    if not cmd:
        return 0
    print(f"$ {cmd}", flush=True)
    proc = subprocess.run(
        cmd,
        shell=True,
        cwd=str(ROOT),
        creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0),
    )
    return int(proc.returncode)


def probe_http(host: str, port: int, path: str) -> bool:
    if not host or port <= 0:
        return True
    p = path if str(path).startswith("/") else f"/{path}"
    conn = None
    try:
        conn = HTTPConnection(host, int(port), timeout=2.5)
        conn.request("GET", p)
        resp = conn.getresponse()
        resp.read(128)
        return resp.status < 500
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def main() -> int:
    ap = argparse.ArgumentParser(description="AllHarness Managed Deploy Runner")
    ap.add_argument("--restart-only", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--task-id", type=int, default=0)
    ap.add_argument("--wrap", default="", help="Wrap an existing shell command with gateway stage reporting")
    args = ap.parse_args()
    cfg = load_cfg()
    tid = args.task_id or (int(os.environ.get("ALLHARNESS_TASK_ID") or 0) or None)

    report_stage(cfg, "preflight", 8, "检查配置与工作目录", status="running", task_id=tid)
    if args.dry_run:
        for code, pct, msg in (
            ("preflight", 12, "预检通过 (dry-run)"),
            ("build", 40, "跳过构建 (dry-run)"),
            ("stop", 58, "模拟停服 (dry-run)"),
            ("start", 75, "模拟启服 (dry-run)"),
            ("healthcheck", 90, "模拟探活通过 (dry-run)"),
            ("verify", 96, "模拟验证通过 (dry-run)"),
            ("done", 100, "托管发布演练完成"),
        ):
            report_stage(cfg, code, pct, msg, status="done", maintenance=code in ("stop", "start", "healthcheck"), task_id=tid)
            time.sleep(0.1)
        return 0

    report_stage(cfg, "preflight", 12, "预检通过", status="done", task_id=tid)
    try:
        if args.wrap:
            report_stage(cfg, "build", 35, "执行托管包装命令", status="running", maintenance=True, task_id=tid)
            if run_cmd(args.wrap) != 0:
                raise RuntimeError("包装命令执行失败")
        else:
            if not args.restart_only and cfg.get("buildCmd"):
                report_stage(cfg, "build", 32, "正在编译构建", status="running", task_id=tid)
                if run_cmd(str(cfg["buildCmd"])) != 0:
                    raise RuntimeError("构建命令执行失败")
                report_stage(cfg, "build", 45, "编译构建完成", status="done", task_id=tid)
            else:
                report_stage(cfg, "build", 40, "跳过构建阶段", status="skipped", task_id=tid)

            report_stage(cfg, "stop", 55, "进入维护态并停止旧实例", status="running", maintenance=True, task_id=tid)
            if cfg.get("stopCmd"):
                if run_cmd(str(cfg["stopCmd"])) != 0:
                    raise RuntimeError("停服命令执行失败")
            report_stage(cfg, "stop", 62, "停服阶段完成", status="done" if cfg.get("stopCmd") else "skipped", maintenance=True, task_id=tid)

            report_stage(cfg, "start", 72, "正在启动新版本服务", status="running", maintenance=True, task_id=tid)
            start_cmd = str(cfg.get("restartCmd") or cfg.get("startCmd") or "").strip()
            if start_cmd:
                if run_cmd(start_cmd) != 0:
                    raise RuntimeError("启服命令执行失败")
            report_stage(cfg, "start", 80, "服务启动命令完成", status="done" if start_cmd else "skipped", maintenance=True, task_id=tid)

        host = str(cfg.get("upstreamHost") or "127.0.0.1")
        port = int(cfg.get("upstreamPort") or 0)
        hpath = str(cfg.get("healthPath") or "/health")
        timeout = int(cfg.get("healthTimeoutSec") or 90)
        need_ok = max(1, min(3, int(cfg.get("autoVerifySec") or 2)))
        if port > 0:
            report_stage(cfg, "healthcheck", 86, f"轮询健康检查 {host}:{port}{hpath}", status="running", maintenance=True, task_id=tid)
            deadline = time.time() + timeout
            ok_cnt = 0
            while time.time() <= deadline:
                if probe_http(host, port, hpath):
                    ok_cnt += 1
                    if ok_cnt >= need_ok:
                        break
                else:
                    ok_cnt = 0
                time.sleep(1.0)
            else:
                raise RuntimeError(f"健康探活超时 ({timeout}s)")
            report_stage(cfg, "healthcheck", 92, "健康探活通过", status="done", maintenance=True, task_id=tid)
        else:
            report_stage(cfg, "healthcheck", 90, "未配置探活端口，跳过", status="skipped", maintenance=False, task_id=tid)

        report_stage(cfg, "verify", 96, "确认服务恢复并退出维护态", status="done", maintenance=False, task_id=tid)
        report_stage(cfg, "done", 100, "发布完成，服务已恢复", status="done", maintenance=False, task_id=tid)
        return 0
    except Exception as exc:
        report_stage(cfg, "verify", 100, f"发布失败: {exc}", status="failed", maintenance=False, task_id=tid)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
'''

        ps1_script = (
            "$ErrorActionPreference = 'Stop'\n"
            "$Root = Split-Path -Parent $PSScriptRoot\n"
            "python (Join-Path $Root '.allharness\\gateway_deploy.py') @args\n"
        )
        sh_script = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "ROOT=\"$(cd \"$(dirname \"$0\")/..\" && pwd)\"\n"
            "exec python3 \"$ROOT/.allharness/gateway_deploy.py\" \"$@\"\n"
        )

        cfg_path.write_text(json.dumps(cfg_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        py_path.write_text(py_script, encoding="utf-8")
        ps1_path.write_text(ps1_script, encoding="utf-8")
        sh_path.write_text(sh_script, encoding="utf-8")
        if os.name == "posix":
            for p in (py_path, sh_path):
                try:
                    os.chmod(p, 0o755)
                except OSError:
                    pass

        injected_files = [
            ".allharness/deploy.json",
            ".allharness/gateway_deploy.py",
            "scripts/gateway-deploy.ps1",
            "scripts/gateway-deploy.sh",
        ]
        conf_res = mgr.configure(
            key,
            {
                "displayName": eff_name,
                "rootPath": str(path),
                "stack": detected["stack"],
                "upstreamHost": eff_host,
                "upstreamPort": eff_port,
                "healthPath": eff_health,
                "proxyPort": eff_proxy,
                "deployScript": ".allharness/gateway_deploy.py",
                "buildCmd": eff_build,
                "stopCmd": eff_stop,
                "startCmd": eff_start,
                "restartCmd": eff_restart,
                "scriptInjectedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                "injectedFiles": injected_files,
                "enabled": True,
            },
        )
        return {
            "ok": True,
            "projectKey": key,
            "rootPath": str(path),
            "files": injected_files,
            "profile": conf_res.get("profile"),
            "pageUrl": f"/_deploy/page/{key}",
            "statusUrl": f"/_deploy/status/{key}",
            "eventsUrl": f"/_deploy/events/{key}",
            "message": "已注入通用网关托管发布脚本并同步启用托管流水线",
        }

    # ----------------------------------------------------------- skills ----
    def _registered_project_roots(self) -> list[Path]:
        rows = self.storage.list_projects()
        return [Path(row["rootPath"]) for row in rows if row.get("rootPath")]

    def _project_key_for_root(self, root: Path) -> str:
        root_text = str(root).lower()
        for row in self.storage.list_projects():
            if str(row.get("rootPath") or "").lower() == root_text:
                return row.get("key") or norm_project_key(root.name)
        return norm_project_key(root.name)

    def _skill_roots(self, project_roots: list[Path]) -> list[dict[str, Any]]:
        roots: list[dict[str, Any]] = []
        roots.extend(_user_skill_roots())
        seen = set()
        for spec in roots:
            try:
                seen.add(str(spec["root"].resolve()).lower())
            except OSError:
                seen.add(str(spec["root"]).lower())

        def add_project_root(path: Path, harness: str, label: str, project_key: str) -> None:
            try:
                if not path.is_dir():
                    return
                key = str(path.resolve()).lower()
            except OSError:
                return
            if key in seen:
                return
            seen.add(key)
            roots.append({"root": path, "harness": harness, "clientLabel": label,
                          "origin": "project", "projectKey": project_key})

        for project in project_roots:
            project_key = self._project_key_for_root(project)
            for rel, harness, label in PROJECT_SKILL_ROOTS:
                add_project_root(project / rel, harness, label, project_key)
            try:
                children = sorted(project.iterdir(), key=lambda x: x.name.lower())
            except OSError:
                continue
            for child in children:
                if child.name.lower() in _DISCOVERY_SKIP_PARTS:
                    continue
                try:
                    if child.is_dir() and (child / "skills").is_dir():
                        harness = _owner_key(child.name)
                        add_project_root(child / "skills", harness, _client_label(harness, child.name), project_key)
                except OSError:
                    continue

        try:
            custom_roots = self.storage.list_custom_skill_roots()
        except Exception:
            custom_roots = []
        for crow in custom_roots:
            raw = str(crow.get("rootPath") or "").strip()
            if not raw:
                continue
            cpath = Path(raw)
            try:
                if not cpath.is_dir():
                    continue
                ckey = str(cpath.resolve()).lower()
            except OSError:
                continue
            if ckey in seen:
                continue
            seen.add(ckey)
            ch = canonical_harness(crow.get("harness") or "custom")
            cl = str(crow.get("clientLabel") or cpath.name or ch)
            roots.append({
                "root": cpath,
                "harness": ch,
                "clientLabel": cl,
                "origin": "custom",
                "projectKey": "",
                "rootId": crow.get("id") or "",
            })
        return roots

    def _skill_dir_path(self, raw: str) -> tuple[Path | None, str]:
        text = str(raw or "").strip().strip('"')
        if not text:
            return None, "Skills 目录不能为空"
        path = Path(text).expanduser()
        if not path.is_absolute():
            path = self.repo_root / path
        try:
            path = path.resolve()
        except OSError as exc:
            return None, f"目录无法解析: {exc}"
        if not path.is_dir():
            return None, f"目录不存在或不是文件夹: {path}"
        if path.parent == path or len(path.parts) <= 1:
            return None, "不能把磁盘根目录导入为 Skills 目录"
        try:
            if path == Path.home().resolve():
                return None, "不能把用户 home 根目录导入为 Skills 目录"
        except OSError:
            pass
        norm_lower = str(path).replace("\\", "/").lower()
        for blocked in ("/.ssh", "/.aws", "/.gnupg", "/backend/.keys"):
            if blocked in norm_lower:
                return None, "敏感配置/凭证目录不允许导入"
        return path, ""

    def _custom_roots_with_counts(self, skill_roots: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        try:
            custom_rows = self.storage.list_custom_skill_roots()
        except Exception:
            return []
        if not custom_rows:
            return []
        counts_by_path: dict[str, int] = {}
        for info in skill_roots or []:
            counts_by_path[str(info.get("root") or "").replace("\\", "/").rstrip("/").lower()] = int(info.get("skillCount") or 0)
        out: list[dict[str, Any]] = []
        for row in custom_rows:
            item = dict(row)
            key = str(row.get("rootPath") or "").replace("\\", "/").rstrip("/").lower()
            if key in counts_by_path:
                item["skillCount"] = counts_by_path[key]
            else:
                res = self.storage.query_skills(root_path=row.get("rootPath") or "", page=1, page_size=1)
                item["skillCount"] = int(res.get("total") or 0)
            out.append(item)
        return out

    def import_skill_dir(self, raw_path: str, label: str = "", harness: str = "", actor: str = "") -> dict[str, Any]:
        path, error = self._skill_dir_path(raw_path)
        if error or path is None:
            return {"ok": False, "error": error or "目录无效"}
        h_raw = str(harness or "").strip()
        h = canonical_harness(h_raw) if h_raw and h_raw.lower() != "custom" else "custom"
        lbl = str(label or "").strip()[:120] or path.name
        root_row = self.storage.upsert_custom_skill_root(str(path), harness=h, client_label=lbl, created_by=actor)

        to_upsert: list[dict[str, Any]] = []
        for spath, st in _iter_skill_entries(path):
            parsed = _parse_skill(spath)
            if not parsed["text"]:
                continue
            source = str(spath)
            sid = hashlib.sha1((h + "|" + source.lower()).encode("utf-8", "replace")).hexdigest()[:20]
            to_upsert.append({
                "id": sid,
                "harness": h,
                "clientLabel": lbl,
                "name": parsed["name"],
                "description": parsed["description"],
                "sourcePath": source,
                "origin": "custom",
                "projectKey": "",
                "sizeBytes": int(st.st_size),
                "mtimeNs": int(st.st_mtime_ns),
                "sha256": hashlib.sha256(parsed["text"].encode("utf-8", "replace")).hexdigest(),
            })
        if to_upsert:
            self.storage.bulk_upsert_skills(to_upsert)
        self._scan_cache["at"] = 0.0
        return {
            "ok": True,
            "root": root_row,
            "skillsScanned": len(to_upsert),
            "message": f"已导入目录 {lbl}（发现 {len(to_upsert)} 个 skills）",
        }

    def remove_skill_dir(self, root_id_or_path: str) -> dict[str, Any]:
        removed = self.storage.delete_custom_skill_root(root_id_or_path)
        if not removed:
            return {"ok": False, "error": "自定义目录不存在"}
        self._scan_cache["at"] = 0.0
        cached = self._scan_cache.get("data")
        if isinstance(cached, dict) and isinstance(cached.get("skillRoots"), list):
            rem_norm = str(removed.get("rootPath") or "").replace("\\", "/").rstrip("/").lower()
            cached["skillRoots"] = [
                r for r in cached["skillRoots"]
                if str(r.get("root") or "").replace("\\", "/").rstrip("/").lower() != rem_norm
            ]
        return {"ok": True, "removed": removed, "message": "已移除自定义 Skills 目录"}

    def _trigger_bg_scan(self) -> None:
        if self._bg_scanning:
            return
        self._bg_scanning = True

        def _worker() -> None:
            try:
                self.scan_skills(force=True)
            except Exception:
                pass
            finally:
                self._bg_scanning = False

        t = threading.Thread(target=_worker, name="hub-skills-swr", daemon=True)
        t.start()

    def warm_cache_async(self) -> None:
        self._trigger_bg_scan()

    def scan_skills(
        self,
        force: bool = False,
        extra_project_roots: list[Path] | None = None,
        *,
        page: int | None = None,
        page_size: int = 50,
        q: str = "",
        harness: str = "",
        origin: str = "",
        project_key: str = "",
        root_path: str = "",
        shared: bool | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        cached = self._scan_cache.get("data")
        has_query = page is not None or bool(q) or bool(harness) or bool(origin) or bool(project_key) or bool(root_path) or (shared is not None)

        if not force and cached is not None and now - float(self._scan_cache.get("at") or 0) < 60:
            custom_roots = self._custom_roots_with_counts(cached.get("skillRoots"))
            if has_query:
                res = self.storage.query_skills(
                    shared=shared, harness=harness, project_key=project_key, origin=origin,
                    root_path=root_path, q=q, page=page or 1, page_size=page_size, include_content=False,
                )
                return {**cached, **res, "customRoots": custom_roots, "scanning": self._bg_scanning}
            rows = self.storage.list_skills(include_content=False)
            facets_res = self.storage.query_skills(page=1, page_size=1, include_content=False)
            return {
                **cached,
                "items": rows,
                "total": len(rows),
                "totalAll": facets_res.get("totalAll", len(rows)),
                "sharedCount": facets_res.get("sharedCount", sum(1 for r in rows if r.get("shared"))),
                "localCount": facets_res.get("localCount", 0),
                "harnessFacets": facets_res.get("harnessFacets", []),
                "originFacets": facets_res.get("originFacets", {}),
                "customRoots": custom_roots,
                "scanning": self._bg_scanning,
            }

        if not force and not extra_project_roots:
            res = self.storage.query_skills(
                shared=shared, harness=harness, project_key=project_key, origin=origin,
                root_path=root_path, q=q, page=page or 1, page_size=page_size, include_content=False,
            )
            if int(res.get("totalAll") or 0) > 0:
                self._trigger_bg_scan()
                base = dict(cached) if isinstance(cached, dict) else {
                    "ok": True,
                    "clients": self._get_detected_clients([], force=False),
                    "extraOwners": [],
                    "skillRoots": [],
                    "detectedClients": 0,
                    "errors": [],
                    "scannedAt": "",
                }
                custom_roots = self._custom_roots_with_counts(base.get("skillRoots"))
                if has_query:
                    return {**base, **res, "customRoots": custom_roots, "scanning": True}
                rows = self.storage.list_skills(include_content=False)
                return {
                    **base,
                    **res,
                    "items": rows,
                    "total": len(rows),
                    "customRoots": custom_roots,
                    "scanning": True,
                }

        with self._scan_lock:
            now = time.time()
            cached = self._scan_cache.get("data")
            if not force and cached is not None and now - float(self._scan_cache.get("at") or 0) < 60:
                custom_roots = self._custom_roots_with_counts(cached.get("skillRoots"))
                if has_query:
                    res = self.storage.query_skills(
                        shared=shared, harness=harness, project_key=project_key, origin=origin,
                        root_path=root_path, q=q, page=page or 1, page_size=page_size, include_content=False,
                    )
                    return {**cached, **res, "customRoots": custom_roots, "scanning": False}
                rows = self.storage.list_skills(include_content=False)
                return {**cached, "items": rows, "total": len(rows), "customRoots": custom_roots, "scanning": False}

            project_roots = self._registered_project_roots()
            for root in extra_project_roots or []:
                if all(str(root).lower() != str(p).lower() for p in project_roots):
                    project_roots.append(root)
            errors: list[str] = []
            root_specs = self._skill_roots(project_roots)
            existing = self.storage.list_skill_fingerprints()

            def _scan_one_root(spec: dict[str, Any]) -> tuple[str, int, set[str], list[dict[str, Any]]]:
                r_key = str(spec["root"]).lower()
                spec_harness = canonical_harness(spec["harness"])
                spec_label = str(spec["clientLabel"] or "")
                spec_origin = str(spec["origin"] or "user")
                spec_proj = str(spec.get("projectKey") or "")
                count = 0
                local_seen: set[str] = set()
                local_upsert: list[dict[str, Any]] = []
                for path, st in _iter_skill_entries(spec["root"]):
                    count += 1
                    source = str(path)
                    sid = hashlib.sha1((spec_harness + "|" + source.lower()).encode("utf-8", "replace")).hexdigest()[:20]
                    local_seen.add(sid)
                    prev = existing.get(sid)
                    mtime_ns = int(st.st_mtime_ns)
                    size = int(st.st_size)
                    if (
                        prev is not None
                        and prev.get("available")
                        and prev.get("mtimeNs") == mtime_ns
                        and prev.get("sizeBytes") == size
                        and prev.get("harness") == spec_harness
                        and prev.get("clientLabel") == spec_label
                        and prev.get("origin") == spec_origin
                        and prev.get("projectKey") == spec_proj
                    ):
                        continue
                    parsed = _parse_skill(path)
                    if not parsed["text"]:
                        local_seen.discard(sid)
                        continue
                    local_upsert.append({
                        "id": sid,
                        "harness": spec_harness,
                        "clientLabel": spec_label,
                        "name": parsed["name"],
                        "description": parsed["description"],
                        "sourcePath": source,
                        "origin": spec_origin,
                        "projectKey": spec_proj,
                        "sizeBytes": size,
                        "mtimeNs": mtime_ns,
                        "sha256": hashlib.sha256(parsed["text"].encode("utf-8", "replace")).hexdigest(),
                    })
                return r_key, count, local_seen, local_upsert

            root_counts: dict[str, int] = {str(spec["root"]).lower(): 0 for spec in root_specs}
            seen_ids: set[str] = set()
            to_upsert: list[dict[str, Any]] = []
            if root_specs:
                workers = min(6, max(1, len(root_specs)))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for r_key, cnt, local_seen, local_upsert in pool.map(_scan_one_root, root_specs):
                        root_counts[r_key] = cnt
                        seen_ids.update(local_seen)
                        to_upsert.extend(local_upsert)
            if to_upsert:
                self.storage.bulk_upsert_skills(to_upsert)
            try:
                self.storage.mark_missing_skills(seen_ids)
            except Exception as exc:
                errors.append(f"mark missing: {exc}")

            root_infos = [{
                "root": str(spec["root"]), "harness": spec["harness"],
                "clientLabel": spec["clientLabel"], "origin": spec["origin"],
                "projectKey": spec.get("projectKey") or "",
                "rootId": spec.get("rootId") or "",
                "skillCount": root_counts.get(str(spec["root"]).lower(), 0),
            } for spec in root_specs]
            detected = self._get_detected_clients(root_specs, force=force)
            custom_roots = self._custom_roots_with_counts(root_infos)
            facets_res = self.storage.query_skills(page=1, page_size=1, include_content=False)
            data: dict[str, Any] = {
                "ok": True,
                "scanned": len(seen_ids),
                "updated": len(to_upsert),
                "clients": detected,
                "extraOwners": _dynamic_skill_owners(root_specs),
                "skillRoots": root_infos,
                "customRoots": custom_roots,
                "detectedClients": sum(1 for x in detected if x.get("detected")),
                "errors": errors,
                "scannedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                "totalAll": facets_res.get("totalAll", len(seen_ids)),
                "sharedCount": facets_res.get("sharedCount", 0),
                "localCount": facets_res.get("localCount", 0),
                "harnessFacets": facets_res.get("harnessFacets", []),
                "originFacets": facets_res.get("originFacets", {}),
                "scanning": False,
            }
            self._scan_cache = {"at": time.time(), "data": data}
            if has_query:
                res = self.storage.query_skills(
                    shared=shared, harness=harness, project_key=project_key, origin=origin,
                    root_path=root_path, q=q, page=page or 1, page_size=page_size, include_content=False,
                )
                return {**data, **res, "customRoots": custom_roots}
            rows = self.storage.list_skills(include_content=False)
            return {**data, "items": rows, "total": len(rows)}

    def browse_directories(self, raw_path: str = "", limit: int = 220, mode: str = "project") -> dict[str, Any]:
        """List folders for the cockpit's local project/skills picker.

        This exposes directory names only, is capped, and refuses well-known
        credential/config roots. It is meant for the local operator console,
        not as a general filesystem API.
        """
        text = str(raw_path or "").strip().strip('"')
        path = Path(text).expanduser() if text else Path.home()
        if not path.is_absolute():
            path = self.repo_root / path
        try:
            path = path.resolve()
        except OSError as exc:
            return {"ok": False, "error": f"目录无法解析: {exc}"}
        if not path.is_dir():
            return {"ok": False, "error": f"目录不存在或不是文件夹: {path}"}
        home = Path.home()
        sensitive = [home / ".ssh", home / ".aws", home / ".gnupg", self.repo_root / "backend" / ".keys"]
        if str(mode or "").lower() != "skill":
            sensitive.append(home / ".config" / "opencode")
        for root in sensitive:
            try:
                blocked = root.resolve()
            except OSError:
                continue
            if path == blocked or _is_within(path, blocked):
                return {"ok": False, "error": "敏感配置/凭证目录不允许浏览"}
        try:
            children = list(path.iterdir())
        except OSError as exc:
            return {"ok": False, "error": f"目录不可读: {exc}"}
        dirs = []
        has_skills = (path / "SKILL.md").is_file()
        for child in children:
            try:
                if child.is_dir():
                    dirs.append({"name": child.name, "path": str(child)})
                    if not has_skills and (child / "SKILL.md").is_file():
                        has_skills = True
            except OSError:
                continue
        dirs.sort(key=lambda x: x["name"].lower())
        try:
            limit = max(20, min(400, int(limit)))
        except (TypeError, ValueError):
            limit = 220
        shortcuts = [{"name": "Home", "path": str(home)}, {"name": "Workspace", "path": str(self.repo_root)}]
        if str(mode or "").lower() == "skill":
            for cand_name, cand in ((".agents/skills", home / ".agents" / "skills"), (".claude/skills", home / ".claude" / "skills"), (".gemini", home / ".gemini")):
                if cand.is_dir():
                    shortcuts.append({"name": cand_name, "path": str(cand)})
        try:
            for row in self.storage.list_projects()[:6]:
                root_path = str(row.get("rootPath") or "")
                if root_path and Path(root_path).is_dir() and all(x["path"].lower() != root_path.lower() for x in shortcuts):
                    shortcuts.append({"name": "project: " + str(row.get("key") or Path(root_path).name), "path": root_path})
        except Exception:
            pass
        if os.name == "nt":
            for letter in "CDEFG":
                drive = Path(f"{letter}:/")
                if drive.exists():
                    shortcuts.append({"name": f"{letter}:/", "path": str(drive)})
        else:
            shortcuts.append({"name": "/", "path": "/"})
        if str(mode or "").lower() == "skill":
            importable, import_error = self._skill_dir_path(str(path))
        else:
            importable, import_error = self._project_path(str(path))
        return {"ok": True, "path": str(path), "parent": "" if path.parent == path else str(path.parent),
                "entries": dirs[:limit], "totalDirs": len(dirs), "truncated": len(dirs) > limit,
                "shortcuts": shortcuts[:10], "canImport": bool(importable),
                "importError": "" if importable else import_error, "hasSkills": has_skills}

    def get_skill_detail(self, skill_id: str) -> dict[str, Any]:
        row = self.storage.get_skill(str(skill_id or ""), include_content=True)
        if not row:
            return {"ok": False, "error": "skill 不存在"}
        content = _read_limited(Path(row["sourcePath"]), MAX_SKILL_CHARS * 2)[:MAX_SKILL_CHARS]
        if not content:
            content = str(row.get("content") or "")
        return {"ok": True, "skill": {**row, "content": content}}

    def set_skill_shared(self, skill_id: str, shared: bool, actor: str = "") -> dict[str, Any]:
        row = self.storage.get_skill(str(skill_id or ""))
        if not row:
            return {"ok": False, "error": "skill 不存在，请先重新扫描"}
        content = ""
        if shared:
            content = _read_limited(Path(row["sourcePath"]), MAX_SKILL_CHARS * 2)[:MAX_SKILL_CHARS]
            if not content:
                return {"ok": False, "error": "skill 文件当前不可读，不能共享"}
        out = self.storage.set_skill_shared(row["id"], bool(shared), content=content, actor=actor)
        return {"ok": True, "skill": out, "message": "已共享到跨项目上下文" if shared else "已取消共享"}

    def set_project_skill_shared(
        self,
        skill_id: str = "",
        *,
        shared: bool,
        project_key: str = "",
        rel_path: str = "",
        allowed_projects: list[str] | tuple[str, ...] | None = None,
        actor: str = "",
        refresh_if_missing: bool = True,
        policy_check: Any = None,
    ) -> dict[str, Any]:
        """Controlled operator-only toggle for sharing skills inside Git-managed registered projects."""
        sid = str(skill_id or "").strip()
        rel_raw = str(rel_path or "").strip().replace("\\", "/")
        proj_arg = norm_project_key(project_key) if str(project_key or "").strip() else ""
        if not sid and not rel_raw:
            return {"ok": False, "error": "请提供技能 id 或项目内相对路径 path"}
        if rel_raw:
            p_rel = Path(rel_raw)
            if p_rel.is_absolute() or ".." in p_rel.parts:
                return {"ok": False, "error": "项目技能 path 必须为项目内合法相对路径"}

        def _find_candidate() -> dict[str, Any] | None:
            if sid:
                return self.storage.get_skill(sid, include_content=False)
            if not proj_arg:
                return None
            proj_row_c = self.storage.get_project(proj_arg)
            if not proj_row_c or not proj_row_c.get("rootPath"):
                return None
            proj_root_c = Path(proj_row_c["rootPath"]).resolve()
            cand_target = (proj_root_c / rel_raw.strip("/")).resolve()
            if not _is_within(cand_target, proj_root_c):
                return None
            cand_norm = os.path.normcase(str(cand_target))
            rows = self.storage.list_skills(include_content=False)
            for item in rows:
                if str(item.get("origin") or "").strip().lower() != "project":
                    continue
                if str(item.get("projectKey") or "").strip() != proj_arg:
                    continue
                try:
                    item_norm = os.path.normcase(str(Path(str(item.get("sourcePath") or "")).resolve()))
                except OSError:
                    continue
                if item_norm == cand_norm:
                    return item
            return None

        row = _find_candidate()
        if row is None and refresh_if_missing:
            self.scan_skills(force=True)
            row = _find_candidate()
        if not row:
            return {
                "ok": False,
                "error": "未找到目标项目技能，请先确认 SKILL.md 位于项目的技能目录（如 .agents/skills/<name>/SKILL.md）",
            }

        if str(row.get("origin") or "").strip().lower() != "project":
            return {
                "ok": False,
                "error": "仅允许通过受控接口切换 Git 纳管项目内技能（origin='project'）的共享状态，禁止操作本机私有或自定义技能目录",
            }

        row_proj_key = str(row.get("projectKey") or "").strip()
        proj_row = self.storage.get_project(row_proj_key) if row_proj_key else None
        if not row_proj_key or not proj_row or not proj_row.get("rootPath"):
            return {"ok": False, "error": f"技能所属项目 '{row_proj_key or 'unknown'}' 未注册或缺少根目录"}
        if proj_arg and proj_arg != row_proj_key:
            return {"ok": False, "error": f"技能 '{row['id']}' 属于项目 '{row_proj_key}'，与指定项目 '{proj_arg}' 不匹配"}
        allowed_list = [str(p).strip() for p in (allowed_projects or []) if str(p).strip()]
        if allowed_list and row_proj_key not in allowed_list:
            return {"ok": False, "error": f"当前 MCP 密钥无权操作项目 '{row_proj_key}' 的技能"}
        if callable(policy_check):
            pol_err = str(policy_check(row_proj_key) or "").strip()
            if pol_err:
                return {"ok": False, "error": pol_err}

        proj_root = Path(proj_row["rootPath"]).resolve()
        if not (proj_root / ".git").exists():
            return {"ok": False, "error": f"项目 '{row_proj_key}' 不是 Git 纳管仓库，拒绝共享其技能"}

        src_raw = Path(str(row.get("sourcePath") or ""))
        if src_raw.is_symlink():
            return {"ok": False, "error": "拒绝共享符号链接技能文件"}
        raw_abs = os.path.abspath(str(src_raw))
        root_abs = os.path.abspath(str(proj_root))
        rel_lex = ""
        try:
            if os.path.commonpath([os.path.normcase(raw_abs), os.path.normcase(root_abs)]) == os.path.normcase(root_abs):
                rel_lex_p = Path(raw_abs).relative_to(root_abs)
                if ".." not in rel_lex_p.parts:
                    rel_lex = rel_lex_p.as_posix()
                    cur_seg = proj_root
                    for part in rel_lex_p.parts:
                        cur_seg = cur_seg / part
                        if cur_seg.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(str(cur_seg))):
                            return {"ok": False, "error": "技能路径包含符号链接，拒绝越界共享"}
        except ValueError:
            rel_lex = ""

        from . import mcp_fs
        if not shared and not src_raw.exists() and rel_lex:
            denied_reason = mcp_fs._is_denied_rel(rel_lex)
            if denied_reason:
                return {"ok": False, "error": f"技能路径命中敏感目录限制: {denied_reason}"}
            res = self.set_skill_shared(row["id"], False, actor=actor)
            if not res.get("ok"):
                return res
            return {**res, "projectKey": row_proj_key, "origin": "project", "shared": False, "relPath": rel_lex}

        try:
            src_path = src_raw.resolve()
        except OSError:
            return {"ok": False, "error": "无法解析技能文件路径"}
        if not _is_within(src_path, proj_root) or (bool(shared) and not src_path.is_file()):
            return {"ok": False, "error": "技能文件不在项目目录内或不存在"}

        rel_posix = src_path.relative_to(proj_root).as_posix()
        denied_reason = mcp_fs._is_denied_rel(rel_posix)
        if denied_reason:
            return {"ok": False, "error": f"技能路径命中敏感目录限制: {denied_reason}"}

        res = self.set_skill_shared(row["id"], bool(shared), actor=actor)
        if not res.get("ok"):
            return res
        return {
            **res,
            "projectKey": row_proj_key,
            "origin": "project",
            "shared": bool(shared),
            "relPath": rel_posix,
        }

    def set_skills_shared_bulk(self, skill_ids: list[str], shared: bool, actor: str = "") -> dict[str, Any]:
        entries: list[tuple[str, bool, str]] = []
        for raw_id in skill_ids or []:
            sid = str(raw_id or "").strip()
            if not sid:
                continue
            row = self.storage.get_skill(sid, include_content=False)
            if not row:
                continue
            content = ""
            if shared:
                content = _read_limited(Path(row["sourcePath"]), MAX_SKILL_CHARS * 2)[:MAX_SKILL_CHARS]
                if not content:
                    continue
            entries.append((sid, bool(shared), content))
        updated = self.storage.set_skills_shared_bulk(entries, actor=actor)
        return {
            "ok": True,
            "updated": updated,
            "shared": bool(shared),
            "message": f"已批量{'共享' if shared else '取消共享'} {updated} 个 skills",
        }

    # -------------------------------------------------------- MCP errors ---
    def report_mcp_error(self, payload: dict[str, Any], actor: str = "") -> dict[str, Any]:
        server = str(payload.get("server") or payload.get("serverName") or "").strip()[:160]
        error = str(payload.get("error") or payload.get("errorText") or "").strip()[:4000]
        if not error:
            return {"ok": False, "error": "error 必填：请给 MCP 报错摘要"}
        row = self.storage.report_mcp_error({
            "harness": canonical_harness(str(payload.get("harness") or "")),
            "projectKey": norm_project_key(str(payload.get("project") or "")),
            "server": server,
            "error": error,
            "context": str(payload.get("context") or "")[:2000],
            "solution": str(payload.get("solution") or "")[:4000],
            "reportedBy": actor or str(payload.get("reportedBy") or "")[:80],
            "shared": bool(payload.get("shared")),
        })
        return {"ok": True, "item": row, "message": "MCP 报错已登记" + ("并共享" if row.get("shared") else "")}

    def set_mcp_error_shared(self, error_id: Any, shared: bool, solution: str = "", actor: str = "") -> dict[str, Any]:
        try:
            eid = int(error_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "无效 MCP 报错 ID"}
        row = self.storage.set_mcp_error_shared(eid, bool(shared), solution=solution, actor=actor)
        if not row:
            return {"ok": False, "error": "MCP 报错不存在"}
        return {"ok": True, "item": row, "message": "已共享到跨项目上下文" if shared else "已取消共享"}

    # ----------------------------------------------------- shared context --
    def shared_context(
        self,
        project: str = "",
        harness: str = "",
        include_content: bool = True,
        include_clients: bool = True,
    ) -> dict[str, Any]:
        key = norm_project_key(project)
        row = self.storage.get_project(key) if key else None
        skills = self.storage.list_skills(shared=True, include_content=bool(include_content))
        if not include_content:
            skills = [
                {**{k: v for k, v in s.items() if k != "content"}, "contentOmitted": True}
                for s in skills
            ]
        errors = self.storage.list_mcp_errors(shared=True)
        try:
            from . import notices_store
            active_notices = notices_store.list_active_notices(self.storage, project=key)
        except Exception:
            active_notices = []
        rules = [
            "Claim files via task_claim or allharness before editing; finish with task_close.",
            "When a task matches a shared skill's description, invoke it yourself: read the SKILL.md at its sourcePath and follow it, after verifying it applies to the current harness.",
            "Prefer existing shared MCP-error fixes before rediscovering failures.",
            "Don't reinvent the wheel: before building non-trivial capabilities from scratch, research top open-source projects and prefer integrating, distilling core designs, or adapting/optimizing proven routes within project dependency and license boundaries.",
            "Never expose gateway tokens, credentials, cookies, SSH keys, or production data.",
        ]
        if active_notices:
            notice_rules = [
                f"[ACTIVE NOTICE · {str(n.get('level') or 'warn').upper()} · until {n.get('expiresAtIso') or ''}] {n.get('content') or ''}"
                for n in active_notices
            ]
            rules = notice_rules + rules
        projects_summary: list[dict[str, Any]] = []
        try:
            from types import SimpleNamespace
            from . import project_ai_context

            board_proxy = SimpleNamespace(
                hub=self,
                storage=self.storage,
                repo_root=self.repo_root,
                default_project=self.default_project,
            )
            projects_summary = [
                {
                    "key": p.get("key"),
                    "label": p.get("label"),
                    "stack": p.get("stack"),
                    "running": bool(p.get("running")),
                    "openUrl": p.get("openUrl") or "",
                }
                for p in project_ai_context.list_active_projects(board_proxy, include_runtime=True, include_paths=False)
            ]
        except Exception:
            projects_summary = []
        out: dict[str, Any] = {
            "ok": True,
            "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            "project": row or ({"key": key, "label": key} if key else {"key": self.default_project, "label": self.default_label}),
            "projects": projects_summary,
            "requestedHarness": canonical_harness(harness),
            "gateway": self.gateway_url,
            "cli": "allharness",
            "activeNotices": active_notices,
            "sharedSkills": skills,
            "sharedMcpErrors": errors,
            "kb": {
                "briefUrl": f"{self.gateway_url}/_board/api/kb/brief?project={key or self.default_project}",
                "searchUrl": f"{self.gateway_url}/_board/api/kb/search?project={key or self.default_project}",
            },
            "rules": rules,
        }
        if include_clients:
            out["clients"] = self.clients()
        return out
