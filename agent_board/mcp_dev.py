"""Remote-development project intelligence, safe git workflow, and multi-stack checks for AllHarness MCP.

Split alongside mcp_fs.py so each module stays cohesive and well below the
2200-line repository budget. All operations enforce project-level permissions,
path containment, non-bypassable secret denylist, zero-window subprocesses on
Windows (R6), and structured audit logging.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from typing import Any, Callable

from . import mcp_settings

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_SENSITIVE_ENV_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|PRIVATE)", re.IGNORECASE)

_EXEC_LOCKS_GUARD = threading.Lock()
_EXEC_LOCKS: dict[str, threading.Lock] = {}
_NULL_LOCK = nullcontext()
_CHECK_JOBS_LOCK = threading.Lock()
_CHECK_JOBS: dict[str, dict[str, Any]] = {}
_CHECK_JOBS_ORDER: list[str] = []
_MAX_CHECK_JOBS = 30
_MAX_RUNNING_CHECK_JOBS = 2
_ALLOWED_BASE_PORTS = frozenset({
    *range(3000, 3020),
    *range(4173, 4180),
    *range(5000, 5020),
    *range(5173, 5191),
    *range(8000, 8020),
    *range(8080, 8100),
    *range(18788, 18798),
}) - frozenset({8787, 8788, 8790, 3306, 5432, 6379, 27017, 9200})


def _scrubbed_env() -> dict[str, str]:
    """Copy of the process environment with credential-shaped variables removed.

    Build/test commands execute project-controlled code that can print its own
    environment (printenv / process.env); anything that looks like a secret must
    not be reachable through exec tools, regardless of file-path denylists.
    """
    return {k: v for k, v in os.environ.items() if not _SENSITIVE_ENV_RE.search(k)}


def _project_exec_lock(project_key: str) -> threading.Lock:
    with _EXEC_LOCKS_GUARD:
        return _EXEC_LOCKS.setdefault(project_key, threading.Lock())

READONLY_CHECK_ACTIONS = frozenset({
    "ctx",
    "meta_find",
    "meta_file",
    "meta_impact",
    "findex",
    "line_budget",
    "mvn_deps",
    "npm_outdated",
    "pip_list",
    "job_status",
})

LIGHTWEIGHT_SYNTAX_CHECK_ACTIONS = frozenset({
    "py_compile",
    "node_check",
    "tsc_check",
})


def _parse_task_id(args: dict[str, Any]) -> int:
    try:
        return max(0, int(args.get("taskId") or 0))
    except (TypeError, ValueError):
        return 0


def _resolve_paths_with_task(
    mcp_fs_mod: Any,
    ctx: Any,
    project_arg: str,
    paths: list[str],
    *,
    write: bool,
    tool: str,
    workspace_mode: str = "auto",
    task_id: int = 0,
) -> tuple[dict[str, str] | None, str]:
    if task_id <= 0:
        return mcp_fs_mod._resolve_project_for_paths(
            ctx, project_arg, paths, write=write, tool=tool, workspace_mode=workspace_mode
        )
    try:
        return mcp_fs_mod._resolve_project_for_paths(
            ctx, project_arg, paths, write=write, tool=tool, workspace_mode=workspace_mode, task_id=task_id
        )
    except TypeError:
        clean_paths = [str(p or "").strip() for p in (paths or []) if str(p or "").strip()]
        if not clean_paths:
            return mcp_fs_mod._resolve_project(
                ctx, project_arg, write=write, tool=tool, workspace_mode=workspace_mode, task_id=task_id
            )
        first_proj: dict[str, str] | None = None
        first_root = ""
        for rel in clean_paths:
            proj, err = mcp_fs_mod._resolve_project(
                ctx, project_arg, write=write, tool=tool, rel_path=rel, workspace_mode=workspace_mode, task_id=task_id
            )
            if err or proj is None:
                return None, err
            norm_root = os.path.normcase(str(Path(proj["root"]).resolve()))
            if first_proj is None:
                first_proj = proj
                first_root = norm_root
            elif norm_root != first_root:
                msg = "所选路径跨越多个任务 worktree，请按任务拆开操作"
                mcp_fs_mod._audit(ctx, tool, proj["key"], rel, "write" if write else "read", False, msg)
                return None, msg
        return first_proj, ""

ALLOWED_CHECK_ACTIONS = (
    "unittest",
    "pytest",
    "py_compile",
    "node_check",
    "node_test",
    "playwright_test",
    "npm_test",
    "npm_build",
    "npm_lint",
    "tsc_check",
    "mvn_compile",
    "mvn_test",
    "mvn_deps",
    "go_test",
    "cargo_check",
    "cargo_test",
    "npm_outdated",
    "pip_list",
    "audit_gate",
    "line_budget",
    "cockpit_selftest",
    "ctx",
    "meta_find",
    "meta_file",
    "meta_impact",
    "findex",
    "job_status",
    "job_cancel",
)

_CHECK_KEYWORD_RE = re.compile(r"^[A-Za-z0-9_.\-#$*,+ ]{1,160}$")
_SLOW_AUTO_DETACH_ACTIONS = frozenset({
    "pytest", "unittest", "mvn_test", "mvn_compile", "npm_build", "npm_test", "playwright_test", "audit_gate", "cargo_test",
})
_CHECK_UNITTEST_MOD_RE = re.compile(r"^[A-Za-z0-9_./\\-]{1,200}$")
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9_./@^~:\-]{1,120}$")
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,119}$")
_SAFE_REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")
_SAFE_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,99}$")
_SAFE_MODULE_RE = re.compile(r"^[A-Za-z0-9_.\-/]{1,80}$")
_NPM_SCRIPT_MAP = {
    "npm_test": "test",
    "npm_build": "build",
    "npm_lint": "lint",
}


def _kill_process_tree(pid: int) -> None:
    """Terminate a process and all its child processes across Windows and POSIX."""
    if pid <= 0:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=6,
                creationflags=_CREATE_NO_WINDOW,
            )
        else:
            os.killpg(os.getpgid(pid), signal.SIGKILL)
    except Exception:
        pass


def _run_proc(
    cmd: list[str],
    *,
    cwd: str,
    timeout: int,
    env: dict[str, str] | None = None,
    on_spawn: Callable[[subprocess.Popen[str]], None] | None = None,
) -> subprocess.CompletedProcess[str]:
    win_flags = (_CREATE_NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)) if os.name == "nt" else 0
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=win_flags,
        start_new_session=(os.name != "nt"),
    )
    if on_spawn is not None:
        on_spawn(proc)
    try:
        out, err = proc.communicate(timeout=timeout)
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc.pid)
        try:
            out, err = proc.communicate(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            out, err = "", ""
        raise subprocess.TimeoutExpired(cmd, timeout, output=out, stderr=err)


def _run_git_write(cmd: list[str], *, cwd: str, timeout: int) -> subprocess.CompletedProcess[str]:
    """Serialize mutating git commands per repo and retry transient index.lock collisions."""
    from . import worktree_mgr

    with worktree_mgr.git_repo_lock(cwd):
        last_proc: subprocess.CompletedProcess[str] | None = None
        for attempt in range(3):
            proc = _run_proc(cmd, cwd=cwd, timeout=timeout)
            last_proc = proc
            err = proc.stderr or ""
            if proc.returncode == 0 or attempt >= 2 or ("index.lock" not in err and "Unable to create" not in err):
                return proc
            time.sleep(0.08 * (attempt + 1))
        return last_proc  # type: ignore[return-value]


def _safe_git_ref(raw: str) -> str:
    ref = str(raw or "").strip()
    if not ref or ref.startswith("-") or ".." in ref or "@{" in ref or ref.endswith("."):
        return ""
    return ref if _SAFE_REF_RE.match(ref) else ""


def _safe_branch_name(raw: str) -> str:
    name = str(raw or "").strip()
    if not name or name.startswith("-") or ".." in name or "//" in name or name.endswith("/") or name.endswith(".lock"):
        return ""
    return name if _SAFE_BRANCH_RE.match(name) else ""


def _validate_check_paths(root: str, raw_items: Any, *, allow_root: bool = False, max_items: int = 20) -> tuple[list[str], str]:
    from . import mcp_fs

    if raw_items is None:
        return [], ""
    if not isinstance(raw_items, list):
        return [], "目标路径列表必须为数组"
    if len(raw_items) > max_items:
        return [], f"单次最多指定 {max_items} 个目标路径"
    out: list[str] = []
    for item in raw_items:
        raw_p = str(item or "").strip()
        if not raw_p or raw_p.startswith("-"):
            return [], f"非法目标路径: {raw_p!r}"
        _, rel_posix, path_err = mcp_fs._resolve_safe_path(root, raw_p, allow_root=allow_root)
        if path_err:
            return [], path_err
        out.append(rel_posix)
    return out, ""


_SECRET_OUTPUT_RES = (
    re.compile(r"ahmcp_[A-Za-z0-9_\-]{16,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


def redact_secrets_text(text: str) -> str:
    """High-confidence secret redaction for anything leaving the gateway.

    Build/test output can print environment variables or config values; patterns
    are intentionally narrow (real token formats) to avoid corrupting normal code.
    """
    out = text
    for rx in _SECRET_OUTPUT_RES:
        out = rx.sub("<redacted-secret>", out)
    return out


def _truncate_check_outputs(stdout: str, stderr: str, max_chars: int) -> tuple[str, str, bool]:
    stdout = redact_secrets_text(stdout)
    stderr = redact_secrets_text(stderr)
    if len(stdout) + len(stderr) <= max_chars:
        return stdout, stderr, False
    out_budget = max(500, int(max_chars * 0.7))
    err_budget = max(300, max_chars - out_budget)
    out_trunc = len(stdout) > out_budget
    err_trunc = len(stderr) > err_budget
    # Keep 25% head (first compile/root-cause error) + 75% tail (final summary/traceback)
    def _head_tail(txt: str, budget: int, label: str) -> str:
        if len(txt) <= budget:
            return txt
        head_n = max(200, int(budget * 0.25))
        tail_n = max(200, budget - head_n)
        return f"{txt[:head_n]}\n... ({label} middle truncated, {len(txt)} chars total) ...\n{txt[-tail_n:]}"

    out_text = _head_tail(stdout, out_budget, "stdout") if out_trunc else stdout
    err_text = _head_tail(stderr, err_budget, "stderr") if err_trunc else stderr
    if not out_trunc and not err_trunc:
        remain = max(200, max_chars - len(out_text))
        err_text = _head_tail(err_text, remain, "stderr")
    return out_text, err_text, True


def _detect_npm_scripts(pkg_json: Path) -> list[str]:
    if not pkg_json.is_file():
        return []
    try:
        data = json.loads(pkg_json.read_text(encoding="utf-8", errors="replace"))
        scripts = data.get("scripts") if isinstance(data, dict) else None
        if isinstance(scripts, dict):
            return sorted(str(k) for k in scripts.keys())
    except Exception:
        pass
    return []


def exec_project_info(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Return a single-call overview of an authorized project's stack, git state, permissions, and available checks."""
    from . import mcp_fs

    workspace_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    proj, err = mcp_fs._resolve_project(
        ctx,
        args.get("project", ""),
        write=False,
        tool="project_info",
        workspace_mode=workspace_mode,
        task_id=task_id,
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    root = Path(proj["root"]).resolve()
    store = mcp_settings.get_store(ctx.board)
    cfg = store.get()
    policy = store.project_policy(proj["key"])

    stacks: list[str] = []
    available_checks: list[str] = []
    key_files: list[str] = []
    npm_roots: dict[str, list[str]] = {}

    for fname in ("AGENTS.md", "CLAUDE.md", "README.md", "pom.xml", "package.json", "pyproject.toml", "requirements.txt", "go.mod", "Cargo.toml"):
        if (root / fname).is_file():
            key_files.append(fname)

    has_py = any((root / p).exists() for p in ("pyproject.toml", "requirements.txt", "setup.py", "tools")) or any(root.glob("*.py"))
    if has_py:
        stacks.append("python")
        available_checks.extend(["py_compile", "unittest", "pytest"])

    for pkg_rel in (".", "frontend", "web", "client", "app"):
        pkg_file = (root / pkg_rel / "package.json") if pkg_rel != "." else (root / "package.json")
        scripts = _detect_npm_scripts(pkg_file)
        if scripts or pkg_file.is_file():
            if "node" not in stacks:
                stacks.append("node")
            npm_roots[pkg_rel] = scripts
            for act, script_name in _NPM_SCRIPT_MAP.items():
                if script_name in scripts and act not in available_checks:
                    available_checks.append(act)
    if "node" in stacks or shutil.which("node"):
        if "node_check" not in available_checks:
            available_checks.append("node_check")
        if "node_test" not in available_checks:
            available_checks.append("node_test")

    playwright_configs: list[str] = []
    for pw_dir in (root, root / "frontend"):
        if not pw_dir.is_dir():
            continue
        for pat in ("playwright.config.*", "playwright.*.config.*"):
            for fp in sorted(pw_dir.glob(pat)):
                if fp.is_file():
                    playwright_configs.append(fp.relative_to(root).as_posix())
                    if len(playwright_configs) >= 20:
                        break
            if len(playwright_configs) >= 20:
                break
        if len(playwright_configs) >= 20:
            break
    if playwright_configs and "playwright_test" not in available_checks:
        available_checks.append("playwright_test")

    if (root / "tsconfig.json").is_file() or (root / "frontend" / "tsconfig.json").is_file():
        available_checks.append("tsc_check")
    if (root / "pom.xml").is_file():
        stacks.extend(["java", "java-maven"])
        available_checks.extend(["mvn_compile", "mvn_test"])
    if (root / "go.mod").is_file():
        stacks.append("go")
        available_checks.append("go_test")
    if (root / "Cargo.toml").is_file():
        stacks.append("rust")
        available_checks.extend(["cargo_check", "cargo_test"])

    if (root / "tools" / "audit_gate.py").is_file():
        stacks.append("allharness-tools")
        available_checks.append("audit_gate")
    if (root / "tools" / "line_budget.py").is_file():
        available_checks.append("line_budget")
    if (root / "tools" / "ctx.py").is_file():
        available_checks.append("ctx")
    if (root / "tools" / "meta.py").is_file():
        available_checks.extend(["meta_find", "meta_file", "meta_impact"])
    if (root / "tools" / "findex.py").is_file():
        available_checks.append("findex")
    if (root / "tools" / "agent_board" / "cockpit_selftest.py").is_file():
        available_checks.append("cockpit_selftest")

    top_dirs: list[str] = []
    try:
        for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if child.is_dir() and not mcp_fs._is_denied_rel(child.name):
                top_dirs.append(child.name)
    except OSError:
        pass

    git_info: dict[str, Any] = {"isGit": False, "branch": "", "head": "", "dirtyCount": 0}
    try:
        br = _run_proc(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(root), timeout=6)
        if br.returncode == 0:
            git_info["isGit"] = True
            git_info["branch"] = br.stdout.strip()
            hd = _run_proc(["git", "log", "-1", "--format=%h %s"], cwd=str(root), timeout=6)
            if hd.returncode == 0:
                git_info["head"] = hd.stdout.strip()[:160]
            st = _run_proc(["git", "status", "--short"], cwd=str(root), timeout=6)
            if st.returncode == 0:
                git_info["dirtyCount"] = len([ln for ln in st.stdout.splitlines() if ln.strip()])
    except Exception:
        pass

    can_write = (
        not ctx.readonly
        and ctx.role == "operator"
        and bool(policy.get("writable", False))
        and (ctx.is_local or (bool(cfg.get("allowRemote")) and bool(cfg.get("allowRemoteWrite"))))
    )

    mcp_fs._step(ctx, "detect_stacks", "识别技术栈与可用检查", target=proj["key"], detail=f"stacks={','.join(stacks) or 'none'} checks={len(available_checks)}")
    mcp_fs._step(ctx, "git_probe", "探测 Git 状态", target=git_info.get("branch") or ".", detail=f"dirty={git_info.get('dirtyCount', 0)}")
    mcp_fs._audit(ctx, "project_info", proj["key"], ".", "read", True)
    return {
        "ok": True,
        "project": proj["key"],
        "name": proj["name"],
        "root": str(root),
        "policy": {
            "enabled": bool(policy.get("enabled", True)),
            "writable": bool(policy.get("writable", False)),
            "canWriteInSession": can_write,
            "isLocal": bool(ctx.is_local),
        },
        "stacks": stacks,
        "keyFiles": key_files,
        "topDirs": top_dirs[:40],
        "npmProjects": npm_roots,
        "playwrightConfigs": playwright_configs,
        "availableChecks": available_checks,
        "git": git_info,
    }


def exec_git_log(args: dict[str, Any], ctx) -> dict[str, Any]:
    from . import mcp_fs

    rel_arg = str(args.get("path") or "")
    workspace_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    proj, err = mcp_fs._resolve_project(
        ctx,
        args.get("project", ""),
        write=False,
        tool="git_log",
        rel_path=rel_arg,
        workspace_mode=workspace_mode,
        task_id=task_id,
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    rel_posix = ""
    if rel_arg and rel_arg != ".":
        _, rel_posix, path_err = mcp_fs._resolve_safe_path(proj["root"], rel_arg, allow_root=True)
        if path_err:
            return {"ok": False, "error": path_err}

    limit = max(1, min(int(args.get("limit") or 15), 50))
    ref_arg = str(args.get("ref") or "").strip()
    safe_ref = ""
    if ref_arg:
        safe_ref = _safe_git_ref(ref_arg)
        if not safe_ref:
            return {"ok": False, "error": f"非法 git ref: {ref_arg!r}"}

    sep = "\x1f"
    cmd = ["git", "log", f"-n{limit}", f"--format=%H{sep}%h{sep}%an{sep}%ai{sep}%s"]
    if bool(args.get("stat", False)):
        cmd.append("--shortstat")
    if safe_ref:
        cmd.append(safe_ref)
    if rel_posix:
        cmd.extend(["--", rel_posix])

    try:
        proc = _run_proc(cmd, cwd=proj["root"], timeout=10)
        if proc.returncode != 0:
            mcp_fs._audit(ctx, "git_log", proj["key"], rel_posix or ".", "read", False, proc.stderr.strip()[:160])
            return {"ok": False, "error": proc.stderr.strip() or "git log 执行失败"}
        commits: list[dict[str, Any]] = []
        for ln in proc.stdout.splitlines():
            if sep in ln:
                parts = ln.split(sep, 4)
                if len(parts) == 5:
                    commits.append({
                        "hash": parts[0],
                        "shortHash": parts[1],
                        "author": parts[2],
                        "date": parts[3],
                        "subject": parts[4],
                    })
            elif ln.strip() and commits:
                commits[-1]["stat"] = ln.strip()
        mcp_fs._audit(ctx, "git_log", proj["key"], rel_posix or ".", "read", True, f"n={len(commits)}")
        return {"ok": True, "project": proj["key"], "count": len(commits), "commits": commits}
    except Exception as exc:
        return {"ok": False, "error": f"git log 执行失败: {exc}"}


def exec_git_show(args: dict[str, Any], ctx) -> dict[str, Any]:
    from . import mcp_fs

    workspace_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    proj, err = mcp_fs._resolve_project(
        ctx,
        args.get("project", ""),
        write=False,
        tool="git_show",
        workspace_mode=workspace_mode,
        task_id=task_id,
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    raw_ref = str(args.get("ref") or "HEAD").strip()
    safe_ref = _safe_git_ref(raw_ref)
    if not safe_ref:
        return {"ok": False, "error": f"非法 git ref: {raw_ref!r}"}

    stat_only = bool(args.get("statOnly", False))
    max_chars = max(1000, min(int(args.get("maxChars") or 24000), 60000))
    cmd = ["git", "show", "--no-color", "--stat" if stat_only else "--patch-with-stat", safe_ref]
    try:
        proc = _run_proc(cmd, cwd=proj["root"], timeout=12)
        if proc.returncode != 0:
            mcp_fs._audit(ctx, "git_show", proj["key"], safe_ref, "read", False, proc.stderr.strip()[:160])
            return {"ok": False, "error": proc.stderr.strip() or f"无法读取提交 {safe_ref}"}
        out = proc.stdout
        truncated = len(out) > max_chars
        if truncated:
            out = out[:max_chars] + "\n... (git show truncated)"
        mcp_fs._audit(ctx, "git_show", proj["key"], safe_ref, "read", True)
        return {"ok": True, "project": proj["key"], "ref": safe_ref, "truncated": truncated, "output": out}
    except Exception as exc:
        return {"ok": False, "error": f"git show 执行失败: {exc}"}


def exec_git_branch(args: dict[str, Any], ctx) -> dict[str, Any]:
    from . import mcp_fs, worktree_mgr

    action = str(args.get("action") or "list").strip().lower()
    if action not in ("list", "create", "checkout"):
        return {"ok": False, "error": f"不支持的 git_branch 动作: {action!r}（允许: list, create, checkout）"}

    is_write = action in ("create", "checkout")
    is_remote_token = bool(not ctx.is_local and getattr(ctx, "token_meta", None))
    if is_remote_token and action == "checkout":
        msg = "远程会话禁止在共享工作树中切换分支；请使用 git_branch(action='create') 为当前认领任务创建独立 worktree"
        mcp_fs._audit(ctx, "git_branch", str(args.get("project") or ""), str(args.get("branch") or ""), "write", False, msg)
        return {"ok": False, "error": msg}

    branch_arg = str(args.get("branch") or "").strip()
    proj, err = mcp_fs._resolve_project(
        ctx,
        args.get("project", ""),
        write=is_write,
        tool="git_branch",
        rel_path="",
        allow_shared_root=(is_remote_token and action == "create"),
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    try:
        if action == "list":
            proc = _run_proc(
                ["git", "branch", "--format=%(HEAD)\x1f%(refname:short)\x1f%(objectname:short)\x1f%(subject)"],
                cwd=proj["root"],
                timeout=8,
            )
            if proc.returncode != 0:
                return {"ok": False, "error": proc.stderr.strip() or "git branch 失败"}
            branches: list[dict[str, Any]] = []
            current = ""
            for ln in proc.stdout.splitlines():
                parts = ln.split("\x1f", 3)
                if len(parts) < 2:
                    continue
                is_cur = parts[0].strip() == "*"
                name = parts[1].strip()
                if is_cur:
                    current = name
                branches.append({
                    "name": name,
                    "current": is_cur,
                    "head": parts[2].strip() if len(parts) > 2 else "",
                    "subject": parts[3].strip()[:120] if len(parts) > 3 else "",
                })
            mcp_fs._audit(ctx, "git_branch", proj["key"], ".", "read", True, f"list count={len(branches)}")
            return {"ok": True, "project": proj["key"], "current": current, "branches": branches}

        safe_branch = _safe_branch_name(branch_arg)
        if not safe_branch:
            msg = f"非法分支名: {branch_arg!r}"
            mcp_fs._audit(ctx, "git_branch", proj["key"], branch_arg, "write", False, msg)
            return {"ok": False, "error": msg}

        if is_remote_token and action == "create":
            base_arg = str(args.get("baseRef") or "").strip()
            safe_base = "HEAD"
            if base_arg:
                safe_base = _safe_git_ref(base_arg)
                if not safe_base:
                    return {"ok": False, "error": f"非法 baseRef: {base_arg!r}"}

            res_tasks = ctx.board.query_tasks(status="", project=proj["key"], page=1, page_size=100, include_closed=False)
            rows = res_tasks.get("items") or res_tasks.get("tasks") or []
            agent_name = str(getattr(ctx, "agent", "") or "")
            owned = [
                r for r in rows
                if str(r.get("agent") or "") == agent_name
                and str(r.get("intent") or "edit").strip().lower() == "edit"
            ]
            tid_raw = args.get("taskId")
            if tid_raw is not None and str(tid_raw).strip() != "":
                try:
                    want_tid = int(tid_raw)
                except Exception:
                    return {"ok": False, "error": f"非法 taskId: {tid_raw!r}"}
                matched = [r for r in owned if int(r.get("id") or 0) == want_tid]
                if not matched:
                    msg = f"未找到属于当前 agent 的活跃任务 #{want_tid}"
                    mcp_fs._audit(ctx, "git_branch", proj["key"], safe_branch, "write", False, msg)
                    return {"ok": False, "error": msg}
                matched_task = matched[0]
                task_id = want_tid
            elif len(owned) == 0:
                msg = "远程创建独立 worktree 前请先调用 task_claim 认领任务"
                mcp_fs._audit(ctx, "git_branch", proj["key"], safe_branch, "write", False, msg)
                return {"ok": False, "error": msg}
            elif len(owned) > 1:
                msg = "当前 agent 在该项目有多个活跃任务，请通过 taskId 指定要绑定 worktree 的任务"
                mcp_fs._audit(ctx, "git_branch", proj["key"], safe_branch, "write", False, msg)
                return {"ok": False, "error": msg}
            else:
                matched_task = owned[0]
                task_id = int(matched_task.get("id") or 0)

            task_scopes = [
                mcp_fs._norm_scope_entry(s)
                for s in (matched_task.get("scope") or matched_task.get("fullScope") or [])
                if mcp_fs._norm_scope_entry(s)
            ]
            wt_res = worktree_mgr.ensure_worktree(
                proj["root"], task_id, branch=safe_branch, base_ref=safe_base,
                run_setup=False, sparse_paths=task_scopes,
            )
            if not wt_res.get("ok"):
                err_msg = str(wt_res.get("error") or "创建独立 worktree 失败")
                mcp_fs._audit(ctx, "git_branch", proj["key"], safe_branch, "write", False, err_msg[:120])
                return {"ok": False, "error": err_msg}

            ctx.board.set_task_worktree(
                task_id,
                str(wt_res["path"]),
                actor=agent_name or "mcp",
                note=f"MCP git_branch 创建独立 worktree ({wt_res.get('branch') or safe_branch})",
            )
            mcp_fs.invalidate_worktree_cache(proj["root"])
            mcp_fs._step(ctx, "git_exec", "创建/复用任务 Worktree 分支", target=safe_branch, detail=f"task={task_id} reused={bool(wt_res.get('reused'))}")
            mcp_fs._audit(ctx, "git_branch", proj["key"], safe_branch, "write", True, f"worktree task={task_id}")
            return {
                "ok": True,
                "project": proj["key"],
                "action": "create",
                "branch": wt_res.get("branch") or safe_branch,
                "worktree": str(wt_res["path"]),
                "taskId": task_id,
                "reused": bool(wt_res.get("reused")),
            }

        if action == "create":
            base_arg = str(args.get("baseRef") or "").strip()
            cmd = ["git", "checkout", "-b", safe_branch]
            if base_arg:
                safe_base = _safe_git_ref(base_arg)
                if not safe_base:
                    return {"ok": False, "error": f"非法 baseRef: {base_arg!r}"}
                cmd.append(safe_base)
        else:
            cmd = ["git", "checkout", safe_branch]

        t_git = time.perf_counter()
        proc = _run_git_write(cmd, cwd=proj["root"], timeout=12)
        ok = proc.returncode == 0
        detail = f"{action} {safe_branch}" + ("" if ok else f": {proc.stderr.strip()[:120]}")
        mcp_fs._step(ctx, "git_exec", f"git {action} {safe_branch}", target=safe_branch, status="ok" if ok else "err", duration_ms=(time.perf_counter() - t_git) * 1000.0, detail=detail)
        mcp_fs._audit(ctx, "git_branch", proj["key"], safe_branch, "write", ok, detail)
        if not ok:
            return {"ok": False, "error": proc.stderr.strip() or proc.stdout.strip() or "切换分支失败"}
        from . import mcp_fast_search
        mcp_fast_search.DIR_TREE_CACHE.invalidate(proj["root"])
        return {
            "ok": True,
            "project": proj["key"],
            "action": action,
            "branch": safe_branch,
            "output": (proc.stdout + "\n" + proc.stderr).strip(),
        }
    except Exception as exc:
        return {"ok": False, "error": f"git branch 执行失败: {exc}"}


def exec_git_restore(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Safely revert unstaged working-tree modifications on explicit authorized paths."""
    from . import mcp_fs

    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    raw_paths = args.get("paths")
    str_paths = [str(x) for x in raw_paths if isinstance(x, str)] if isinstance(raw_paths, list) else []
    if str_paths:
        proj, err = _resolve_paths_with_task(
            mcp_fs, ctx, args.get("project", ""), str_paths, write=True, tool="git_restore", workspace_mode=ws_mode, task_id=task_id
        )
    else:
        proj, err = mcp_fs._resolve_project(
            ctx, args.get("project", ""), write=True, tool="git_restore", workspace_mode=ws_mode, task_id=task_id
        )
    if err or proj is None:
        return {"ok": False, "error": err}

    safe_paths, p_err = _validate_check_paths(proj["root"], args.get("paths"), allow_root=False, max_items=100)
    if p_err or not safe_paths:
        msg = p_err or "paths 必须包含至少 1 个需要恢复的相对文件路径"
        mcp_fs._audit(ctx, "git_restore", proj["key"], "", "write", False, msg)
        return {"ok": False, "error": msg}

    cmd = ["git", "checkout", "--", *safe_paths]
    try:
        t_git = time.perf_counter()
        proc = _run_git_write(cmd, cwd=proj["root"], timeout=12)
        ok = proc.returncode == 0
        mcp_fs._step(ctx, "git_exec", "git checkout -- <paths>", target=f"{len(safe_paths)} file(s)", status="ok" if ok else "err", duration_ms=(time.perf_counter() - t_git) * 1000.0, detail=proc.stderr.strip()[:120])
        mcp_fs._audit(ctx, "git_restore", proj["key"], ",".join(safe_paths)[:160], "write", ok, proc.stderr.strip()[:120])
        if not ok:
            return {"ok": False, "error": proc.stderr.strip() or "git restore 失败"}
        from . import mcp_fast_search
        mcp_fast_search.DIR_TREE_CACHE.invalidate(proj["root"])
        return {"ok": True, "project": proj["key"], "restoredPaths": safe_paths}
    except Exception as exc:
        return {"ok": False, "error": f"git restore 执行失败: {exc}"}


def exec_git_commit(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Explicitly stage ONLY validated safe paths (including deletions) and commit them."""
    from . import mcp_fs

    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    raw_paths = args.get("paths")
    str_paths = [str(x) for x in raw_paths if isinstance(x, str)] if isinstance(raw_paths, list) else []
    if str_paths:
        proj, err = _resolve_paths_with_task(
            mcp_fs, ctx, args.get("project", ""), str_paths, write=True, tool="git_commit", workspace_mode=ws_mode, task_id=task_id
        )
    else:
        proj, err = mcp_fs._resolve_project(
            ctx, args.get("project", ""), write=True, tool="git_commit", workspace_mode=ws_mode, task_id=task_id
        )
    if err or proj is None:
        return {"ok": False, "error": err}

    message = str(args.get("message") or "").strip()
    if not message or len(message) > 2000:
        msg = "commit message 不能为空且不超过 2000 字符"
        mcp_fs._audit(ctx, "git_commit", proj["key"], "", "write", False, msg)
        return {"ok": False, "error": msg}

    safe_paths, p_err = _validate_check_paths(proj["root"], args.get("paths"), allow_root=False, max_items=500)
    if p_err or not safe_paths:
        msg = p_err or "paths 必须显式列出至少 1 个要提交的相对文件路径（禁止整仓盲提）"
        mcp_fs._step(ctx, "validate_paths", "校验待提交路径", status="err", detail=msg)
        mcp_fs._audit(ctx, "git_commit", proj["key"], "", "write", False, msg)
        return {"ok": False, "error": msg}
    mcp_fs._step(ctx, "validate_paths", "校验待提交路径", target=f"{len(safe_paths)} file(s)", detail=", ".join(safe_paths[:3]))

    try:
        from . import worktree_mgr

        with worktree_mgr.git_repo_lock(proj["root"]):
            t_add = time.perf_counter()
            add_proc = _run_git_write(["git", "add", "--sparse", "--all", "--", *safe_paths], cwd=proj["root"], timeout=25)
            add_ms = (time.perf_counter() - t_add) * 1000.0
            if add_proc.returncode != 0:
                err_txt = add_proc.stderr.strip() or "git add 失败"
                mcp_fs._step(ctx, "git_add", "暂存指定文件", target=f"{len(safe_paths)} file(s)", status="err", duration_ms=add_ms, detail=err_txt[:160])
                mcp_fs._audit(ctx, "git_commit", proj["key"], ",".join(safe_paths)[:160], "write", False, err_txt[:160])
                return {"ok": False, "error": err_txt}
            mcp_fs._step(ctx, "git_add", "暂存指定文件", target=f"{len(safe_paths)} file(s)", status="ok", duration_ms=add_ms)

            # 使用 `-- <paths>` 确保仅提交本次声明的文件，绝不捎带工作区其他已暂存的无关改动。
            no_verify = bool(args.get("noVerify", False))
            if no_verify and not getattr(ctx, "is_local", True):
                msg = "安全策略禁止远程会话使用 noVerify=true 跳过 Git 钩子（仅允许本机操作员使用）"
                mcp_fs._audit(ctx, "git_commit", proj["key"], ",".join(safe_paths)[:160], "write", False, msg)
                return {"ok": False, "error": msg}
            if no_verify and len(message) < 12:
                return {"ok": False, "error": "使用 noVerify=true 跳过钩子时，commit message 必须写明原因（至少 12 字符）"}
            commit_cmd = ["git", "commit", *(["--no-verify"] if no_verify else []), "-m", message, "--", *safe_paths]
            t_cmt = time.perf_counter()
            commit_proc = _run_git_write(commit_cmd, cwd=proj["root"], timeout=30)
            cmt_ms = (time.perf_counter() - t_cmt) * 1000.0
            if commit_proc.returncode != 0:
                err_txt = (commit_proc.stderr or commit_proc.stdout).strip() or "git commit 失败"
                mcp_fs._step(ctx, "git_commit", "创建 Git 提交", status="err", duration_ms=cmt_ms, detail=err_txt[:160])
                mcp_fs._audit(ctx, "git_commit", proj["key"], ",".join(safe_paths)[:160], "write", False, err_txt[:160])
                return {"ok": False, "error": err_txt}

        rev_proc = _run_proc(["git", "rev-parse", "HEAD"], cwd=proj["root"], timeout=6)
        br_proc = _run_proc(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=proj["root"], timeout=6)
        full_hash = rev_proc.stdout.strip() if rev_proc.returncode == 0 else ""
        branch = br_proc.stdout.strip() if br_proc.returncode == 0 else ""
        mcp_fs._step(ctx, "git_commit", "创建 Git 提交", target=f"{branch}@{full_hash[:8]}", status="ok", duration_ms=cmt_ms, detail=message[:80])
        mcp_fs._audit(ctx, "git_commit", proj["key"], ",".join(safe_paths)[:160], "write", True, f"commit={full_hash[:8]}")
        return {
            "ok": True,
            "project": proj["key"],
            "branch": branch,
            "commitHash": full_hash,
            "shortHash": full_hash[:8],
            "stagedPaths": safe_paths,
            "output": commit_proc.stdout.strip()[:1200],
        }
    except Exception as exc:
        return {"ok": False, "error": f"git commit 执行失败: {exc}"}


def _safe_remote_name(raw: str) -> str:
    name = str(raw or "origin").strip() or "origin"
    if name.startswith("-") or ".." in name or "://" in name or "/" in name:
        return ""
    return name if _SAFE_REMOTE_RE.match(name) else ""


def _safe_tag_name(raw: str) -> str:
    name = str(raw or "").strip()
    if not name or name.startswith("-") or ".." in name or "//" in name or name.endswith("/") or name.endswith(".lock"):
        return ""
    return name if _SAFE_TAG_RE.match(name) else ""


def exec_git_rm(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Explicitly stage file removals (or untrack via --cached) on validated paths."""
    from . import mcp_fs

    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    raw_paths = args.get("paths")
    str_paths = [str(x) for x in raw_paths if isinstance(x, str)] if isinstance(raw_paths, list) else []
    if str_paths:
        proj, err = _resolve_paths_with_task(
            mcp_fs, ctx, args.get("project", ""), str_paths, write=True, tool="git_rm", workspace_mode=ws_mode, task_id=task_id
        )
    else:
        proj, err = mcp_fs._resolve_project(
            ctx, args.get("project", ""), write=True, tool="git_rm", workspace_mode=ws_mode, task_id=task_id
        )
    if err or proj is None:
        return {"ok": False, "error": err}

    safe_paths, p_err = _validate_check_paths(proj["root"], args.get("paths"), allow_root=False, max_items=200)
    if p_err or not safe_paths:
        msg = p_err or "paths 必须包含至少 1 个需要移除的相对文件路径"
        mcp_fs._audit(ctx, "git_rm", proj["key"], "", "write", False, msg)
        return {"ok": False, "error": msg}

    cmd = ["git", "rm"]
    if bool(args.get("cached", False)):
        cmd.append("--cached")
    if bool(args.get("ignoreUnmatch", True)):
        cmd.append("--ignore-unmatch")
    cmd.extend(["--", *safe_paths])
    try:
        t_git = time.perf_counter()
        proc = _run_git_write(cmd, cwd=proj["root"], timeout=15)
        ok = proc.returncode == 0
        mcp_fs._step(ctx, "git_exec", "git rm", target=f"{len(safe_paths)} file(s)", status="ok" if ok else "err", duration_ms=(time.perf_counter() - t_git) * 1000.0, detail=proc.stderr.strip()[:120])
        mcp_fs._audit(ctx, "git_rm", proj["key"], ",".join(safe_paths)[:160], "write", ok, proc.stderr.strip()[:120])
        if not ok:
            return {"ok": False, "error": redact_secrets_text(proc.stderr.strip() or proc.stdout.strip() or "git rm 失败")}
        return {"ok": True, "project": proj["key"], "removedPaths": safe_paths, "output": proc.stdout.strip()[:1000]}
    except Exception as exc:
        return {"ok": False, "error": f"git rm 执行失败: {exc}"}


def exec_git_fetch(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Fetch remote refs safely for an authorized project."""
    from . import mcp_fs

    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    proj, err = mcp_fs._resolve_project(
        ctx, args.get("project", ""), write=True, tool="git_fetch", workspace_mode=ws_mode, task_id=task_id
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    remote = _safe_remote_name(args.get("remote") or "origin")
    if not remote:
        return {"ok": False, "error": f"非法 remote 名称: {args.get('remote')!r}"}
    branch_arg = str(args.get("branch") or "").strip()
    safe_branch = ""
    if branch_arg:
        safe_branch = _safe_branch_name(branch_arg)
        if not safe_branch:
            return {"ok": False, "error": f"非法分支名: {branch_arg!r}"}

    cmd = ["git", "fetch"]
    if bool(args.get("prune", False)):
        cmd.append("--prune")
    if bool(args.get("tags", False)):
        cmd.append("--tags")
    cmd.append(remote)
    if safe_branch:
        cmd.append(safe_branch)

    try:
        t_git = time.perf_counter()
        proc = _run_git_write(cmd, cwd=proj["root"], timeout=45)
        ok = proc.returncode == 0
        out = redact_secrets_text((proc.stdout + "\n" + proc.stderr).strip())
        mcp_fs._step(ctx, "git_exec", f"git fetch {remote}", target=f"{remote}:{safe_branch or '*'}", status="ok" if ok else "err", duration_ms=(time.perf_counter() - t_git) * 1000.0, detail=out[:120])
        mcp_fs._audit(ctx, "git_fetch", proj["key"], f"{remote}:{safe_branch or '*'}", "write", ok, out[:120])
        if not ok:
            return {"ok": False, "error": out or "git fetch 失败"}
        return {"ok": True, "project": proj["key"], "remote": remote, "branch": safe_branch, "output": out[:2000] or "ok"}
    except Exception as exc:
        return {"ok": False, "error": f"git fetch 执行失败: {exc}"}


def exec_git_pull(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Pull remote changes safely (defaults to --ff-only)."""
    from . import mcp_fs

    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    proj, err = mcp_fs._resolve_project(
        ctx, args.get("project", ""), write=True, tool="git_pull", workspace_mode=ws_mode, task_id=task_id
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    remote = _safe_remote_name(args.get("remote") or "origin")
    if not remote:
        return {"ok": False, "error": f"非法 remote 名称: {args.get('remote')!r}"}
    branch_arg = str(args.get("branch") or "").strip()
    safe_branch = ""
    if branch_arg:
        safe_branch = _safe_branch_name(branch_arg)
        if not safe_branch:
            return {"ok": False, "error": f"非法分支名: {branch_arg!r}"}

    use_rebase = bool(args.get("rebase", False))
    ff_only = bool(args.get("ffOnly", True)) and not use_rebase
    cmd = ["git", "pull"]
    if use_rebase:
        cmd.append("--rebase")
    elif ff_only:
        cmd.append("--ff-only")
    cmd.append(remote)
    if safe_branch:
        cmd.append(safe_branch)

    try:
        t_git = time.perf_counter()
        proc = _run_git_write(cmd, cwd=proj["root"], timeout=45)
        ok = proc.returncode == 0
        out = redact_secrets_text((proc.stdout + "\n" + proc.stderr).strip())
        mcp_fs._step(ctx, "git_exec", f"git pull {remote}", target=f"{remote}:{safe_branch or 'current'}", status="ok" if ok else "err", duration_ms=(time.perf_counter() - t_git) * 1000.0, detail=out[:120])
        mcp_fs._audit(ctx, "git_pull", proj["key"], f"{remote}:{safe_branch or 'current'}", "write", ok, out[:120])
        if not ok:
            return {"ok": False, "error": out or "git pull 失败"}
        from . import mcp_fast_search
        mcp_fast_search.DIR_TREE_CACHE.invalidate(proj["root"])
        return {"ok": True, "project": proj["key"], "remote": remote, "branch": safe_branch, "output": out[:2000] or "Already up to date."}
    except Exception as exc:
        return {"ok": False, "error": f"git pull 执行失败: {exc}"}


def exec_git_push(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Push committed branch/tags to a validated git remote safely (never raw --force)."""
    from . import mcp_fs

    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    proj, err = mcp_fs._resolve_project(
        ctx, args.get("project", ""), write=True, tool="git_push", workspace_mode=ws_mode, task_id=task_id
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    remote = _safe_remote_name(args.get("remote") or "origin")
    if not remote:
        return {"ok": False, "error": f"非法 remote 名称: {args.get('remote')!r}"}

    branch_arg = str(args.get("branch") or "").strip()
    if branch_arg:
        safe_branch = _safe_branch_name(branch_arg)
        if not safe_branch:
            return {"ok": False, "error": f"非法分支名: {branch_arg!r}"}
    else:
        br_proc = _run_proc(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=proj["root"], timeout=6)
        safe_branch = br_proc.stdout.strip() if br_proc.returncode == 0 else ""
        if not safe_branch or safe_branch == "HEAD":
            return {"ok": False, "error": "当前处于 detached HEAD，请显式指定 branch"}

    force_with_lease = bool(args.get("forceWithLease", False))
    is_remote_token = bool(not ctx.is_local and getattr(ctx, "token_meta", None))
    if force_with_lease and safe_branch in ("main", "master"):
        return {"ok": False, "error": f"安全策略禁止对受保护分支 {safe_branch} 使用 forceWithLease 推送"}
    if force_with_lease and is_remote_token:
        return {"ok": False, "error": "远程会话禁止使用 forceWithLease 覆盖远端历史"}

    cmd = ["git", "push"]
    if bool(args.get("setUpstream", False)):
        cmd.append("-u")
    if force_with_lease:
        cmd.append("--force-with-lease")
    if bool(args.get("dryRun", False)):
        cmd.append("--dry-run")
    cmd.extend([remote, safe_branch])
    if bool(args.get("tags", False)):
        cmd.append("--tags")

    try:
        t_git = time.perf_counter()
        proc = _run_git_write(cmd, cwd=proj["root"], timeout=60)
        ok = proc.returncode == 0
        out = redact_secrets_text((proc.stdout + "\n" + proc.stderr).strip())
        mcp_fs._step(ctx, "git_exec", f"git push {remote}/{safe_branch}", target=f"{remote}/{safe_branch}", status="ok" if ok else "err", duration_ms=(time.perf_counter() - t_git) * 1000.0, detail=out[:120])
        mcp_fs._audit(ctx, "git_push", proj["key"], f"{remote}/{safe_branch}", "write", ok, out[:120])
        if not ok:
            return {"ok": False, "error": out or "git push 失败"}
        return {
            "ok": True,
            "project": proj["key"],
            "remote": remote,
            "branch": safe_branch,
            "dryRun": bool(args.get("dryRun", False)),
            "output": out[:2000] or "ok",
        }
    except Exception as exc:
        return {"ok": False, "error": f"git push 执行失败: {exc}"}


def exec_git_rebase(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Start, continue, skip, or abort a git rebase safely."""
    from . import mcp_fs

    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    proj, err = mcp_fs._resolve_project(
        ctx, args.get("project", ""), write=True, tool="git_rebase", workspace_mode=ws_mode, task_id=task_id
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    action = str(args.get("action") or "start").strip().lower()
    if action not in ("start", "continue", "skip", "abort"):
        return {"ok": False, "error": f"不支持的 git_rebase 动作: {action!r}"}

    if action == "start":
        onto = _safe_git_ref(args.get("onto") or "")
        if not onto:
            return {"ok": False, "error": "action='start' 必须提供合法的 onto 引用（如 origin/main）"}
        cmd = ["git", "rebase", onto]
    else:
        cmd = ["git", "rebase", f"--{action}"]

    try:
        t_git = time.perf_counter()
        proc = _run_git_write(cmd, cwd=proj["root"], timeout=45)
        ok = proc.returncode == 0
        out = redact_secrets_text((proc.stdout + "\n" + proc.stderr).strip())
        mcp_fs._step(ctx, "git_exec", f"git rebase {action}", target=action, status="ok" if ok else "err", duration_ms=(time.perf_counter() - t_git) * 1000.0, detail=out[:120])
        mcp_fs._audit(ctx, "git_rebase", proj["key"], action, "write", ok, out[:120])
        if not ok:
            return {"ok": False, "error": out or f"git rebase {action} 失败"}
        from . import mcp_fast_search
        mcp_fast_search.DIR_TREE_CACHE.invalidate(proj["root"])
        return {"ok": True, "project": proj["key"], "action": action, "output": out[:2000] or "ok"}
    except Exception as exc:
        return {"ok": False, "error": f"git rebase 执行失败: {exc}"}


def exec_git_tag(args: dict[str, Any], ctx) -> dict[str, Any]:
    """List, create, or delete local git tags."""
    from . import mcp_fs

    action = str(args.get("action") or "list").strip().lower()
    if action not in ("list", "create", "delete"):
        return {"ok": False, "error": f"不支持的 git_tag 动作: {action!r}"}
    is_write = action in ("create", "delete")
    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    proj, err = mcp_fs._resolve_project(
        ctx, args.get("project", ""), write=is_write, tool="git_tag", workspace_mode=ws_mode, task_id=task_id
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    if action == "list":
        proc = _run_proc(["git", "tag", "--sort=-creatordate"], cwd=proj["root"], timeout=8)
        if proc.returncode != 0:
            return {"ok": False, "error": proc.stderr.strip() or "git tag 失败"}
        tags = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()][:100]
        mcp_fs._audit(ctx, "git_tag", proj["key"], "list", "read", True, f"count={len(tags)}")
        return {"ok": True, "project": proj["key"], "tags": tags}

    tag_name = _safe_tag_name(args.get("tag") or "")
    if not tag_name:
        return {"ok": False, "error": f"非法 tag 名称: {args.get('tag')!r}"}

    if action == "delete":
        cmd = ["git", "tag", "-d", tag_name]
    else:
        message = str(args.get("message") or "").strip()
        ref = str(args.get("ref") or "").strip()
        safe_ref = _safe_git_ref(ref) if ref else ""
        if ref and not safe_ref:
            return {"ok": False, "error": f"非法 ref: {ref!r}"}
        cmd = ["git", "tag"]
        if message:
            cmd.extend(["-a", tag_name, "-m", message[:500]])
        else:
            cmd.append(tag_name)
        if safe_ref:
            cmd.append(safe_ref)

    t_git = time.perf_counter()
    proc = _run_git_write(cmd, cwd=proj["root"], timeout=12)
    ok = proc.returncode == 0
    out = (proc.stdout + "\n" + proc.stderr).strip()
    mcp_fs._step(ctx, "git_exec", f"git tag {action}", target=tag_name, status="ok" if ok else "err", duration_ms=(time.perf_counter() - t_git) * 1000.0, detail=out[:120])
    mcp_fs._audit(ctx, "git_tag", proj["key"], f"{action}:{tag_name}", "write", ok, out[:120])
    if not ok:
        return {"ok": False, "error": out or f"git tag {action} 失败"}
    return {"ok": True, "project": proj["key"], "action": action, "tag": tag_name, "output": out[:1000] or "ok"}


_SAFE_CLEAN_DEFAULT_PATHS = ("work", ".pytest_cache", "__pycache__")
_WIN_RESERVED_DEVICE_NAMES = frozenset({
    "nul",
    "con",
    "prn",
    "aux",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})


def _is_anomalous_top_name(name: str) -> bool:
    if not name or name in (".", ".."):
        return False
    if name.lower() in _WIN_RESERVED_DEVICE_NAMES:
        return True
    return any(0xF000 <= ord(ch) <= 0xF8FF for ch in name)


def _scan_and_clean_anomalous_root_files(root_dir: Path, *, dry_run: bool, allowed_names: set[str] | None = None) -> list[str]:
    anomalous: list[str] = []
    root_str = str(root_dir.resolve())
    try:
        with os.scandir(root_str) as it:
            for entry in it:
                name = entry.name
                if not _is_anomalous_top_name(name):
                    continue
                anomalous.append(name)
                if dry_run:
                    continue
                if allowed_names is not None and name not in allowed_names:
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False) or entry.is_symlink():
                        continue
                except OSError:
                    pass
                try:
                    full_abs = os.path.join(root_str, name)
                    if os.name == "nt" and not full_abs.startswith("\\\\?\\"):
                        os.unlink("\\\\?\\" + full_abs)
                    else:
                        os.unlink(full_abs)
                except OSError:
                    pass
    except OSError:
        pass
    anomalous.sort()
    return anomalous


def exec_workspace_clean(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Safely clean untracked/ignored temporary artifacts (dryRun defaults to True)."""
    from . import mcp_fs

    dry_run = bool(args.get("dryRun", True))
    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    raw_paths = args.get("paths")
    str_paths = [str(x) for x in raw_paths if isinstance(x, str)] if isinstance(raw_paths, list) else []
    if str_paths:
        proj, err = _resolve_paths_with_task(
            mcp_fs, ctx, args.get("project", ""), str_paths, write=not dry_run, tool="workspace_clean", workspace_mode=ws_mode, task_id=task_id
        )
    else:
        proj, err = mcp_fs._resolve_project(
            ctx, args.get("project", ""), write=not dry_run, tool="workspace_clean", workspace_mode=ws_mode, task_id=task_id
        )
    if err or proj is None:
        return {"ok": False, "error": err}

    safe_paths, p_err = _validate_check_paths(proj["root"], args.get("paths"), allow_root=False, max_items=50)
    if p_err:
        return {"ok": False, "error": p_err}
    targets = safe_paths or list(_SAFE_CLEAN_DEFAULT_PATHS)

    cmd = ["git", "clean", "-fdX"] if bool(args.get("ignoredOnly", False)) else ["git", "clean", "-fd"]
    if dry_run:
        cmd.append("-n")
    cmd.extend(["--", *targets])

    try:
        t_git = time.perf_counter()
        proc = _run_proc(cmd, cwd=proj["root"], timeout=15) if dry_run else _run_git_write(cmd, cwd=proj["root"], timeout=20)
        ok = proc.returncode == 0
        out = redact_secrets_text((proc.stdout + "\n" + proc.stderr).strip())
        mcp_fs._step(ctx, "git_exec", "workspace_clean" + (" (dry-run)" if dry_run else ""), target=",".join(targets)[:120], status="ok" if ok else "err", duration_ms=(time.perf_counter() - t_git) * 1000.0, detail=out[:120])
        mcp_fs._audit(ctx, "workspace_clean", proj["key"], ",".join(targets)[:120], "read" if dry_run else "write", ok, out[:120])
        if not ok:
            return {"ok": False, "error": out or "workspace_clean 失败"}
        allowed_anom = set(safe_paths) if safe_paths else None
        anomalous_files = _scan_and_clean_anomalous_root_files(
            Path(proj["root"]), dry_run=dry_run, allowed_names=allowed_anom
        )
        entries = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        if not dry_run:
            from . import mcp_fast_search
            mcp_fast_search.DIR_TREE_CACHE.invalidate(proj["root"])
        return {
            "ok": True,
            "project": proj["key"],
            "dryRun": dry_run,
            "targets": targets,
            "affectedCount": len(entries),
            "entries": entries[:200],
            "anomalousFiles": anomalous_files,
        }
    except Exception as exc:
        return {"ok": False, "error": f"workspace_clean 执行失败: {exc}"}


def _collect_playwright_artifacts(sub_target: Path, root_path: Path, since_epoch: float) -> list[dict[str, Any]]:
    """Collect newly created/updated Playwright screenshots, traces, and error contexts."""
    found: list[dict[str, Any]] = []
    cutoff = since_epoch - 1.0
    for sub_name in ("test-results", "playwright-report"):
        base = sub_target / sub_name
        if not base.is_dir() or base.is_symlink():
            continue
        for cur, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if not (Path(cur) / d).is_symlink()]
            for fn in files:
                fp = Path(cur) / fn
                if fp.is_symlink():
                    continue
                ext = fp.suffix.lower()
                if ext in (".png", ".jpg", ".jpeg", ".webp"):
                    kind = "image"
                elif ext == ".zip":
                    kind = "trace"
                elif fn == "error-context.md":
                    kind = "context"
                else:
                    continue
                try:
                    st = fp.stat()
                    if st.st_mtime < cutoff:
                        continue
                    rel = fp.resolve().relative_to(root_path).as_posix()
                except (OSError, ValueError):
                    continue
                found.append({"path": rel, "kind": kind, "bytes": st.st_size, "_mtime": st.st_mtime})
    found.sort(key=lambda x: (-x["_mtime"], x["path"]))
    return [{"path": x["path"], "kind": x["kind"], "bytes": x["bytes"]} for x in found[:30]]


def _handle_check_job_control(action: str, args: dict[str, Any], ctx) -> dict[str, Any]:
    """Query or cancel an async background project_check job without holding exec_lock."""
    from . import mcp_fs

    if getattr(ctx, "readonly", False) or getattr(ctx, "role", "") != "operator":
        return {"ok": False, "error": "当前会话为只读权限，无法管理校验任务"}
    job_id = str(args.get("jobId") or "").strip()
    if not job_id:
        return {"ok": False, "error": f"{action} 需要提供 jobId"}
    allowed_projects = mcp_fs._token_allowed_projects(ctx)

    with _CHECK_JOBS_LOCK:
        job = _CHECK_JOBS.get(job_id)
        if not job:
            return {"ok": False, "error": f"未找到校验任务: {job_id}"}
        if allowed_projects and job["project"] not in allowed_projects:
            return {"ok": False, "error": f"当前密钥无权访问项目 '{job['project']}' 的校验任务"}
        if action == "job_status":
            snap = {k: v for k, v in job.items() if k != "proc"}
            return {"ok": True, **snap}
        # action == "job_cancel"
        if not getattr(ctx, "is_local", True):
            cfg = mcp_settings.get_store(ctx.board).get()
            if not (cfg.get("allowRemote") and cfg.get("allowRemoteWrite")):
                return {"ok": False, "error": "网关未开启「允许远程修改本地文件」，无法远程取消校验任务"}
        proc = job.get("proc")
        if job["status"] != "running":
            return {"ok": True, "jobId": job_id, "cancelled": False, "status": job["status"]}
        job["cancelRequested"] = True

    if proc is not None and proc.poll() is None:
        _kill_process_tree(proc.pid)
    with _CHECK_JOBS_LOCK:
        job = _CHECK_JOBS.get(job_id)
        if job and job["status"] == "running":
            job["status"] = "cancelled"
            job["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    return {"ok": True, "jobId": job_id, "cancelled": True, "status": "cancelled"}


def exec_project_check(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Run a whitelisted verification or code-intelligence command inside an authorized project."""
    from . import mcp_fs

    # pytest/npm/mvn/py_compile all execute project-controlled code that can write
    # files, spawn processes and read the environment — semantically they ARE write
    # operations, so they must pass the same gate as fs_write (operator + writable
    # project + remote-write switch). Only pure code-intelligence actions stay read.
    action = str(args.get("action") or "").strip().lower()
    if action in ("job_status", "job_cancel"):
        return _handle_check_job_control(action, args, ctx)

    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    if ws_mode == "auto" and action in ("audit_gate", "line_budget", "cockpit_selftest", "mvn_deps", "npm_outdated", "pip_list"):
        ws_mode = "auto"
    needs_write = action in ALLOWED_CHECK_ACTIONS and action not in READONLY_CHECK_ACTIONS
    rel_hint = ""
    for key in ("targets", "scope"):
        items = args.get(key)
        if isinstance(items, list) and items and isinstance(items[0], str) and items[0].strip():
            rel_hint = items[0].strip()
            break
    if not rel_hint and isinstance(args.get("path"), str) and args["path"].strip():
        rel_hint = args["path"].strip()
    proj, err = mcp_fs._resolve_project(
        ctx, args.get("project", ""), write=needs_write, tool="project_check", rel_path=rel_hint, workspace_mode=ws_mode, task_id=task_id
    )
    if (err or proj is None) and rel_hint and isinstance(err, str) and ("多个活跃任务" in err or "认领任务" in err or "worktree" in err):
        proj_fb, err_fb = mcp_fs._resolve_project(
            ctx, args.get("project", ""), write=needs_write, tool="project_check", workspace_mode=ws_mode, task_id=task_id
        )
        if not err_fb and proj_fb is not None:
            proj, err = proj_fb, ""
    if (err or proj is None) and action in ("audit_gate", "cockpit_selftest") and ws_mode != "worktree":
        if isinstance(err, str) and ("worktree" in err or "认领任务" in err):
            proj, err = mcp_fs._resolve_project(
                ctx, args.get("project", ""), write=False, tool="project_check", workspace_mode="main"
            )
    if err or proj is None:
        return {"ok": False, "error": err}

    if action not in ALLOWED_CHECK_ACTIONS:
        msg = f"不支持的校验动作: {action!r}，允许: {', '.join(ALLOWED_CHECK_ACTIONS)}"
        mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
        return {"ok": False, "error": msg}

    is_readonly_check = action in READONLY_CHECK_ACTIONS
    if ctx.readonly or ctx.role != "operator":
        if not (is_readonly_check and ctx.role == "operator"):
            msg = "当前会话为只读权限，无法执行项目校验命令"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}

    cfg = mcp_settings.get_store(ctx.board).get()
    if not ctx.is_local:
        if not cfg.get("allowRemote"):
            msg = "网关未开启远程 MCP 访问"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}
        if not is_readonly_check and not cfg.get("allowRemoteWrite"):
            msg = "网关未开启「允许远程修改本地文件」开关，无法远程执行构建/测试命令"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}

    root_path = Path(proj["root"]).resolve()
    run_cwd = str(root_path)
    cmd: list[str] = []
    target_summary = action

    if action == "py_compile":
        safe_paths, p_err = _validate_check_paths(proj["root"], args.get("targets"), allow_root=False)
        if p_err:
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, p_err)
            return {"ok": False, "error": p_err}
        if not safe_paths:
            msg = "py_compile 至少需要指定 1 个 .py 文件"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}
        for sp in safe_paths:
            if not sp.endswith(".py"):
                msg = f"py_compile 仅支持 .py 文件: {sp}"
                mcp_fs._audit(ctx, "project_check", proj["key"], sp, "exec", False, msg)
                return {"ok": False, "error": msg}
        cmd = [sys.executable, "-m", "py_compile", *safe_paths]
        target_summary = ",".join(safe_paths)

    elif action == "node_check":
        node_bin = shutil.which("node")
        if not node_bin:
            return {"ok": False, "error": "本机未找到 node 可执行文件"}
        safe_paths, p_err = _validate_check_paths(proj["root"], args.get("targets"), allow_root=False)
        if p_err or not safe_paths:
            msg = p_err or "node_check 至少需要指定 1 个 .js/.mjs/.cjs 文件"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}
        for sp in safe_paths:
            if not sp.lower().endswith((".js", ".mjs", ".cjs")):
                msg = f"node_check 仅支持 .js/.mjs/.cjs 文件: {sp}"
                mcp_fs._audit(ctx, "project_check", proj["key"], sp, "exec", False, msg)
                return {"ok": False, "error": msg}
        # 逐文件语法检查聚合结果，避免 node --check 仅校验单个参数。
        t0 = time.perf_counter()
        outs: list[str] = []
        errs: list[str] = []
        code = 0
        for sp in safe_paths:
            p = _run_proc([node_bin, "--check", sp], cwd=run_cwd, timeout=15)
            if p.returncode != 0:
                code = p.returncode
                errs.append(f"[{sp}] {(p.stderr or p.stdout).strip()}")
            else:
                outs.append(f"OK {sp}")
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        out_t, err_t, trunc = _truncate_check_outputs("\n".join(outs), "\n".join(errs), max(1000, min(int(args.get("maxChars") or 16000), 40000)))
        mcp_fs._step(ctx, "exec_check", "node --check", target=",".join(safe_paths)[:120], status="ok" if code == 0 else "err", duration_ms=duration_ms, detail=f"exit={code} files={len(safe_paths)}")
        mcp_fs._audit(ctx, "project_check", proj["key"], f"node_check:{','.join(safe_paths)[:100]}", "exec", code == 0, f"exit={code} ms={duration_ms}")
        return {
            "ok": code == 0,
            "project": proj["key"],
            "isolationMode": proj.get("isolationMode", "direct"),
            "action": action,
            "exitCode": code,
            "durationMs": duration_ms,
            "truncated": trunc,
            "stdout": out_t,
            "stderr": err_t,
            "error": err_t.splitlines()[-1] if code != 0 and err_t else "",
        }

    elif action == "node_test":
        node_bin = shutil.which("node")
        if not node_bin:
            return {"ok": False, "error": "本机未找到 node 可执行文件"}
        safe_paths, p_err = _validate_check_paths(proj["root"], args.get("targets"), allow_root=False)
        if p_err or not safe_paths:
            msg = p_err or "node_test 至少需要指定 1 个 .test.mjs/.test.js/.mjs 文件"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}
        for sp in safe_paths:
            if not sp.lower().endswith((".js", ".mjs", ".cjs")):
                msg = f"node_test 仅支持 .js/.mjs/.cjs 测试文件: {sp}"
                mcp_fs._audit(ctx, "project_check", proj["key"], sp, "exec", False, msg)
                return {"ok": False, "error": msg}
        kw = str(args.get("keyword") or "").strip()
        if kw and not _CHECK_KEYWORD_RE.match(kw):
            return {"ok": False, "error": "node_test keyword 仅允许字母、数字、下划线、点、短横线和空格（≤120字符）"}
        cmd = [node_bin, "--test", *(["--test-name-pattern", kw] if kw else []), *safe_paths]
        target_summary = ",".join(safe_paths)

    elif action == "playwright_test":
        npx_bin = shutil.which("npx.cmd" if os.name == "nt" else "npx") or shutil.which("npx")
        if not npx_bin:
            return {"ok": False, "error": "本机未找到 npx 可执行文件"}
        sub_dir_raw = str(args.get("cwd") or args.get("path") or ".").strip()
        sub_target, sub_rel, sub_err = mcp_fs._resolve_safe_path(proj["root"], sub_dir_raw, allow_root=True)
        if sub_err or sub_target is None or not sub_target.is_dir():
            return {"ok": False, "error": sub_err or f"目录不存在: {sub_dir_raw}"}
        safe_targets, p_err = _validate_check_paths(str(sub_target), args.get("targets"), allow_root=False)
        if p_err:
            return {"ok": False, "error": p_err}
        kw = str(args.get("keyword") or "").strip()
        if kw and not _CHECK_KEYWORD_RE.match(kw):
            return {"ok": False, "error": "playwright_test keyword 仅允许字母、数字、下划线、点、短横线和空格（≤120字符）"}
        cfg_arg = str(args.get("config") or "").strip()
        cfg_rel = ""
        if cfg_arg:
            cfg_path, cfg_rel, cfg_err = mcp_fs._resolve_safe_path(str(sub_target), cfg_arg, allow_root=False)
            if cfg_err or cfg_path is None or not cfg_path.is_file():
                return {"ok": False, "error": cfg_err or f"Playwright 配置文件不存在: {cfg_arg}"}
            if cfg_path.suffix.lower() not in (".js", ".mjs", ".cjs", ".ts"):
                return {"ok": False, "error": "Playwright config 仅支持 .js/.mjs/.cjs/.ts 文件"}
        base_port = args.get("basePort")
        if base_port is not None:
            if type(base_port) is not int or base_port not in _ALLOWED_BASE_PORTS:
                return {"ok": False, "error": "basePort 仅允许 5173/5174 或隔离验证端口 18788–18797"}
        workers_arg = args.get("workers")
        if workers_arg is not None and (type(workers_arg) is not int or not 1 <= workers_arg <= 4):
            return {"ok": False, "error": "playwright_test workers 范围为 1–4"}
        run_cwd = str(sub_target)
        cmd = [
            npx_bin, "playwright", "test",
            *(["--config", cfg_rel] if cfg_rel else []),
            *safe_targets,
            *(["-g", kw] if kw else []),
        ]
        target_summary = f"{sub_rel or '.'}:{','.join(safe_targets) or 'all'}"

    elif action in _NPM_SCRIPT_MAP:
        npm_bin = shutil.which("npm.cmd" if os.name == "nt" else "npm") or shutil.which("npm")
        if not npm_bin:
            return {"ok": False, "error": "本机未找到 npm 可执行文件"}
        sub_dir_raw = str(args.get("cwd") or args.get("path") or ".").strip()
        sub_target, sub_rel, sub_err = mcp_fs._resolve_safe_path(proj["root"], sub_dir_raw, allow_root=True)
        if sub_err or sub_target is None or not sub_target.is_dir():
            msg = sub_err or f"目录不存在: {sub_dir_raw}"
            mcp_fs._audit(ctx, "project_check", proj["key"], sub_dir_raw, "exec", False, msg)
            return {"ok": False, "error": msg}
        pkg_file = sub_target / "package.json"
        script_name = _NPM_SCRIPT_MAP[action]
        scripts = _detect_npm_scripts(pkg_file)
        if script_name not in scripts:
            msg = f"{sub_rel or '.'}/package.json 未定义脚本 '{script_name}'（可用: {', '.join(scripts) or '无'}）"
            mcp_fs._audit(ctx, "project_check", proj["key"], sub_rel or ".", "exec", False, msg)
            return {"ok": False, "error": msg}
        run_cwd = str(sub_target)
        cmd = [npm_bin, "run", script_name]
        target_summary = f"{sub_rel or '.'}:{script_name}"

    elif action in ("mvn_compile", "mvn_test", "mvn_deps"):
        if not (root_path / "pom.xml").is_file():
            return {"ok": False, "error": "当前项目根目录不存在 pom.xml"}
        mvn_bin = shutil.which("mvn.cmd" if os.name == "nt" else "mvn") or shutil.which("mvn")
        if not mvn_bin:
            return {"ok": False, "error": "本机未找到 mvn 可执行文件"}
        module = str(args.get("module") or "").strip()
        if module and (not _SAFE_MODULE_RE.match(module) or ".." in module or module.startswith("-")):
            return {"ok": False, "error": f"非法 Maven 模块名: {module!r}"}
        kw = str(args.get("keyword") or "").strip()
        if not kw and isinstance(args.get("targets"), list) and args["targets"]:
            derived: list[str] = []
            for item in args["targets"][:10]:
                t_raw = str(item or "").strip().replace("\\", "/")
                if not t_raw:
                    continue
                base = t_raw.rsplit("/", 1)[-1]
                if base.endswith(".java"):
                    base = base[:-5]
                if base and _CHECK_KEYWORD_RE.match(base):
                    derived.append(base)
            kw = ",".join(derived)
        if kw and not _CHECK_KEYWORD_RE.match(kw):
            return {"ok": False, "error": "mvn_test keyword/test 仅允许类名与方法通配（≤120字符）"}
        if action == "mvn_compile":
            cmd = [mvn_bin, "-B", "-q", "test-compile"]
        elif action == "mvn_deps":
            cmd = [mvn_bin, "-B", "-q", "dependency:tree"]
        else:
            cmd = [mvn_bin, "-B", "test"]
            if kw:
                cmd.append(f"-Dtest={kw}")
        if module:
            cmd.extend(["-pl", module])
        target_summary = f"{module or 'all'}{(':' + kw) if kw else ''}"

    elif action == "npm_outdated":
        npm_bin = shutil.which("npm.cmd" if os.name == "nt" else "npm") or shutil.which("npm")
        if not npm_bin:
            return {"ok": False, "error": "本机未找到 npm 可执行文件"}
        sub_dir_raw = str(args.get("cwd") or args.get("path") or ".").strip()
        sub_target, sub_rel, sub_err = mcp_fs._resolve_safe_path(proj["root"], sub_dir_raw, allow_root=True)
        if sub_err or sub_target is None or not sub_target.is_dir():
            return {"ok": False, "error": sub_err or f"目录不存在: {sub_dir_raw}"}
        run_cwd = str(sub_target)
        cmd = [npm_bin, "outdated", "--json"]
        target_summary = sub_rel or "."

    elif action == "pip_list":
        cmd = [sys.executable, "-m", "pip", "list", "--format=json"]
        target_summary = "pip_list"

    elif action == "unittest":
        raw_targets = args.get("targets")
        safe_targets: list[str] = []
        if raw_targets is not None:
            if not isinstance(raw_targets, list) or len(raw_targets) > 20:
                msg = "targets 必须为最多 20 项的数组"
                mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
                return {"ok": False, "error": msg}
            for item in raw_targets:
                raw_t = str(item or "").strip()
                if not raw_t or raw_t.startswith("-") or ".." in raw_t:
                    msg = f"非法 unittest 目标: {raw_t!r}"
                    mcp_fs._audit(ctx, "project_check", proj["key"], raw_t, "exec", False, msg)
                    return {"ok": False, "error": msg}
                _, rel_posix, path_err = mcp_fs._resolve_safe_path(proj["root"], raw_t, allow_root=False)
                if not path_err:
                    safe_targets.append(rel_posix)
                elif _CHECK_UNITTEST_MOD_RE.match(raw_t):
                    safe_targets.append(raw_t)
                else:
                    msg = f"非法 unittest 目标: {raw_t!r}"
                    mcp_fs._audit(ctx, "project_check", proj["key"], raw_t, "exec", False, msg)
                    return {"ok": False, "error": msg}
        cmd = [sys.executable, "-m", "unittest", *(safe_targets if safe_targets else ["discover"])]
        target_summary = ",".join(safe_targets) if safe_targets else "discover"

    elif action == "pytest":
        safe_targets, p_err = _validate_check_paths(proj["root"], args.get("targets"), allow_root=True)
        if p_err:
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, p_err)
            return {"ok": False, "error": p_err}
        kw = str(args.get("keyword") or "").strip()
        if kw and not _CHECK_KEYWORD_RE.match(kw):
            msg = "pytest keyword 仅允许字母、数字、下划线、点、短横线和空格（≤120字符）"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}
        cmd = [sys.executable, "-m", "pytest", "-q", *(["-k", kw] if kw else []), *safe_targets]
        target_summary = ",".join(safe_targets) or (f"-k {kw}" if kw else "all")

    elif action == "audit_gate":
        gate_script = root_path / "tools" / "audit_gate.py"
        if not gate_script.is_file():
            msg = "当前项目不存在 tools/audit_gate.py"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}
        safe_scopes, s_err = _validate_check_paths(proj["root"], args.get("scope"), allow_root=True)
        if s_err:
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, s_err)
            return {"ok": False, "error": s_err}
        with_tests = bool(args.get("withTests", False))
        # audit_gate.py 的 --scope 接收单个逗号分隔字符串，而不是多个位置参数。
        cmd = [
            sys.executable,
            "tools/audit_gate.py",
            *(["--scope", ",".join(safe_scopes)] if safe_scopes else []),
            *(["--with-tests"] if with_tests else []),
        ]
        target_summary = ",".join(safe_scopes) or ("with-tests" if with_tests else "default")

    elif action == "line_budget":
        script = root_path / "tools" / "line_budget.py"
        if not script.is_file():
            return {"ok": False, "error": "当前项目不存在 tools/line_budget.py"}
        cmd = [sys.executable, "tools/line_budget.py", "--check"]
        target_summary = "line_budget"

    elif action == "cockpit_selftest":
        script = root_path / "tools" / "agent_board" / "cockpit_selftest.py"
        if not script.is_file():
            return {"ok": False, "error": "当前项目不存在 tools/agent_board/cockpit_selftest.py"}
        cmd = [sys.executable, "tools/agent_board/cockpit_selftest.py"]
        target_summary = "cockpit_selftest"

    elif action in ("ctx", "meta_find", "findex"):
        script_name = {"ctx": "ctx.py", "meta_find": "meta.py", "findex": "findex.py"}[action]
        script_path = root_path / "tools" / script_name
        if not script_path.is_file():
            msg = f"当前项目不存在 tools/{script_name}"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}
        q = str(args.get("query") or "").strip()
        max_q_len = 200 if action == "ctx" else 120
        if not q or len(q) > max_q_len or any(c in q for c in ("\r", "\n", "\x00")) or q.startswith("-"):
            msg = f"{action} 的 query 必须为 1..{max_q_len} 字符、无换行且不能以 '-' 开头"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}
        cmd = [sys.executable, f"tools/{script_name}", *(["find"] if action == "meta_find" else []), q]
        target_summary = q[:80]

    elif action in ("meta_file", "meta_impact"):
        meta_path = root_path / "tools" / "meta.py"
        if not meta_path.is_file():
            msg = "当前项目不存在 tools/meta.py"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}
        raw_targets = args.get("targets")
        raw_single = str(args.get("path") or "").strip()
        if raw_targets is not None:
            safe_targets, p_err = _validate_check_paths(proj["root"], raw_targets, allow_root=True)
            if p_err:
                mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, p_err)
                return {"ok": False, "error": p_err}
            target_one = safe_targets[0] if safe_targets else ""
        elif raw_single:
            safe_targets, p_err = _validate_check_paths(proj["root"], [raw_single], allow_root=True)
            if p_err:
                mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, p_err)
                return {"ok": False, "error": p_err}
            target_one = safe_targets[0]
        else:
            target_one = ""
        if not target_one:
            msg = f"{action} 需要指定 1 个目标文件路径（path 或 targets[0]）"
            mcp_fs._audit(ctx, "project_check", proj["key"], action, "exec", False, msg)
            return {"ok": False, "error": msg}
        sub = "file" if action == "meta_file" else "impact"
        cmd = [sys.executable, "tools/meta.py", sub, target_one]
        target_summary = target_one

    elif action == "tsc_check":
        npx_bin = shutil.which("npx.cmd" if os.name == "nt" else "npx") or shutil.which("npx")
        if not npx_bin:
            return {"ok": False, "error": "本机未找到 npx 可执行文件"}
        sub_dir_raw = str(args.get("cwd") or args.get("path") or "").strip()
        if not sub_dir_raw:
            sub_dir_raw = "frontend" if (not (root_path / "tsconfig.json").is_file() and (root_path / "frontend" / "tsconfig.json").is_file()) else "."
        sub_target, sub_rel, sub_err = mcp_fs._resolve_safe_path(proj["root"], sub_dir_raw, allow_root=True)
        if sub_err or sub_target is None or not sub_target.is_dir():
            return {"ok": False, "error": sub_err or f"目录不存在: {sub_dir_raw}"}
        if not (sub_target / "tsconfig.json").is_file():
            return {"ok": False, "error": f"{sub_rel or '.'} 不存在 tsconfig.json"}
        run_cwd = str(sub_target)
        cmd = [npx_bin, "tsc", "--noEmit"]
        target_summary = sub_rel or "."

    elif action == "go_test":
        if not (root_path / "go.mod").is_file():
            return {"ok": False, "error": "当前项目根目录不存在 go.mod"}
        go_bin = shutil.which("go")
        if not go_bin:
            return {"ok": False, "error": "本机未找到 go 可执行文件"}
        safe_targets, p_err = _validate_check_paths(proj["root"], args.get("targets"), allow_root=True)
        if p_err:
            return {"ok": False, "error": p_err}
        pkg_targets = [("./" + p if p and p != "." else "./...") for p in safe_targets] if safe_targets else ["./..."]
        kw = str(args.get("keyword") or "").strip()
        if kw and not _CHECK_KEYWORD_RE.match(kw):
            return {"ok": False, "error": "go_test keyword 仅允许字母、数字、下划线、点、短横线和空格（≤120字符）"}
        cmd = [go_bin, "test", *(["-run", kw] if kw else []), *pkg_targets]
        target_summary = ",".join(pkg_targets)

    elif action in ("cargo_check", "cargo_test"):
        if not (root_path / "Cargo.toml").is_file():
            return {"ok": False, "error": "当前项目根目录不存在 Cargo.toml"}
        cargo_bin = shutil.which("cargo")
        if not cargo_bin:
            return {"ok": False, "error": "本机未找到 cargo 可执行文件"}
        kw = str(args.get("keyword") or "").strip()
        if kw and not _CHECK_KEYWORD_RE.match(kw):
            return {"ok": False, "error": "cargo_test keyword 仅允许字母、数字、下划线、点、短横线和空格（≤120字符）"}
        if action == "cargo_check":
            cmd = [cargo_bin, "check"]
            target_summary = "cargo_check"
        else:
            cmd = [cargo_bin, "test", *([kw] if kw else [])]
            target_summary = kw or "all"

    is_bg = bool(args.get("background", False))
    if is_bg:
        default_to = 300
    else:
        default_to = 180 if action in ("mvn_test", "playwright_test", "npm_build", "cargo_test", "audit_gate") else 60
    timeout_sec = max(5, min(int(args.get("timeoutSec") or default_to), 600))
    max_chars = max(1000, min(int(args.get("maxChars") or 16000), 40000))

    env = _scrubbed_env()
    tools_dir = root_path / "tools"
    if tools_dir.is_dir():
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{tools_dir}{os.pathsep}{existing_pp}" if existing_pp else str(tools_dir)
    env["PYTHONIOENCODING"] = "utf-8"
    if action == "playwright_test":
        if args.get("basePort") is not None:
            env["E2E_BASE_URL"] = f"http://127.0.0.1:{int(args['basePort'])}"
        if args.get("workers") is not None:
            env["E2E_WORKERS"] = str(int(args["workers"]))
        elif not getattr(ctx, "is_local", True):
            env["E2E_WORKERS"] = "2"

    # Serialize heavy mutating checks per worktree root; lightweight syntax checks and
    # read-only intelligence actions bypass the heavy mutex via _NULL_LOCK.
    lock_key = f"{proj['key']}::{os.path.normcase(str(Path(proj['root']).resolve()))}"
    needs_heavy_lock = (
        needs_write
        and action not in READONLY_CHECK_ACTIONS
        and action not in LIGHTWEIGHT_SYNTAX_CHECK_ACTIONS
    )
    exec_lock = _project_exec_lock(lock_key) if needs_heavy_lock else _NULL_LOCK

    def _run_once(on_spawn: Callable[[subprocess.Popen[str]], None] | None = None) -> dict[str, Any]:
        started_epoch = time.time()
        t0 = time.perf_counter()
        try:
            with exec_lock:
                if on_spawn is not None:
                    proc = _run_proc(cmd, cwd=run_cwd, timeout=timeout_sec, env=env, on_spawn=on_spawn)
                else:
                    proc = _run_proc(cmd, cwd=run_cwd, timeout=timeout_sec, env=env)
            duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            out_text, err_text, truncated = _truncate_check_outputs(proc.stdout or "", proc.stderr or "", max_chars)
            ok = proc.returncode == 0 or (
                action == "npm_outdated" and proc.returncode == 1 and bool((proc.stdout or "").strip())
            )
            mcp_fs._step(ctx, "exec_check", f"执行 {action}", target=target_summary[:120], status="ok" if ok else "err", duration_ms=duration_ms, detail=f"exit={proc.returncode} truncated={truncated}")
            mcp_fs._audit(
                ctx,
                "project_check",
                proj["key"],
                f"{action}:{target_summary[:120]}",
                "exec",
                ok,
                f"exit={proc.returncode} ms={duration_ms}",
            )
            err_msg = ""
            if not ok:
                err_lines = [ln for ln in err_text.splitlines() if ln.strip()]
                err_msg = err_lines[-1] if err_lines else f"exit code {proc.returncode}"
            res: dict[str, Any] = {
                "ok": ok,
                "project": proj["key"],
                "isolationMode": proj.get("isolationMode", "direct"),
                "action": action,
                "exitCode": proc.returncode,
                "durationMs": duration_ms,
                "truncated": truncated,
                "stdout": out_text,
                "stderr": err_text,
                "error": err_msg,
            }
            if action == "playwright_test":
                artifacts = _collect_playwright_artifacts(Path(run_cwd), root_path, started_epoch)
                if artifacts:
                    res["artifacts"] = artifacts
                    try:
                        from . import mcp_observe
                        prefixes = [a["path"].rsplit("/", 1)[0] for a in artifacts if "/" in a.get("path", "")]
                        mcp_observe.register_dynamic_artifact_prefixes(str(root_path), prefixes)
                    except Exception:
                        pass
                if not ok and not (Path(run_cwd) / "node_modules").is_dir() and proj.get("isolationMode") == "worktree":
                    res["hint"] = "当前处于隔离 worktree 且缺少 node_modules，请先在主工作区或集成后运行 Playwright/npm 检查（workspace='main'）"
            return res
        except subprocess.TimeoutExpired as exc:
            duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            msg = f"{action} 执行超时（>{timeout_sec}s）"
            mcp_fs._audit(ctx, "project_check", proj["key"], f"{action}:{target_summary[:120]}", "exec", False, msg)
            out_raw = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            err_raw = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            out_text, err_text, truncated = _truncate_check_outputs(out_raw, err_raw, max_chars)
            timeout_hint = (
                f"后台校验任务已达到 {timeout_sec}s 超时上限，可显式增大 timeoutSec（最高 600s）或缩小 targets/keyword 测试范围后重试"
                if is_bg
                else "命令耗时较长，建议传 background=true 启动后台任务（默认超时 300s）并通过 action='job_status' 轮询结果"
            )
            res = {
                "ok": False,
                "project": proj["key"],
                "isolationMode": proj.get("isolationMode", "direct"),
                "action": action,
                "exitCode": -1,
                "durationMs": duration_ms,
                "truncated": truncated,
                "stdout": out_text,
                "stderr": err_text,
                "error": msg,
                "hint": timeout_hint,
            }
            if action == "playwright_test":
                artifacts = _collect_playwright_artifacts(Path(run_cwd), root_path, started_epoch)
                if artifacts:
                    res["artifacts"] = artifacts
            return res
        except Exception as exc:
            msg = f"{action} 执行失败: {exc}"
            mcp_fs._audit(ctx, "project_check", proj["key"], f"{action}:{target_summary[:120]}", "exec", False, msg)
            return {"ok": False, "error": msg}

    mcp_fs._step(ctx, "prepare_cmd", f"准备校验命令 ({action})", target=target_summary[:120], detail=" ".join(cmd[:4]))

    if is_bg:
        with _CHECK_JOBS_LOCK:
            running_cnt = sum(1 for j in _CHECK_JOBS.values() if j["status"] == "running")
            if running_cnt >= _MAX_RUNNING_CHECK_JOBS:
                return {"ok": False, "error": f"后台校验并发已达上限（最多 {_MAX_RUNNING_CHECK_JOBS} 个），请先等待或取消现有任务"}
            job_id = "chk_" + secrets.token_hex(6)
            job: dict[str, Any] = {
                "jobId": job_id,
                "status": "running",
                "project": proj["key"],
                "action": action,
                "target": target_summary[:120],
                "timeoutSec": timeout_sec,
                "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "finishedAt": "",
                "durationMs": None,
                "proc": None,
                "cancelRequested": False,
                "result": None,
            }
            _CHECK_JOBS[job_id] = job
            _CHECK_JOBS_ORDER.append(job_id)
            while len(_CHECK_JOBS_ORDER) > _MAX_CHECK_JOBS:
                old_id = _CHECK_JOBS_ORDER.pop(0)
                if old_id != job_id and _CHECK_JOBS.get(old_id, {}).get("status") != "running":
                    _CHECK_JOBS.pop(old_id, None)

        def _bg_worker() -> None:
            def _on_spawn(proc: subprocess.Popen[str]) -> None:
                kill_now = False
                with _CHECK_JOBS_LOCK:
                    j = _CHECK_JOBS.get(job_id)
                    if j is not None:
                        j["proc"] = proc
                        kill_now = bool(j.get("cancelRequested"))
                if kill_now:
                    _kill_process_tree(proc.pid)

            res = _run_once(_on_spawn)
            with _CHECK_JOBS_LOCK:
                j = _CHECK_JOBS.get(job_id)
                if j is not None:
                    j["proc"] = None
                    j["result"] = res
                    j["durationMs"] = res.get("durationMs")
                    j["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                    if j.get("cancelRequested"):
                        j["status"] = "cancelled"
                    else:
                        j["status"] = "succeeded" if res.get("ok") else "failed"

        threading.Thread(target=_bg_worker, name=f"mcp-chk-{job_id}", daemon=True).start()
        return {
            "ok": True,
            "background": True,
            "jobId": job_id,
            "status": "running",
            "project": proj["key"],
            "isolationMode": proj.get("isolationMode", "direct"),
            "action": action,
            "timeoutSec": timeout_sec,
        }

    # Auto-detach slow checks when remote caller did not explicitly pass background=False
    raw_detach = args.get("autoDetachAfterSec")
    if raw_detach is not None:
        detach_sec = max(0, min(int(raw_detach), 120))
    elif not getattr(ctx, "is_local", True) and "background" not in args and action in _SLOW_AUTO_DETACH_ACTIONS:
        detach_sec = 25
    else:
        detach_sec = 0

    if detach_sec > 0:
        done_evt = threading.Event()
        holder: dict[str, Any] = {}
        with _CHECK_JOBS_LOCK:
            running_cnt = sum(1 for j in _CHECK_JOBS.values() if j["status"] == "running")
            if running_cnt >= _MAX_RUNNING_CHECK_JOBS:
                return _run_once()
            job_id = "chk_" + secrets.token_hex(6)
            job = {
                "jobId": job_id,
                "status": "running",
                "project": proj["key"],
                "action": action,
                "target": target_summary[:120],
                "timeoutSec": timeout_sec,
                "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "finishedAt": "",
                "durationMs": None,
                "proc": None,
                "cancelRequested": False,
                "result": None,
            }
            _CHECK_JOBS[job_id] = job
            _CHECK_JOBS_ORDER.append(job_id)
            while len(_CHECK_JOBS_ORDER) > _MAX_CHECK_JOBS:
                old_id = _CHECK_JOBS_ORDER.pop(0)
                if old_id != job_id and _CHECK_JOBS.get(old_id, {}).get("status") != "running":
                    _CHECK_JOBS.pop(old_id, None)

        def _detach_worker() -> None:
            def _on_spawn(proc: subprocess.Popen[str]) -> None:
                kill_now = False
                with _CHECK_JOBS_LOCK:
                    j = _CHECK_JOBS.get(job_id)
                    if j is not None:
                        j["proc"] = proc
                        kill_now = bool(j.get("cancelRequested"))
                if kill_now:
                    _kill_process_tree(proc.pid)

            res = _run_once(_on_spawn)
            holder["result"] = res
            with _CHECK_JOBS_LOCK:
                j = _CHECK_JOBS.get(job_id)
                if j is not None:
                    j["proc"] = None
                    j["result"] = res
                    j["durationMs"] = res.get("durationMs")
                    j["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                    if j.get("cancelRequested"):
                        j["status"] = "cancelled"
                    else:
                        j["status"] = "succeeded" if res.get("ok") else "failed"
            done_evt.set()

        threading.Thread(target=_detach_worker, name=f"mcp-chk-{job_id}", daemon=True).start()
        if done_evt.wait(timeout=float(detach_sec)):
            return holder["result"]
        return {
            "ok": True,
            "detached": True,
            "background": True,
            "jobId": job_id,
            "status": "running",
            "project": proj["key"],
            "action": action,
            "elapsedMs": detach_sec * 1000,
            "nextAction": {"tool": "project_check", "arguments": {"action": "job_status", "jobId": job_id}},
            "hint": f"校验耗时超过 {detach_sec}s 已自动转入后台，请用 project_check(action='job_status', jobId='{job_id}') 查询结果。",
        }

    return _run_once()
