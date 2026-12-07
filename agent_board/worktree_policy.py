"""Worktree 统一隔离决策引擎、策略加载器与冲突记忆（零外部依赖）。

将分散在 mcp_fs / autonomy_engine / harness / chat_runtime / agent_mesh 的
隔离判断收敛为单一事实源，并基于项目策略与历史冲突热度给出可解释评分。
"""
from __future__ import annotations

import json
import logging
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from typing import Any

from . import env_compat

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_HALF_LIFE_SEC = 7.0 * 86400.0
_MAX_MEMORY_ENTRIES = 2000

DEFAULT_POLICY: dict[str, Any] = {
    "maxKeep": 15,
    "snapshotKeep": 30,
    "archiveKeep": 60,
    "poolSize": 0,
    "branchGcMinAgeSec": 3600,
    "managedBranchPrefixes": ["board/", "mcp/", "mas/", "collab/"],
    "hotspots": [],
    "unionFiles": [],
    "regenerate": [],
    "integrateVerify": [],
    "radarIntervalSec": 300,
    "autoSync": "notify",
    "dirConcurrencyThreshold": 3,
    "autoIsolateOnClaim": True,
    "autoCleanOnClose": True,
    "cleanOrphanGraceSec": 300,
    "staleDirtyGcSec": 21600,
    "ignoreClientHistorySources": ["codex"],
}

HIGH_IMPACT_BASENAMES = frozenset({
    "pyproject.toml",
    "cargo.toml",
    "go.mod",
    "pom.xml",
    "package.json",
    "package-lock.json",
    "makefile",
    "dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
})

HIGH_IMPACT_PATH_PARTS = (
    "/security",
    "/auth/",
    "schemainitializer",
    "/storage.py",
    "/api.py",
    "/mcp_http.py",
    "/mcp_catalog.py",
    "/mcp_fs.py",
    "/mcp_dev.py",
    "/mcp_oauth.py",
    "/worktree_mgr.py",
    "application.yml",
    "application-prod.yml",
)

_POLICY_CACHE_LOCK = threading.Lock()
_POLICY_CACHE: dict[str, tuple[tuple[float | None, float | None], dict[str, Any]]] = {}
_GLOB_CACHE: dict[str, re.Pattern[str]] = {}
_GLOB_CACHE_LOCK = threading.Lock()
_MEMORY_FILE_LOCK = threading.Lock()


def norm_scope_entry(entry: Any) -> str:
    """规范化任务 scope 条目（去掉 @project:: 前缀与首尾斜杠）。"""
    s = str(entry or "").replace("\\", "/").strip().strip("/")
    if s.startswith("@") and "::" in s:
        s = s.split("::", 1)[1].strip().strip("/")
    return s


def glob_match(rel_path: str, pattern: str) -> bool:
    """轻量 POSIX 路径 glob 匹配；不含 '/' 的模式同时匹配文件 basename。"""
    rel = str(rel_path or "").replace("\\", "/").strip().strip("/")
    pat = str(pattern or "").replace("\\", "/").strip().strip("/")
    if not rel or not pat:
        return False
    with _GLOB_CACHE_LOCK:
        regex = _GLOB_CACHE.get(pat)
        if regex is None:
            out: list[str] = ["^"]
            i = 0
            n = len(pat)
            while i < n:
                if pat.startswith("**/", i):
                    out.append("(?:.*/)?")
                    i += 3
                elif pat.startswith("**", i):
                    out.append(".*")
                    i += 2
                elif pat[i] == "*":
                    out.append("[^/]*")
                    i += 1
                elif pat[i] == "?":
                    out.append("[^/]")
                    i += 1
                else:
                    out.append(re.escape(pat[i]))
                    i += 1
            out.append("$")
            regex = re.compile("".join(out))
            if len(_GLOB_CACHE) < 512:
                _GLOB_CACHE[pat] = regex
    if regex.match(rel):
        return True
    if "/" not in pat:
        base = rel.rsplit("/", 1)[-1]
        if regex.match(base):
            return True
    return False


def _clamp_int(val: Any, default: int, low: int, high: int) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, n))


def _str_list(val: Any, default: list[str]) -> list[str]:
    if not isinstance(val, list):
        return list(default)
    return [str(x).strip() for x in val if str(x).strip()]


def _cmd_entries(val: Any) -> list[dict[str, Any]]:
    if not isinstance(val, list):
        return []
    out: list[dict[str, Any]] = []
    for item in val:
        if not isinstance(item, dict):
            continue
        glob_str = str(item.get("glob") or "").strip()
        raw_cmd = item.get("cmd")
        if not glob_str or not isinstance(raw_cmd, list):
            continue
        cmd = [str(c) for c in raw_cmd if str(c).strip()]
        if not cmd:
            continue
        out.append({
            "glob": glob_str,
            "cmd": cmd,
            "timeoutSec": _clamp_int(item.get("timeoutSec"), 60, 1, 600),
        })
    return out


def _file_mtime(p: Path) -> float | None:
    try:
        return p.stat().st_mtime
    except OSError:
        return None


def load_worktree_policy(repo_root: str | Path | None) -> dict[str, Any]:
    """从 `.allharness/policy.json`（兼容旧项目配置目录）加载并缓存 worktree 策略。"""
    if not repo_root:
        return dict(DEFAULT_POLICY)
    root = Path(repo_root).resolve()
    p1 = root / getattr(env_compat, "LEGACY_CONFIG_DIR_NAME", ".flow" + "ops") / "policy.json"
    p2 = root / getattr(env_compat, "CONFIG_DIR_NAME", ".allharness") / "policy.json"
    mtimes = (_file_mtime(p1), _file_mtime(p2))
    key = str(root)
    with _POLICY_CACHE_LOCK:
        cached = _POLICY_CACHE.get(key)
        if cached is not None and cached[0] == mtimes:
            return dict(cached[1])

    merged: dict[str, Any] = dict(DEFAULT_POLICY)
    for cfg_path in (p1, p2):
        if not cfg_path.is_file():
            continue
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        wt = raw.get("worktree") if isinstance(raw, dict) else None
        if not isinstance(wt, dict):
            continue
        for k, v in wt.items():
            if k in DEFAULT_POLICY:
                merged[k] = v

    auto_sync_raw = str(merged.get("autoSync") or "notify").strip().lower()
    if auto_sync_raw not in ("notify", "rebase", "off"):
        auto_sync_raw = "notify"
    sanitized: dict[str, Any] = {
        "maxKeep": _clamp_int(merged.get("maxKeep"), 15, 1, 200),
        "snapshotKeep": _clamp_int(merged.get("snapshotKeep"), 30, 0, 500),
        "archiveKeep": _clamp_int(merged.get("archiveKeep"), 60, 0, 1000),
        "poolSize": _clamp_int(merged.get("poolSize"), 0, 0, 8),
        "branchGcMinAgeSec": _clamp_int(merged.get("branchGcMinAgeSec"), 3600, 0, 31_536_000),
        "managedBranchPrefixes": _str_list(merged.get("managedBranchPrefixes"), DEFAULT_POLICY["managedBranchPrefixes"]),
        "hotspots": _str_list(merged.get("hotspots"), []),
        "unionFiles": _str_list(merged.get("unionFiles"), []),
        "regenerate": _cmd_entries(merged.get("regenerate")),
        "integrateVerify": _cmd_entries(merged.get("integrateVerify")),
        "radarIntervalSec": _clamp_int(merged.get("radarIntervalSec"), 300, 10, 86400),
        "autoSync": auto_sync_raw,
        "dirConcurrencyThreshold": _clamp_int(merged.get("dirConcurrencyThreshold"), 3, 2, 20),
        "autoIsolateOnClaim": bool(merged.get("autoIsolateOnClaim", True)),
        "autoCleanOnClose": bool(merged.get("autoCleanOnClose", True)),
        "cleanOrphanGraceSec": _clamp_int(merged.get("cleanOrphanGraceSec"), 300, 0, 86400),
        "staleDirtyGcSec": _clamp_int(merged.get("staleDirtyGcSec"), 21600, 300, 31_536_000),
        "ignoreClientHistorySources": _str_list(merged.get("ignoreClientHistorySources"), DEFAULT_POLICY["ignoreClientHistorySources"]),
    }
    with _POLICY_CACHE_LOCK:
        _POLICY_CACHE[key] = (mtimes, sanitized)
    return dict(sanitized)


@contextmanager
def _cross_process_lock(lock_path: Path | None):
    """Best-effort cross-process advisory file lock (msvcrt on Windows, fcntl on POSIX)."""
    if lock_path is None:
        yield
        return
    fh = None
    locked = False
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(lock_path, "a+b")
        if os.name == "nt":
            import msvcrt
            deadline = time.monotonic() + 2.0
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        logging.warning("worktree_policy cross-process lock timeout (%s)", lock_path)
                        break
                    time.sleep(0.01)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            locked = True
    except Exception as exc:
        logging.warning("worktree_policy cross-process lock degraded (%s): %s", lock_path, exc)
    try:
        yield
    finally:
        if fh is not None:
            try:
                if locked:
                    if os.name == "nt":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                fh.close()
            except Exception:
                pass


class ConflictMemory:
    """基于 7 天半衰期指数衰减的冲突路径热度记忆（带跨进程文件锁与降级日志）。"""

    def __init__(self, state_dir: str | Path | None) -> None:
        base = Path(state_dir).resolve() if state_dir else None
        self.path: Path | None = (base / "worktree-conflict-memory.json" if base else None)
        self.lock_path: Path | None = (base / "worktree-conflict-memory.lock" if base else None)
        self.degraded: bool = False

    def _load(self) -> dict[str, dict[str, float]]:
        if not self.path or not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return {}
            out: dict[str, dict[str, float]] = {}
            for k, v in raw.items():
                if isinstance(k, str) and isinstance(v, dict):
                    out[k] = {
                        "score": float(v.get("score") or 0.0),
                        "ts": float(v.get("ts") or 0.0),
                    }
            return out
        except Exception as exc:
            self.degraded = True
            logging.warning("ConflictMemory._load failed (%s): %s", self.path, exc)
            return {}

    def _save(self, data: dict[str, dict[str, float]]) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".wt-mem-", suffix=".tmp", dir=str(self.path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, ensure_ascii=False, indent=2)
                os.replace(tmp_name, self.path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        except Exception as exc:
            self.degraded = True
            logging.warning("ConflictMemory._save failed (%s): %s", self.path, exc)

    @staticmethod
    def _decayed(entry: dict[str, float] | None, now: float) -> float:
        if not entry:
            return 0.0
        dt = max(0.0, now - float(entry.get("ts") or now))
        return float(entry.get("score") or 0.0) * math.exp(-math.log(2.0) * dt / _HALF_LIFE_SEC)

    def record(self, paths: list[str] | tuple[str, ...], weight: float = 1.0) -> None:
        if not self.path or not paths:
            return
        now = time.time()
        try:
            with _MEMORY_FILE_LOCK, _cross_process_lock(self.lock_path):
                data = self._load()
                for raw_p in paths:
                    rel = norm_scope_entry(raw_p)
                    if not rel:
                        continue
                    prev = self._decayed(data.get(rel), now)
                    data[rel] = {"score": round(prev + float(weight), 4), "ts": now}
                if len(data) > _MAX_MEMORY_ENTRIES:
                    ranked = sorted(
                        data.items(),
                        key=lambda kv: self._decayed(kv[1], now),
                        reverse=True,
                    )[:_MAX_MEMORY_ENTRIES]
                    data = dict(ranked)
                self._save(data)
        except Exception as exc:
            self.degraded = True
            logging.warning("ConflictMemory.record failed (%s): %s", self.path, exc)

    def score(self, path: str) -> float:
        if not self.path:
            return 0.0
        rel = norm_scope_entry(path)
        if not rel:
            return 0.0
        now = time.time()
        try:
            with _MEMORY_FILE_LOCK:
                data = self._load()
            total = self._decayed(data.get(rel), now)
            parts = rel.split("/")
            for i in range(1, len(parts)):
                parent = "/".join(parts[:i])
                total += 0.5 * self._decayed(data.get(parent), now)
            return round(total, 4)
        except Exception:
            return 0.0

    def top(self, n: int = 10) -> list[dict[str, Any]]:
        if not self.path:
            return []
        now = time.time()
        try:
            with _MEMORY_FILE_LOCK:
                data = self._load()
            items = [
                {"path": k, "score": round(self._decayed(v, now), 4), "ts": v.get("ts", 0.0)}
                for k, v in data.items()
            ]
            items = [it for it in items if it["score"] > 0.001]
            items.sort(key=lambda x: x["score"], reverse=True)
            return items[:max(1, int(n))]
        except Exception:
            return []


def detect_self_isolated_worktree(repo_root: Path, cwd: str) -> tuple[str, str]:
    """判断给定 cwd 是否位于非主 worktree（含 .codex/.claude），返回 (kind, resolved_wt_root)。"""
    raw = str(cwd or "").strip()
    if not raw:
        return "", ""
    norm = raw.replace("\\", "/").rstrip("/")
    kind_hint = ""
    if "/.codex/worktrees/" in norm or norm.endswith("/.codex/worktrees"):
        kind_hint = "codex"
    elif "/.claude/worktrees/" in norm or norm.endswith("/.claude/worktrees"):
        kind_hint = "claude"
    try:
        cwd_res = Path(raw).resolve()
        root_res = repo_root.resolve()
        if os.path.normcase(str(cwd_res)) == os.path.normcase(str(root_res)):
            return "", ""
        proc = subprocess.run(
            ["git", "-C", str(root_res), "worktree", "list", "--porcelain"],
            capture_output=True, text=True, timeout=4, stdin=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if not line.startswith("worktree "):
                    continue
                wt_res = Path(line[9:].strip()).resolve()
                if os.path.normcase(str(wt_res)) == os.path.normcase(str(root_res)):
                    continue
                try:
                    cwd_res.relative_to(wt_res)
                    return (kind_hint or "worktree"), str(wt_res)
                except ValueError:
                    continue
    except Exception:
        pass
    if kind_hint:
        return kind_hint, ""
    return "", ""


def _detect_self_isolated_cwd(repo_root: Path, cwd: str) -> str:
    """判断给定 cwd 是否已经位于非主 worktree（含 .codex/.claude），避免二次嵌套隔离。"""
    return detect_self_isolated_worktree(repo_root, cwd)[0]


def _find_scope_overlaps(
    tid: int,
    rel_norm: str,
    rel_parent: str,
    active_tasks: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    *,
    repo_root: str | Path | None = None,
    self_scopes: list[str] | tuple[str, ...] = (),
    self_agent: str = "",
) -> list[str]:
    from .store_helpers import _overlap

    mine = [s for s in (self_scopes or ([rel_norm] if rel_norm else [])) if s]
    if not mine:
        return []
    overlaps: list[str] = []
    for row in active_tasks or ():
        try:
            row_id = int(row.get("id") or 0)
        except (TypeError, ValueError):
            row_id = 0
        if tid > 0 and row_id == tid:
            continue
        if self_agent and str(row.get("agent") or "") == self_agent:
            continue
        if str(row.get("intent") or "edit") == "read":
            continue
        if str(row.get("worktree") or row.get("worktreePath") or "").strip():
            continue
        other = [norm_scope_entry(s) for s in (row.get("fullScope") or row.get("scope") or ()) if norm_scope_entry(s)]
        if not other:
            continue
        hits = _overlap(mine, other, repo_root=repo_root)
        if not hits:
            continue
        exact_file = next((p for p, k in hits if k == "file"), "")
        if exact_file:
            overlaps.append(f"same_file_overlap:{row.get('id')}:{exact_file}")
        else:
            overlaps.append(f"concurrent_overlap:{row.get('id')}")
        break
    return overlaps


def _find_hotspot_contention(
    tid: int,
    scopes: list[str],
    rel_norm: str,
    active_tasks: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    hotspots: list[str],
) -> str:
    if not hotspots or not active_tasks:
        return ""
    cand_paths = list(scopes)
    if rel_norm and rel_norm not in cand_paths:
        cand_paths.append(rel_norm)
    for g in hotspots:
        self_hits = any(p in (".", "*") or glob_match(p, g) for p in cand_paths)
        if not self_hits:
            continue
        for row in active_tasks:
            try:
                row_id = int(row.get("id") or 0)
            except (TypeError, ValueError):
                row_id = 0
            if tid > 0 and row_id == tid:
                continue
            other_scopes = [norm_scope_entry(s) for s in (row.get("fullScope") or row.get("scope") or ()) if norm_scope_entry(s)]
            if any(os_p in (".", "*") or glob_match(os_p, g) for os_p in other_scopes):
                return f"hotspot_contention:{g}:{row.get('id') or row.get('key') or '?'}"
    return ""


def _explain_score(reasons: list[str]) -> int:
    total = 0
    for r in reasons:
        if r.startswith("same_file_overlap"):
            total += 45
        elif r.startswith("concurrent_overlap") or r == "known_overlap":
            total += 40
        elif r.startswith("dir_concurrency"):
            total += 35
        elif r == "core_file":
            total += 30
        elif r.startswith("hotspot_contention"):
            total += 30
        elif r == "broad_or_missing_scope":
            total += 20
        elif r.startswith("directory_scope"):
            total += 20
        elif r.startswith("structural_op"):
            total += 20
        elif r.startswith("hot_path"):
            total += 15
        elif r == "large_payload":
            total += 10
    return total


def decide_isolation(
    *,
    repo_root: str | Path,
    task: dict[str, Any] | None = None,
    active_tasks: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    rel_path: str = "",
    tool: str = "",
    edit_bytes: int = 0,
    purpose: str = "write",
    requested: str = "auto",
    gateway_mode: str = "smart",
    state_dir: str | Path | None = None,
    cwd: str = "",
    known_overlap: bool | None = None,
) -> dict[str, Any]:
    """统一判断任务/会话/写操作应采用的隔离模式：readonly | direct | worktree | serialize。"""
    root = Path(repo_root).resolve() if repo_root else Path(".").resolve()
    task_obj = task or {}
    try:
        tid = int(task_obj.get("id") or 0)
    except (TypeError, ValueError):
        tid = 0
    purpose_n = str(purpose or "write").strip().lower()
    req_n = str(requested or "auto").strip().lower()
    gw_n = str(gateway_mode or "smart").strip().lower()
    rel_norm = norm_scope_entry(rel_path)
    rel_parent = rel_norm.rsplit("/", 1)[0] if "/" in rel_norm else ""
    scopes = [norm_scope_entry(s) for s in (task_obj.get("fullScope") or task_obj.get("scope") or ()) if norm_scope_entry(s)]

    policy = load_worktree_policy(root)
    hotspots = list(policy.get("hotspots") or ())
    signals: dict[str, Any] = {
        "purpose": purpose_n,
        "requested": req_n,
        "gatewayMode": gw_n,
        "overlap": bool(known_overlap) if known_overlap is not None else False,
        "hotspotContention": False,
        "memoryScore": 0.0,
        "editBytes": int(edit_bytes or 0),
    }

    def _ret(mode: str, level: str, reasons: list[str]) -> dict[str, Any]:
        return {
            "mode": mode,
            "level": level,
            "score": _explain_score(reasons),
            "reasons": reasons,
            "signals": signals,
        }

    # 1. 只读操作永不建 worktree
    if purpose_n == "readonly":
        return _ret("readonly", "low", ["readonly_purpose"])

    # 2. 调用方显式指定
    self_agent = str(task_obj.get("agent") or "").strip()
    overlap_reasons = (
        ["known_overlap"] if known_overlap is True else (
            [] if known_overlap is False else _find_scope_overlaps(
                tid, rel_norm, rel_parent, active_tasks,
                repo_root=root, self_scopes=scopes, self_agent=self_agent,
            )
        )
    )
    if overlap_reasons:
        signals["overlap"] = True

    threshold = int(policy.get("dirConcurrencyThreshold") or 3)
    dir_stats: list[dict[str, Any]] = []
    if purpose_n in ("claim", "write") and (scopes or rel_norm):
        from . import conflict_engine
        dir_stats = conflict_engine.directory_concurrency_stats(
            scopes or ([rel_norm] if rel_norm else []),
            active_tasks,
            exclude_task_id=tid,
            exclude_agent=self_agent,
            repo_root=root,
        )
        if dir_stats:
            signals["dirConcurrency"] = dir_stats[0]

    if req_n == "worktree":
        return _ret("worktree", "medium", ["explicit_request"])
    if req_n in ("shared", "direct"):
        if purpose_n == "fanout" and overlap_reasons:
            return _ret("serialize", "high", ["shared_blocked_by_overlap"])
        return _ret("direct", "low", ["explicit_shared"])

    # 3. 外部已处于非主 worktree 时不嵌套二次隔离
    self_iso = _detect_self_isolated_cwd(root, cwd)
    if self_iso:
        return _ret("direct", "low", [f"agent_self_isolated:{self_iso}"])

    # 4. 任务已绑定 worktree
    if str(task_obj.get("worktree") or task_obj.get("worktreePath") or "").strip():
        return _ret("worktree", "medium", ["task_worktree_bound"])

    # 5. 会话级（chat / harness）
    if purpose_n == "session":
        auto_env = env_compat.env_str("ALLHARNESS_AUTO_WORKTREE", "FLOWOPS_AUTO_WORKTREE", default="1").lower()
        if auto_env in ("0", "false", "off"):
            return _ret("direct", "low", ["env_auto_worktree_off"])
        return _ret("worktree", "medium", ["session_default"])

    # 6. 自治 DAG 扇出节点
    if purpose_n == "fanout":
        if overlap_reasons:
            return _ret("worktree", "high", overlap_reasons)
        hc = _find_hotspot_contention(tid, scopes, rel_norm, active_tasks, hotspots)
        if hc:
            signals["hotspotContention"] = True
            return _ret("serialize", "high", [hc])
        return _ret("direct", "low", ["fanout_isolated_scope"])

    # 6.5 任务板认领分级决策（4档：serialize / same_file_overlap / dir_concurrency>=threshold / direct）
    if purpose_n == "claim":
        hc = _find_hotspot_contention(tid, scopes, rel_norm, active_tasks, hotspots)
        if hc:
            signals["hotspotContention"] = True
            return _ret("serialize", "high", [hc])
        same_file = [r for r in overlap_reasons if r.startswith("same_file_overlap")]
        if same_file:
            return _ret("worktree", "high", same_file)
        if dir_stats:
            top_dir = dir_stats[0]
            if (top_dir["sharedPeers"] + 1 >= threshold) or (
                top_dir["sharedPeers"] >= 1 and top_dir["totalPeers"] + 1 >= threshold
            ):
                lvl = "high" if top_dir["sharedPeers"] + 1 >= threshold else "medium"
                return _ret(
                    "worktree",
                    lvl,
                    [f"dir_concurrency:{top_dir['dir']}:{top_dir['totalPeers'] + 1}/{threshold}"],
                )
        if state_dir and (scopes or rel_norm):
            mem = ConflictMemory(state_dir)
            max_mem = max((mem.score(p) for p in (scopes or [rel_norm])), default=0.0)
            signals["memoryScore"] = max_mem
            if mem.degraded:
                signals["degraded"] = True
            if max_mem >= 2.0 and dir_stats and dir_stats[0]["sharedPeers"] >= 1:
                return _ret("worktree", "medium", [f"hot_path_contended:{max_mem:.2f}"])
        return _ret("direct", "low", ["claim_low_contention"])

    # 7. MCP 远程文件写入（默认 smart）
    if gw_n == "always":
        return _ret("worktree", "medium", ["policy_always_worktree"])
    if gw_n == "direct":
        if overlap_reasons:
            return _ret("worktree", "high", overlap_reasons)
        return _ret("direct", "low", ["policy_direct"])

    reasons: list[str] = list(overlap_reasons)
    if dir_stats and dir_stats[0]["sharedPeers"] + 1 >= threshold:
        reasons.append(f"dir_concurrency:{dir_stats[0]['dir']}:{dir_stats[0]['totalPeers'] + 1}/{threshold}")
    if not rel_norm or not scopes or len(scopes) > 3:
        reasons.append("broad_or_missing_scope")
    else:
        for sc in scopes:
            sc_base = sc.rsplit("/", 1)[-1]
            if sc in (".", "*") or "." not in sc_base or (root / sc).is_dir():
                reasons.append(f"directory_scope:{sc}")
                break

    if rel_norm:
        base_low = rel_norm.rsplit("/", 1)[-1].lower()
        path_low = "/" + rel_norm.lower()
        if base_low in HIGH_IMPACT_BASENAMES or any(p in path_low for p in HIGH_IMPACT_PATH_PARTS):
            reasons.append("core_file")

    if tool in ("fs_delete", "fs_move"):
        reasons.append(f"structural_op:{tool}")
    if int(edit_bytes or 0) > 65536:
        reasons.append("large_payload")

    if rel_norm and state_dir:
        mem = ConflictMemory(state_dir)
        mem_score = mem.score(rel_norm)
        signals["memoryScore"] = mem_score
        if mem.degraded:
            signals["degraded"] = True
        if mem_score >= 2.0:
            reasons.append(f"hot_path:{mem_score:.2f}")

    hc = _find_hotspot_contention(tid, scopes, rel_norm, active_tasks, hotspots)
    if hc:
        signals["hotspotContention"] = True
        reasons.append(hc)

    if reasons:
        is_high = bool(overlap_reasons) or ("core_file" in reasons) or signals["hotspotContention"]
        return _ret("worktree", "high" if is_high else "medium", reasons)
    return _ret("direct", "low", ["isolated_single_file_low_impact"])
