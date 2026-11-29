"""Read-only git evidence collector for Agent Board task handoff.

The board should hand over *where the evidence lives* without copying whole
diffs into prompt context: scoped commit anchors, commit-message validation
notes, and bounded file lists for uncommitted work. All git invocations are
subprocess argument lists (no shell), read-only, time-bounded, and optional
locks are disabled so a busy shared worktree is not perturbed.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

_MODULE_ROOT = Path(__file__).resolve().parents[2]
_CLIP_MARK = "\n…[middle clipped]…\n"
_GIT_CACHE_LOCK = threading.RLock()
_TOPLEVEL_CACHE: dict[str, tuple[float, str]] = {}
_EVIDENCE_CACHE: dict[tuple, tuple[float, tuple[int, int], dict[str, Any]]] = {}
_TOPLEVEL_TTL_SEC = 30.0
_EVIDENCE_TTL_SEC = 8.0
_SECRET_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{12,}", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"((?:token|password|secret|api[_-]?key)\s*[:=]\s*[\"']?)[^\s\"']{6,}", re.IGNORECASE),
]
_VALIDATION_RE = re.compile(r"验证|校验|PASS|FAIL|pytest|unittest|audit_gate|selftest|test(s)?\b", re.IGNORECASE)


def _redact(text: Any) -> str:
    out = str(text or "")
    for pat in _SECRET_PATTERNS:
        out = pat.sub(lambda m: (m.group(1) + "[REDACTED]") if m.lastindex else "[REDACTED]", out)
    return out


def _clip_middle(text: Any, limit: int) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    if limit <= len(_CLIP_MARK) + 8:
        return value[:max(1, limit)]
    tail = max(80, int(limit * 0.28))
    head = limit - tail - len(_CLIP_MARK)
    return value[:head].rstrip() + _CLIP_MARK + value[-tail:].lstrip()


def _parse_ts(raw: Any) -> float:
    if raw in (None, ""):
        return 0.0
    if isinstance(raw, (int, float)):
        value = float(raw)
        return value / 1000.0 if value > 1e12 else value
    text = str(raw).strip()
    if not text:
        return 0.0
    try:
        value = float(text)
        return value / 1000.0 if value > 1e12 else value
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return time.mktime(time.strptime(text[:19], fmt))
        except (ValueError, OverflowError):
            continue
    return 0.0


def _iso(ts: float) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    except (ValueError, OverflowError):
        return ""


def _norm_path_text(path: str) -> str:
    return os.path.normcase(os.path.normpath(str(path or "").strip()))


def _project_root(task: dict, storage: Any) -> str:
    project = str(task.get("project") or "").strip()
    if project and storage is not None and hasattr(storage, "get_project"):
        try:
            row = storage.get_project(project) or {}
            root = str(row.get("rootPath") or row.get("root_path") or "").strip()
            if root:
                return root
        except Exception:
            pass
    return ""


def resolve_repo_root(task: dict, storage: Any = None, repo_root: str = "") -> tuple[str, list[str]]:
    """Resolve the task worktree/project root without writing anything.

    Returns `(root, warnings)`. The first existing candidate that is inside a
    git work tree wins; if none can be proven, the first existing directory is
    returned with a warning so callers can render an explicit evidence gap.
    """
    warnings: list[str] = []
    project_root = _project_root(task or {}, storage)
    fallback = str(repo_root or "").strip() or project_root or str(_MODULE_ROOT)
    raw_worktree = str((task or {}).get("worktree") or "").strip()
    lane = str((task or {}).get("lane") or "").strip()

    candidates: list[Path] = []
    requested_worktree = ""
    if raw_worktree:
        wt = Path(raw_worktree)
        if not wt.is_absolute():
            wt = Path(project_root or fallback) / raw_worktree
        try:
            requested_worktree = str(wt.resolve())
        except OSError:
            requested_worktree = str(wt)
        candidates.append(wt)
    if lane:
        candidates.append(Path(project_root or fallback) / ".agents" / "worktrees" / lane)
    for value in (project_root, repo_root, str(_MODULE_ROOT)):
        if value:
            candidates.append(Path(value))

    existing: list[Path] = []
    seen = set()
    for candidate in candidates:
        key = _norm_path_text(str(candidate))
        if key in seen:
            continue
        seen.add(key)
        try:
            if candidate.is_dir():
                existing.append(candidate.resolve())
        except OSError:
            continue
    if raw_worktree and (not existing or _norm_path_text(str(existing[0])) != _norm_path_text(requested_worktree)):
        warnings.append("任务声明的 worktree 不存在或不可读，已退回项目根目录采集")

    if not existing:
        return str(Path(fallback).resolve()), ["未找到可读取的仓库目录"]
    if not shutil.which("git"):
        return str(existing[0]), ["本机未找到 git 命令，无法采集提交证据"]

    for candidate in existing:
        ckey = str(candidate)
        now = time.monotonic()
        with _GIT_CACHE_LOCK:
            hit = _TOPLEVEL_CACHE.get(ckey)
            if hit and now - hit[0] < _TOPLEVEL_TTL_SEC and Path(hit[1]).is_dir():
                return hit[1], warnings
        proc = _git(candidate, ["rev-parse", "--show-toplevel"], timeout=2.0)
        if proc.get("ok"):
            top = str(proc.get("stdout") or "").strip()
            if top:
                try:
                    resolved_top = str(Path(top).resolve())
                except OSError:
                    resolved_top = top
                with _GIT_CACHE_LOCK:
                    _TOPLEVEL_CACHE[ckey] = (now, resolved_top)
                return resolved_top, warnings
    return str(existing[0]), warnings + ["目录不在 git 工作树内，无法采集提交证据"]


def normalize_scope_paths(scope: list[Any], root: str) -> list[str]:
    """Convert board scope entries to safe repo-relative git pathspecs."""
    root_path = Path(root).resolve() if root else None
    out: list[str] = []
    seen = set()
    for item in scope or []:
        text = str(item or "").strip().strip("'\"")
        if not text:
            continue
        if "::" in text:
            _prefix, _sep, text = text.partition("::")
        text = text.replace("\\", "/").strip()
        while text.startswith("./"):
            text = text[2:]
        if not text or text in (".", "/"):
            continue
        try:
            p = Path(text)
            is_abs = p.is_absolute() or bool(re.match(r"^[A-Za-z]:/", text))
        except (OSError, ValueError):
            continue
        if is_abs:
            if root_path is None:
                continue
            try:
                text = Path(text).resolve().relative_to(root_path).as_posix()
            except (OSError, ValueError):
                continue
        parts = [part for part in text.split("/") if part not in ("", ".")]
        if not parts or any(part == ".." for part in parts):
            continue
        clean = "/".join(parts)
        key = clean.lower()
        if clean and key not in seen:
            seen.add(key)
            out.append(clean)
    return out[:200]


def _git(root: Path | str, args: list[str], timeout: float = 3.0) -> dict[str, Any]:
    exe = shutil.which("git")
    if not exe:
        return {"ok": False, "error": "git command not found", "stdout": "", "stderr": ""}
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    cmd = [exe, "-C", str(root), "-c", "core.quotepath=false", *args]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(0.5, float(timeout)),
            env=env,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"git {' '.join(args[:1])} timeout", "stdout": "", "stderr": "timeout"}
    except OSError as exc:
        return {"ok": False, "error": str(exc), "stdout": "", "stderr": str(exc)}
    return {
        "ok": proc.returncode == 0,
        "error": "" if proc.returncode == 0 else (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:300],
        "stdout": proc.stdout or "",
        "stderr": proc.stderr or "",
    }


def _body_evidence(body: str, max_chars: int = 700) -> str:
    rows = [line.strip() for line in str(body or "").splitlines() if line.strip()]
    if not rows:
        return ""
    picked: list[str] = []
    for line in rows[:3]:
        if line not in picked:
            picked.append(line)
    for line in rows:
        if len(picked) >= 6:
            break
        if _VALIDATION_RE.search(line) and line not in picked:
            picked.append(line)
    return _clip_middle("\n".join(picked), max_chars)


def _parse_log(text: str, max_commits: int) -> list[dict[str, Any]]:
    commits: list[dict[str, Any]] = []
    for raw in str(text or "").split("\x1e"):
        raw = raw.strip("\r\n")
        if not raw:
            continue
        parts = raw.split("\x1f", 5)
        if len(parts) < 6:
            continue
        full, short, at, author, subject, body = parts
        commits.append({
            "hash": full.strip(),
            "shortHash": short.strip(),
            "at": at.strip(),
            "author": author.strip(),
            "subject": _redact(subject.strip()),
            "body": _redact(_body_evidence(body)),
        })
        if len(commits) >= max_commits:
            break
    return commits


def _log_commits(root: str, paths: list[str], since_ts: float, max_commits: int) -> tuple[list[dict], bool, str]:
    fmt = "%x1e%H%x1f%h%x1f%ad%x1f%an%x1f%s%x1f%b"
    args = [
        "log", f"-n{max(1, int(max_commits))}", "--date=format-local:%Y-%m-%d %H:%M",
        f"--format={fmt}", "--no-show-signature",
    ]
    if since_ts:
        args.append(f"--since={datetime.fromtimestamp(since_ts).isoformat(timespec='seconds')}")
    args.extend(["--", *paths])
    proc = _git(root, args, timeout=4.0)
    if not proc.get("ok"):
        return [], False, str(proc.get("error") or "git log failed")
    rows = _parse_log(str(proc.get("stdout") or ""), max_commits)
    if rows or not since_ts:
        return rows, False, ""
    # A handoff often starts before the first commit; when the strict window is
    # empty, keep the latest scoped anchors but mark them as a fallback so the
    # receiver does not mistake older work for this task's result.
    args = [x for x in args if not x.startswith("--since=")]
    proc = _git(root, args, timeout=4.0)
    if not proc.get("ok"):
        return [], False, str(proc.get("error") or "git log failed")
    return _parse_log(str(proc.get("stdout") or ""), max_commits), True, ""


def _name_list(root: str, args: list[str], timeout: float = 3.0) -> tuple[list[str], str]:
    proc = _git(root, args, timeout=timeout)
    if not proc.get("ok"):
        return [], str(proc.get("error") or "git file-list failed")
    rows = []
    seen = set()
    for line in str(proc.get("stdout") or "").splitlines():
        item = line.strip()
        if item and item not in seen:
            seen.add(item)
            rows.append(item)
    return rows, ""


def _status_lists(root: str, scope: list[str], timeout: float = 3.0) -> tuple[list[str], list[str], list[str], str]:
    """Collect unstaged, staged, and untracked paths in a single git status process."""
    args = ["status", "--porcelain=v1", "-z", "-uall", "--", *scope]
    proc = _git(root, args, timeout=timeout)
    if not proc.get("ok"):
        return [], [], [], str(proc.get("error") or "git status failed")
    raw = str(proc.get("stdout") or "")
    staged: list[str] = []
    unstaged: list[str] = []
    untracked: list[str] = []
    seen_staged: set[str] = set()
    seen_unstaged: set[str] = set()
    seen_untracked: set[str] = set()
    tokens = raw.split("\0")
    idx = 0
    n = len(tokens)
    while idx < n:
        entry = tokens[idx]
        idx += 1
        if len(entry) < 4:
            continue
        x, y = entry[0], entry[1]
        path = entry[3:]
        if x in ("R", "C") and idx < n:
            # In -z porcelain format, rename/copy emits new_path then NUL then orig_path.
            idx += 1
        if x == "?" and y == "?":
            if path and path not in seen_untracked:
                seen_untracked.add(path)
                untracked.append(path)
            continue
        if x == "!" and y == "!":
            continue
        if x not in (" ", "?"):
            if path and path not in seen_staged:
                seen_staged.add(path)
                staged.append(path)
        if y not in (" ", "?"):
            if path and path not in seen_unstaged:
                seen_unstaged.add(path)
                unstaged.append(path)
    return unstaged, staged, untracked, ""


def _git_state_stamp(root: str) -> tuple[int, int]:
    """Fast mtime_ns check on .git/HEAD and .git/index to invalidate short cache on commits/staging."""
    git_dir = Path(root) / ".git"
    if not git_dir.is_dir():
        return (0, 0)
    head_ns = 0
    index_ns = 0
    try:
        head_ns = (git_dir / "HEAD").stat().st_mtime_ns
    except OSError:
        pass
    try:
        index_ns = (git_dir / "index").stat().st_mtime_ns
    except OSError:
        pass
    return (head_ns, index_ns)


def _capped(rows: list[str], limit: int) -> tuple[list[str], int]:
    return rows[:max(1, int(limit))], len(rows)


def collect_git_evidence(
    task: dict,
    storage: Any = None,
    *,
    repo_root: str = "",
    max_commits: int = 5,
    max_files: int = 30,
) -> dict[str, Any]:
    """Collect bounded, read-only git evidence anchors for a board task."""
    task = dict(task or {})
    root, warnings = resolve_repo_root(task, storage, repo_root=repo_root)
    scope = normalize_scope_paths(task.get("scope") or task.get("fullScope") or [], root)
    created_ts = _parse_ts(task.get("created_at") or task.get("createdAt"))
    result: dict[str, Any] = {
        "ok": False,
        "root": root,
        "scope": scope,
        "createdAt": _iso(created_ts),
        "commits": [],
        "commitsFallback": False,
        "uncommitted": {
            "staged": [], "unstaged": [], "untracked": [],
            "stagedCount": 0, "unstagedCount": 0, "untrackedCount": 0, "totalCount": 0,
        },
        "warnings": warnings,
        "truncated": False,
    }
    if not scope:
        result["warnings"].append("任务未声明可用 scope，未采集 git 证据以避免把整仓噪声带入交接")
        return result
    if not shutil.which("git"):
        result["warnings"].append("本机未找到 git 命令")
        return result

    if any("不在 git 工作树内" in w or "未找到可读取的仓库目录" in w for w in warnings):
        return result

    cache_key = (root, tuple(scope), round(created_ts, 3), int(max_commits), int(max_files))
    stamp = _git_state_stamp(root)
    now = time.monotonic()
    with _GIT_CACHE_LOCK:
        hit = _EVIDENCE_CACHE.get(cache_key)
        if hit and now - hit[0] < _EVIDENCE_TTL_SEC and hit[1] == stamp:
            cached = dict(hit[2])
            cached["warnings"] = [*warnings, *[w for w in cached.get("warnings") or [] if w not in warnings]]
            return cached

    with ThreadPoolExecutor(max_workers=2) as pool:
        log_fut = pool.submit(_log_commits, root, scope, created_ts, max_commits)
        status_fut = pool.submit(_status_lists, root, scope)
        commits, fallback, warn = log_fut.result()
        unstaged, staged, untracked, status_warn = status_fut.result()

    if warn:
        result["warnings"].append(warn)
    if status_warn and status_warn not in result["warnings"]:
        result["warnings"].append(status_warn)
    result["commits"] = commits
    result["commitsFallback"] = bool(fallback and commits)

    unstaged_cap, unstaged_count = _capped(unstaged, max_files)
    staged_cap, staged_count = _capped(staged, max_files)
    untracked_cap, untracked_count = _capped(untracked, max_files)
    union = {x.lower() for x in [*unstaged, *staged, *untracked]}
    result["uncommitted"] = {
        "staged": staged_cap,
        "unstaged": unstaged_cap,
        "untracked": untracked_cap,
        "stagedCount": staged_count,
        "unstagedCount": unstaged_count,
        "untrackedCount": untracked_count,
        "totalCount": len(union),
    }
    result["truncated"] = any(len(rows) > max_files for rows in (unstaged, staged, untracked))
    result["ok"] = not any("无法采集" in w or "不是可用 git" in w for w in result["warnings"])
    verifications = {"gatewayVerified": [], "selfReported": []}
    if storage is not None and task.get("id"):
        try:
            from . import evidence_ledger
            rows = evidence_ledger.list_verifications(storage, int(task["id"]), limit=20)
            verifications["gatewayVerified"] = [r for r in rows if r.get("provenance") == "gateway_verified"]
            verifications["selfReported"] = [r for r in rows if r.get("provenance") != "gateway_verified"]
        except Exception:
            pass
    result["verifications"] = verifications
    with _GIT_CACHE_LOCK:
        if len(_EVIDENCE_CACHE) > 256:
            _EVIDENCE_CACHE.clear()
        _EVIDENCE_CACHE[cache_key] = (time.monotonic(), stamp, dict(result))
    return result


def completion_evidence_note(task: dict, storage: Any = None, *, repo_root: str = "") -> str:
    """Generate a bounded closeout anchor when the agent did not write one."""
    ev = collect_git_evidence(task, storage, repo_root=repo_root, max_commits=3, max_files=8)
    parts: list[str] = []
    verifs = ev.get("verifications") or {}
    gw = verifs.get("gatewayVerified") or []
    if gw:
        latest_gw = gw[0]
        parts.append(
            f"网关实测验证（gateway_verified）：{'PASS' if latest_gw.get('passed') else 'FAIL'} "
            f"`{latest_gw.get('command') or ''}`"
        )
    commits = ev.get("commits") or []
    if commits:
        first = commits[0]
        parts.append(f"最近 git 锚点 `{first.get('shortHash') or first.get('hash')}` {first.get('subject') or ''}".strip())
        validation = next((line.strip() for line in str(first.get("body") or "").splitlines()
                           if re.search(r"验证|PASS|FAIL|test", line, re.IGNORECASE)), "")
        if validation:
            parts.append("提交自报验证（self-reported）：" + validation[:180])
    dirty = ev.get("uncommitted") or {}
    dirty_total = int(dirty.get("totalCount") or 0)
    if dirty_total:
        files = [*dirty.get("staged", []), *dirty.get("unstaged", []), *dirty.get("untracked", [])]
        shown = "、".join(f"`{x}`" for x in files[:5])
        parts.append(f"未提交工作区 {dirty_total} 个文件：{shown}" + (" …" if dirty_total > 5 else ""))
    if ev.get("commitsFallback"):
        parts.append("提交锚点早于任务创建窗口，需人工确认归属")
    if not parts:
        parts.append("scope 内未检测到提交或未提交锚点，接手方必须人工核对实际工作区")
    return "自动完成结论（原 agent 未填写结论文本）：" + "；".join(parts)


def render_git_evidence(evidence: dict[str, Any], max_chars: int = 2600) -> str:
    """Render evidence as a compact Markdown block suitable for one context turn."""
    ev = dict(evidence or {})
    lines = ["## Git 证据锚点（只读采集）"]
    root = str(ev.get("root") or "")
    if root:
        lines.append(f"- repo: `{root}`")
    scope = list(ev.get("scope") or [])
    if scope:
        shown = scope[:8]
        suffix = f" …共 {len(scope)} 项" if len(scope) > len(shown) else ""
        lines.append("- scope: " + ", ".join(f"`{x}`" for x in shown) + suffix)
    if ev.get("createdAt"):
        lines.append(f"- task created: `{ev['createdAt']}`")

    commits = list(ev.get("commits") or [])
    if commits:
        if ev.get("commitsFallback"):
            lines.append("\n### 最近触及 scope 的提交（注意：未命中任务创建后的提交，可能早于本任务）")
        else:
            lines.append("\n### 任务窗口内触及 scope 的提交")
        for commit in commits:
            label = commit.get("shortHash") or (commit.get("hash") or "")[:10]
            when = commit.get("at") or "--"
            subject = commit.get("subject") or "(no subject)"
            lines.append(f"- `{label}` · {when} · {subject}")
            body = str(commit.get("body") or "").strip()
            if body:
                lines.append("  [self-reported / 提交自报] " + body.replace("\n", "\n  "))
    else:
        lines.append("\n### 提交证据\n- scope 内未找到相关提交锚点")

    dirty = dict(ev.get("uncommitted") or {})
    total = int(dirty.get("totalCount") or 0)
    lines.append("\n### 未提交工作区锚点")
    if total:
        lines.append(
            f"- staged `{dirty.get('stagedCount', 0)}` · unstaged `{dirty.get('unstagedCount', 0)}` · untracked `{dirty.get('untrackedCount', 0)}`"
        )
        for label, key in (("staged", "staged"), ("unstaged", "unstaged"), ("untracked", "untracked")):
            rows = list(dirty.get(key) or [])
            if rows:
                lines.append(f"- {label}: " + ", ".join(f"`{x}`" for x in rows[:12]) + (" …" if len(rows) > 12 else ""))
    else:
        lines.append("- scope 内当前无未提交改动")

    verifs = dict(ev.get("verifications") or {})
    gw_rows = list(verifs.get("gatewayVerified") or [])
    sr_rows = list(verifs.get("selfReported") or [])
    if gw_rows:
        lines.append("\n### 网关实测验证（gateway_verified）")
        for v in gw_rows[:4]:
            tag = "PASS" if v.get("passed") else "FAIL"
            lines.append(f"- [gateway_verified] `{tag}` `{v.get('command') or ''}` (exit={v.get('exitCode')}, {v.get('durationMs')}ms)")
    if sr_rows:
        lines.append("\n### 提交/代理自报验证（self-reported）")
        for v in sr_rows[:4]:
            tag = "PASS" if v.get("passed") else "FAIL"
            lines.append(f"- [self-reported / 提交自报] `{tag}` `{v.get('command') or ''}` by `{v.get('actor') or '?'}`")

    warnings = [str(x) for x in (ev.get("warnings") or []) if str(x).strip()]
    if warnings:
        lines.append("\n### 采集警告")
        for warning in warnings[:6]:
            lines.append(f"- {warning}")
    if not commits and not total:
        lines.append("\n结论：scope 内没有可自动确认的 git 证据；接手方必须人工核对工作区、提交链与验证记录。")
    return _redact(_clip_middle("\n".join(lines), max_chars))
