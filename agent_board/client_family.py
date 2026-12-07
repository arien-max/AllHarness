"""Product identity shared by task filters and the native conversation pool."""
import re


_CLIENT_ALIASES = {
    "codex": ("codex", "codex-cli", "chatgpt", "openai-codex"),
    "devin": ("devin", "devin-cli"),
    "opencode": ("opencode", "opencode-cli", "open-code"),
    "antigravity": ("antigravity", "antigravity-cli", "agy", "google-antigravity"),
    "claude-code": ("claude-code", "claude", "claudecode"),
    "gemini-cli": ("gemini-cli", "gemini"),
    "aider": ("aider",),
    "cursor": ("cursor",),
    "windsurf": ("windsurf",),
    "trae": ("trae",),
    "copilot": ("copilot", "github-copilot"),
    "workbuddy": ("workbuddy", "work-buddy"),
    "codebuddy": ("codebuddy", "code-buddy"),
    "idea": ("idea", "intellij", "intellij-idea"),
    "deepseek-harness": ("deepseek-harness", "deepseek"),
    "mimo-harness": ("mimo-harness", "mimo"),
    "zcode": ("zcode", "z-ai", "zai", "glm"),
    "minimax-code": ("minimax-code", "mcode", "minimax"),
    "grok": ("grok", "grok-build", "xai"),
}
_ALIASES = {alias: family for family, aliases in _CLIENT_ALIASES.items() for alias in aliases}
_ACTOR_PREFIXES = tuple(sorted(_ALIASES, key=len, reverse=True))


def _normalize(value: str) -> str:
    return re.sub(r"[\s_]+", "-", str(value or "").strip().lower())


def client_family(*harnesses: str, actor: str = "") -> str:
    for harness in harnesses:
        family = _ALIASES.get(_normalize(harness))
        if family:
            return family
    # 旧任务可能没登记 harness，只有带产品前缀的执行者昵称可以作为回退线索。
    actor = _normalize(actor)
    for alias in _ACTOR_PREFIXES:
        if actor == alias or actor.startswith(alias + "-"):
            return _ALIASES[alias]
    return "other"


def family_harnesses(client: str) -> list[str]:
    fam = client_family(client)
    if fam in _CLIENT_ALIASES:
        return list(_CLIENT_ALIASES[fam])
    norm = _normalize(client)
    return [norm] if norm else []
