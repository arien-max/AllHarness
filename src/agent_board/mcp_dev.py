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
import shutil
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from typing import Any

from . import mcp_settings

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_SENSITIVE_ENV_RE = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|PRIVATE)", re.IGNORECASE)

_EXEC_LOCKS_GUARD = threading.Lock()
_EXEC_LOCKS: dict[str, threading.Lock] = {}
_NULL_LOCK = nullcontext()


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
})

ALLOWED_CHECK_ACTIONS = (
    "unittest",
    "pytest",
    "py_compile",
    "node_check",
    "npm_test",
    "npm_build",
    "npm_lint",
    "mvn_compile",
    "mvn_test",
    "audit_gate",
    "line_budget",
    "cockpit_selftest",
    "ctx",
    "meta_find",
    "meta_file",
    "meta_impact",
    "findex",
)

_CHECK_KEYWORD_RE = re.compile(r"^[A-Za-z0-9_.\-#$* ]{1,120}$")
_CHECK_UNITTEST_MOD_RE = re.compile(r"^[A-Za-z0-9_./\\-]{1,200}$")
_SAFE_REF_RE = re.compile(r"^[A-Za-z0-9_./@^~:\-]{1,120}$")
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,119}$")
_SAFE_MODULE_RE = re.compile(r"^[A-Za-z0-9_.\-/]{1,80}$")
_NPM_SCRIPT_MAP = {
    "npm_test": "test",
    "npm_build": "build",
    "npm_lint": "lint",
}


def _run_proc(cmd: list[str], *, cwd: str, timeout: int, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
        creationflags=_CREATE_NO_WINDOW,
    )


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
    # Build/test failures live at the TAIL of the output: keep the end of the
    # stream so the agent sees the actual error instead of a long compile preamble.
    out_text = ("... (stdout truncated)\n" + stdout[-out_budget:]) if out_trunc else stdout
    err_text = ("... (stderr truncated)\n" + stderr[-err_budget:]) if err_trunc else stderr
    if not out_trunc and not err_trunc:
        remain = max(200, max_chars - len(out_text))
        err_text = "... (stderr truncated)\n" + err_text[-remain:]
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

    proj, err = mcp_fs._resolve_project(ctx, args.get("project", ""), write=False, tool="project_info")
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

    if (root / "pom.xml").is_file():
        stacks.append("java-maven")
        available_checks.extend(["mvn_compile", "mvn_test"])
    if (root / "go.mod").is_file():
        stacks.append("go")
    if (root / "Cargo.toml").is_file():
        stacks.append("rust")

    if (root / "tools" / "audit_gate.py").is_file():
        stacks.append("flowops-tools")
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
        "availableChecks": available_checks,
        "git": git_info,
    }


def exec_git_log(args: dict[str, Any], ctx) -> dict[str, Any]:
    from . import mcp_fs

    rel_arg = str(args.get("path") or "")
    proj, err = mcp_fs._resolve_project(ctx, args.get("project", ""), write=False, tool="git_log", rel_path=rel_arg)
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

    proj, err = mcp_fs._resolve_project(ctx, args.get("project", ""), write=False, tool="git_show")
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
        proc = _run_git_write(cmd, cwd=proj["root"], timeout=12)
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

        proc = _run_git_write(cmd, cwd=proj["root"], timeout=12)
        ok = proc.returncode == 0
        detail = f"{action} {safe_branch}" + ("" if ok else f": {proc.stderr.strip()[:120]}")
        mcp_fs._audit(ctx, "git_branch", proj["key"], safe_branch, "write", ok, detail)
        if not ok:
            return {"ok": False, "error": proc.stderr.strip() or proc.stdout.strip() or "切换分支失败"}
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

    raw_paths = args.get("paths")
    str_paths = [str(x) for x in raw_paths if isinstance(x, str)] if isinstance(raw_paths, list) else []
    if str_paths:
        proj, err = mcp_fs._resolve_project_for_paths(ctx, args.get("project", ""), str_paths, write=True, tool="git_restore")
    else:
        proj, err = mcp_fs._resolve_project(ctx, args.get("project", ""), write=True, tool="git_restore")
    if err or proj is None:
        return {"ok": False, "error": err}

    safe_paths, p_err = _validate_check_paths(proj["root"], args.get("paths"), allow_root=False, max_items=20)
    if p_err or not safe_paths:
        msg = p_err or "paths 必须包含至少 1 个需要恢复的相对文件路径"
        mcp_fs._audit(ctx, "git_restore", proj["key"], "", "write", False, msg)
        return {"ok": False, "error": msg}

    cmd = ["git", "checkout", "--", *safe_paths]
    try:
        proc = _run_git_write(cmd, cwd=proj["root"], timeout=12)
        ok = proc.returncode == 0
        mcp_fs._audit(ctx, "git_restore", proj["key"], ",".join(safe_paths)[:160], "write", ok, proc.stderr.strip()[:120])
        if not ok:
            return {"ok": False, "error": proc.stderr.strip() or "git restore 失败"}
        return {"ok": True, "project": proj["key"], "restoredPaths": safe_paths}
    except Exception as exc:
        return {"ok": False, "error": f"git restore 执行失败: {exc}"}


def exec_git_commit(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Explicitly stage ONLY validated safe paths and commit them without sweeping unrelated dirty files."""
    from . import mcp_fs

    raw_paths = args.get("paths")
    str_paths = [str(x) for x in raw_paths if isinstance(x, str)] if isinstance(raw_paths, list) else []
    if str_paths:
        proj, err = mcp_fs._resolve_project_for_paths(ctx, args.get("project", ""), str_paths, write=True, tool="git_commit")
    else:
        proj, err = mcp_fs._resolve_project(ctx, args.get("project", ""), write=True, tool="git_commit")
    if err or proj is None:
        return {"ok": False, "error": err}

    message = str(args.get("message") or "").strip()
    if not message or len(message) > 2000:
        msg = "commit message 不能为空且不超过 2000 字符"
        mcp_fs._audit(ctx, "git_commit", proj["key"], "", "write", False, msg)
        return {"ok": False, "error": msg}

    safe_paths, p_err = _validate_check_paths(proj["root"], args.get("paths"), allow_root=False, max_items=50)
    if p_err or not safe_paths:
        msg = p_err or "paths 必须显式列出至少 1 个要提交的相对文件路径（禁止整仓盲提）"
        mcp_fs._audit(ctx, "git_commit", proj["key"], "", "write", False, msg)
        return {"ok": False, "error": msg}

    try:
        from . import worktree_mgr

        with worktree_mgr.git_repo_lock(proj["root"]):
            add_proc = _run_git_write(["git", "add", "--sparse", "--", *safe_paths], cwd=proj["root"], timeout=15)
            if add_proc.returncode != 0:
                err_txt = add_proc.stderr.strip() or "git add 失败"
                mcp_fs._audit(ctx, "git_commit", proj["key"], ",".join(safe_paths)[:160], "write", False, err_txt[:160])
                return {"ok": False, "error": err_txt}

            # 使用 `-- <paths>` 确保仅提交本次声明的文件，绝不捎带工作区其他已暂存的无关改动。
            commit_proc = _run_git_write(["git", "commit", "-m", message, "--", *safe_paths], cwd=proj["root"], timeout=30)
            if commit_proc.returncode != 0:
                err_txt = (commit_proc.stderr or commit_proc.stdout).strip() or "git commit 失败"
                mcp_fs._audit(ctx, "git_commit", proj["key"], ",".join(safe_paths)[:160], "write", False, err_txt[:160])
                return {"ok": False, "error": err_txt}

        rev_proc = _run_proc(["git", "rev-parse", "HEAD"], cwd=proj["root"], timeout=6)
        br_proc = _run_proc(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=proj["root"], timeout=6)
        full_hash = rev_proc.stdout.strip() if rev_proc.returncode == 0 else ""
        branch = br_proc.stdout.strip() if br_proc.returncode == 0 else ""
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


def exec_project_check(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Run a whitelisted verification or code-intelligence command inside an authorized project."""
    from . import mcp_fs

    # pytest/npm/mvn/py_compile all execute project-controlled code that can write
    # files, spawn processes and read the environment — semantically they ARE write
    # operations, so they must pass the same gate as fs_write (operator + writable
    # project + remote-write switch). Only pure code-intelligence actions stay read.
    action = str(args.get("action") or "").strip().lower()
    needs_write = action in ALLOWED_CHECK_ACTIONS and action not in READONLY_CHECK_ACTIONS
    proj, err = mcp_fs._resolve_project(ctx, args.get("project", ""), write=needs_write, tool="project_check")
    if (err or proj is None) and isinstance(err, str) and "多个活跃任务" in err:
        hint = ""
        for key in ("targets", "scope"):
            items = args.get(key)
            if isinstance(items, list) and items and isinstance(items[0], str) and items[0].strip():
                hint = items[0].strip()
                break
        if not hint and isinstance(args.get("path"), str) and args["path"].strip():
            hint = args["path"].strip()
        if hint:
            proj_hint, err_hint = mcp_fs._resolve_project(
                ctx, args.get("project", ""), write=needs_write, tool="project_check", rel_path=hint
            )
            if not err_hint and proj_hint is not None:
                proj, err = proj_hint, ""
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
        mcp_fs._audit(ctx, "project_check", proj["key"], f"node_check:{','.join(safe_paths)[:100]}", "exec", code == 0, f"exit={code} ms={duration_ms}")
        return {
            "ok": code == 0,
            "project": proj["key"],
            "action": action,
            "exitCode": code,
            "durationMs": duration_ms,
            "truncated": trunc,
            "stdout": out_t,
            "stderr": err_t,
            "error": err_t.splitlines()[-1] if code != 0 and err_t else "",
        }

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

    elif action in ("mvn_compile", "mvn_test"):
        if not (root_path / "pom.xml").is_file():
            return {"ok": False, "error": "当前项目根目录不存在 pom.xml"}
        mvn_bin = shutil.which("mvn.cmd" if os.name == "nt" else "mvn") or shutil.which("mvn")
        if not mvn_bin:
            return {"ok": False, "error": "本机未找到 mvn 可执行文件"}
        module = str(args.get("module") or "").strip()
        if module and (not _SAFE_MODULE_RE.match(module) or ".." in module or module.startswith("-")):
            return {"ok": False, "error": f"非法 Maven 模块名: {module!r}"}
        kw = str(args.get("keyword") or "").strip()
        if kw and not _CHECK_KEYWORD_RE.match(kw):
            return {"ok": False, "error": "mvn_test keyword/test 仅允许类名与方法通配（≤120字符）"}
        if action == "mvn_compile":
            cmd = [mvn_bin, "-B", "-q", "test-compile"]
        else:
            cmd = [mvn_bin, "-B", "test"]
            if kw:
                cmd.append(f"-Dtest={kw}")
        if module:
            cmd.extend(["-pl", module])
        target_summary = f"{module or 'all'}{(':' + kw) if kw else ''}"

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

    timeout_sec = max(5, min(int(args.get("timeoutSec") or 60), 180))
    max_chars = max(1000, min(int(args.get("maxChars") or 16000), 40000))

    env = _scrubbed_env()
    tools_dir = root_path / "tools"
    if tools_dir.is_dir():
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{tools_dir}{os.pathsep}{existing_pp}" if existing_pp else str(tools_dir)
    env["PYTHONIOENCODING"] = "utf-8"

    # Serialize mutating checks per worktree root: separate worktrees run in parallel,
    # while concurrent checks inside the same working tree serialize safely.
    lock_key = os.path.normcase(str(root_path))
    exec_lock = _project_exec_lock(lock_key) if needs_write else _NULL_LOCK

    t0 = time.perf_counter()
    try:
        with exec_lock:
            proc = _run_proc(cmd, cwd=run_cwd, timeout=timeout_sec, env=env)
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        out_text, err_text, truncated = _truncate_check_outputs(proc.stdout or "", proc.stderr or "", max_chars)
        ok = proc.returncode == 0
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
        return {
            "ok": ok,
            "project": proj["key"],
            "action": action,
            "exitCode": proc.returncode,
            "durationMs": duration_ms,
            "truncated": truncated,
            "stdout": out_text,
            "stderr": err_text,
            "error": err_msg,
        }
    except subprocess.TimeoutExpired as exc:
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        msg = f"{action} 执行超时（>{timeout_sec}s）"
        mcp_fs._audit(ctx, "project_check", proj["key"], f"{action}:{target_summary[:120]}", "exec", False, msg)
        out_raw = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err_raw = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        out_text, err_text, truncated = _truncate_check_outputs(out_raw, err_raw, max_chars)
        return {
            "ok": False,
            "project": proj["key"],
            "action": action,
            "exitCode": -1,
            "durationMs": duration_ms,
            "truncated": truncated,
            "stdout": out_text,
            "stderr": err_text,
            "error": msg,
        }
    except Exception as exc:
        msg = f"{action} 执行失败: {exc}"
        mcp_fs._audit(ctx, "project_check", proj["key"], f"{action}:{target_summary[:120]}", "exec", False, msg)
        return {"ok": False, "error": msg}
