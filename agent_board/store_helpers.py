"""Pure path/scope/time/process helper functions split from store.py."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import time

ROOT = Path(__file__).resolve().parents[2]
MAX_SCOPE = 400
DEFAULT_PROJECT = "default"
_PROJECT_SAFE = re.compile(r"[^a-zA-Z0-9_.-]+")
_EXT_SEP = "::"

ADJ = ("amber", "brave", "bright", "calm", "cedar", "clever", "cobalt", "cosmic",
       "eager", "gentle", "indigo", "lucky", "maple", "merry", "nimble", "olive",
       "quiet", "silent", "solid", "sunny", "swift", "tidy", "witty", "bold")
ANI = ("auk", "badger", "bison", "crane", "fox", "gecko", "heron", "ibex", "koi",
       "lemur", "lynx", "magpie", "marmot", "moth", "otter", "panda", "puffin",
       "quokka", "tapir", "walrus", "yak", "finch", "mole", "newt")

try:
    from deploy_queue import impact as _impact
except Exception:  # pragma: no cover
    _impact = None

_DEPS: dict[str, list[str]] = dict(getattr(_impact, "DEPS", {}) or {}) if _impact is not None else {}

HOST = ""
try:
    import socket as _socket
    HOST = _socket.gethostname().lower()
except Exception:  # pragma: no cover
    HOST = ""


def _now() -> float:
    return time.time()


def _iso(ts) -> str | None:
    if not ts:
        return None
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def _epoch_seconds(value, default: float = 0.0) -> float:
    """容忍 JSON 旧态的 epoch 数字与 SQLite 读模型吐出的本地 ISO 时间串。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        pass
    text = str(value or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return float(time.mktime(time.strptime(text[:19], fmt)))
        except (TypeError, ValueError, OverflowError):
            continue
    return float(default)


def _mins(seconds: float) -> int:
    return int(max(0, seconds) // 60)


def pid_alive(pid) -> bool:
    """pid 还活着吗。Windows 用 OpenProcess+GetExitCodeProcess，POSIX 用信号 0。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
    except Exception:
        return True


def _pick(words, digest: bytes, offset: int) -> str:
    return words[digest[offset] % len(words)]


def auto_name(harness: str, key: str) -> str:
    """同一个 key（客户端+会话）永远得到同一个名字，跨进程稳定。"""
    digest = hashlib.sha1(key.encode("utf-8", "replace")).digest()
    head = harness if harness and harness != "unknown" else "agent"
    return f"{head}-{_pick(ADJ, digest, 0)}-{_pick(ANI, digest, 1)}"


def norm_scope(paths, allow_external: bool = False, repo_root=None) -> list[str]:
    """把 agent 给的文件/目录摊平成仓库相对路径。"""
    out: list[str] = []
    for raw in paths or []:
        text = str(raw or "").replace("\\", "/").strip().strip('"')
        if not text:
            continue
        p = Path(text)
        if p.is_absolute():
            try:
                root = Path(repo_root or ROOT).expanduser().resolve()
                p = p.expanduser().resolve().relative_to(root)
            except ValueError:
                if not allow_external:
                    continue
                external = p.as_posix().replace(":", "")
                rel = "_abs/" + external.lstrip("/")
            else:
                rel = p.as_posix()
        else:
            rel = p.as_posix()
        while rel.startswith("./"):
            rel = rel[2:]
        rel = rel.rstrip("/")
        if not rel or rel == "." or rel.startswith("..") or rel in out:
            continue
        out.append(rel)
        if len(out) >= MAX_SCOPE:
            break
    return out


def norm_project(value) -> str:
    """项目命名空间名：只做显示与隔离，不要求网关能访问那个仓库。"""
    text = str(value or "").strip().strip("@").strip("/")
    text = _PROJECT_SAFE.sub("-", text).strip("-.")[:48]
    return text


def scoped_paths(paths, project: str = "", repo_root=None, default_project: str = "") -> list[str]:
    """按项目给 scope 命名空间化；默认项目保持历史格式不变。"""
    default_project = norm_project(default_project or DEFAULT_PROJECT) or "default"
    project = norm_project(project) or default_project
    scope = norm_scope(paths, allow_external=bool(project and project != default_project), repo_root=repo_root)
    if not project or project == default_project:
        return scope
    prefix = f"@{project}{_EXT_SEP}"
    return [p if p.startswith(prefix) else f"{prefix}{p}" for p in scope]


def display_path(path: str) -> str:
    """给人看的 scope：外部项目去掉内部命名空间前缀。"""
    text = str(path or "")
    if text.startswith("@") and _EXT_SEP in text:
        return text.split(_EXT_SEP, 1)[1]
    return text


def path_project(path: str, default_project: str = "") -> str:
    text = str(path or "")
    if text.startswith("@") and _EXT_SEP in text:
        return text[1:].split(_EXT_SEP, 1)[0]
    return norm_project(default_project or DEFAULT_PROJECT) or "default"


def project_label(key: str, default_project: str = "", default_label: str = "") -> str:
    default_project = norm_project(default_project or DEFAULT_PROJECT) or "default"
    if (key or default_project) == default_project:
        return default_label or default_project
    return str(key or default_project)


def _module_of(rel: str) -> str:
    head = rel.split("/", 1)[0]
    return head if head in _DEPS else ""


def _dir_of(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


_EXTENSIONLESS_FILES = frozenset({
    "makefile", "dockerfile", "license", "readme", "jenkinsfile",
    "procfile", "rakefile", "gemfile", "vagrantfile", "cmakelists",
})


def is_dir_scope(path: str, repo_root: Path | None = None) -> bool:
    """判断 scope 条目是否代表目录/通配符而非具体文件。"""
    rel = display_path(str(path or "")).replace("\\", "/").strip()
    if not rel or rel in (".", "*") or rel.endswith("/"):
        return True
    if repo_root is not None:
        try:
            p = Path(repo_root) / rel
            if p.is_dir():
                return True
            if p.is_file():
                return False
        except OSError:
            pass
    base = rel.rsplit("/", 1)[-1]
    if base.startswith("."):
        return False
    if "." in base:
        return False
    return base.lower() not in _EXTENSIONLESS_FILES


def _overlap(a, b, repo_root: Path | None = None) -> list[tuple[str, str]]:
    """两份 scope 的交叉点：[(路径, 'file'|'dir')]，file 优先。

    仅在以下三种情况判定重叠：
    1. 精确同一路径 (p == q)；
    2. 真实父子目录包含 (p 是 q 的祖先目录或反之)；
    3. 两个具体文件位于完全相同的直接父目录 (dp == dq)。
    不再对目录条目向上取父目录，避免相邻实验/子目录之间产生假重叠告警。
    """
    hits: dict[str, str] = {}
    for p in a:
        for q in b:
            if p == q:
                hits[p] = "file"
                continue
            if p.startswith(q + "/") or q.startswith(p + "/"):
                shorter = p if len(p) <= len(q) else q
                hits.setdefault(shorter, "dir")
                continue
            if not is_dir_scope(p, repo_root) and not is_dir_scope(q, repo_root):
                dp, dq = _dir_of(p), _dir_of(q)
                if dp and dq and dp == dq:
                    hits.setdefault(dp, "dir")
    files = [k for k, v in hits.items() if v == "file"]
    return [(k, "file") for k in files] + [(k, "dir") for k, v in hits.items() if v == "dir"]


def _lock_overlap(a, b) -> list[tuple[str, str]]:
    """硬锁只认「同一个文件 / 一方是另一方的父目录」。"""
    hits: dict[str, str] = {}
    for p in a:
        for q in b:
            if p == q:
                hits[p] = "file"
            elif p.startswith(q + "/") or q.startswith(p + "/"):
                hits.setdefault(p if len(p) <= len(q) else q, "dir")
    files = [k for k, v in hits.items() if v == "file"]
    return [(k, "file") for k in files] + [(k, "dir") for k, v in hits.items() if v == "dir"]
