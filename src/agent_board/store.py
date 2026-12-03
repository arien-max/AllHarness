"""任务板（Agent Board）：网关挂载的「谁在动哪块」共享看板。

为什么挂在网关而不是各客户端本地：与部署队列同一个理由——网关是 Spring 重启期间
唯一还活着的进程。agent 必须在**动手之前**就能看到别人正在改什么，而且要看得到
构建/维护窗口里的最新状态；本地文件、内存、会话都做不到跨客户端。

它解决的是部署队列管不到的那一段：

    部署队列管「打包/重启」的串行（写 jar 的冲突）
    任务板管「改文件」的可见性（写源码的冲突）

两者是同一条纪律的两端：**先声明，再动手；谁在动，板上写着。**

设计约束（改之前先读）：

1. **两档占用**：
   * `advisory`（建议，`boardq start`）——只登记「我在动这块」，冲突分级提示，不拦人；
   * `exclusive`（独占，`boardq lock`）——真锁：同一 scope 的其它 agent 只能**排队**，
     释放/掉线后自动把锁交给队首。高优先级任务（`--priority 8`）排到前面。
   两者不是两套系统：独占锁会压制重叠的建议任务（发消息 + 看板标 suppressed），
   建议任务也会被独占申请视为「需要先协商」的占用。
2. **一定不能死锁**。三层兜底，从快到慢：
   * **进程存活探测（秒级）**：任务记 `pid`+`host`，同一台机器上网关直接问系统
     「这个 pid 还活着吗」，进程没了立刻解锁、把锁交给下一位——这是 agent 崩了
     最常见的形态，不用等租约；
   * **租约（分钟级）**：`beat` 续租，到期自动释放；掉线/断电/跨机器都能兜住；
   * **等待环检测**：A 等 B 释放、B 又等 A 释放时，按「优先级低 → 更年轻」选victim
     撤销它的排队请求并通知双方，绝不留下两个都在等对方的僵尸。
3. **原子获取**：一次申请要么全拿到，要么一条都不占（排队而不是先拿一半）。
   半占是经典死锁的来源，这里从设计上不给它机会。
4. **身份只用于显示与归并**，不参与任何抢占判定（伪造环境变量只能骗到自己的名字）。
5. **冲突分级要保守但可解释**：同一文件=block，同目录/依赖模块=warn，同模块=info。
   宁可多提示一次，也不要让两个 agent 同时改同一个文件还不知道。
"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import threading
import time
from pathlib import Path

from .harness import HarnessRunner
from .chat_runtime import AcpChatManager, DEFAULT_CONTEXT_BUDGET
from .client_family import client_family
from . import git_evidence
from .hub import GatewayHub
from .storage import SQLiteStore
from .store_chat import BoardChatMixin
from . import auto_heal

ROOT = Path(__file__).resolve().parents[2]
STATE_DIR = ROOT / "var" / "board"
STATE_FILE = STATE_DIR / "board.json"
BOARD_LOG = STATE_DIR / "board.log"

# 不同工种的心智时长不同：评审 25 分钟、研究 2 小时、改代码 1 小时。
DEFAULT_TTL = {"dev": 60, "review": 25, "data": 90, "research": 120, "ops": 45}
MIN_TTL, MAX_TTL = 5, 480
STALE_AFTER = 600          # 10 分钟没心跳：还有租约，但先标「可能掉线」并检查是否已干净可自动收敛
KEEP_TASKS = 400
KEEP_MSG = 40
MAX_SCOPE = 400

INTENTS = ("edit", "read")
KINDS = tuple(DEFAULT_TTL)
MODES = ("advisory", "exclusive")
MIN_PRIORITY, MAX_PRIORITY, DEFAULT_PRIORITY = 1, 9, 5
# 独占锁默认 15 分钟：锁应该是一个「专注改完」的窗口，不是包天占着。
# 显式给了 --pid（长驻进程）才能秒级判死，否则靠这个租约兜底。
LOCK_TTL = 15
QUEUE_TTL = 3600
LONG_POLL_CAP = 120

LEVEL_ORDER = {"none": 0, "info": 1, "warn": 2, "block": 3}

# 审计事件必须能回答「哪个客户端动的手」：agent 名常常会话化
# （devin-main / antigravity-session-x），这里只用于显示归并，不参与权限判定。
_ACTOR_HARNESS_HINTS = (
    "claude-code", "deepseek-harness", "mimo-harness", "gemini-cli",
    "antigravity", "agy", "workbuddy", "codebuddy", "windsurf", "opencode",
    "copilot", "cursor", "devin", "codex", "aider", "trae", "idea",
)

# 多项目协作：默认项目仍是本仓；显式 --project 的外部项目用
# `@project::relative/path` 做命名空间。这样同一套锁/排队/冲突算法不用分叉，
# 跨项目同路径天然不冲突，同项目同路径仍然精确命中。
DEFAULT_PROJECT = "default"
_PROJECT_SAFE = re.compile(r"[^a-zA-Z0-9_.-]+")
_EXT_SEP = "::"

# 自动命名用词表：客户端名 + 形容词 + 动物 = `workbuddy-amber-otter`。
# 目的不是好听，是「三个匿名 agent 里能一眼分清哪个是我」，且同一会话稳定不变。
ADJ = ("amber", "brave", "bright", "calm", "cedar", "clever", "cobalt", "cosmic",
       "eager", "gentle", "indigo", "lucky", "maple", "merry", "nimble", "olive",
       "quiet", "silent", "solid", "sunny", "swift", "tidy", "witty", "bold")
ANI = ("auk", "badger", "bison", "crane", "fox", "gecko", "heron", "ibex", "koi",
       "lemur", "lynx", "magpie", "marmot", "moth", "otter", "panda", "puffin",
       "quokka", "tapir", "walrus", "yak", "finch", "mole", "newt")

try:  # 身份识别、部署分级、脏文件集合都与部署队列共用一份实现
    from deploy_queue import identity as _identity
except Exception:  # pragma: no cover - 网关少装模块时退化为朴素识别
    _identity = None
try:
    from deploy_queue import impact as _impact
except Exception:  # pragma: no cover
    _impact = None
try:
    from deploy_queue import fingerprint as _fingerprint
except Exception:  # pragma: no cover
    _fingerprint = None
try:
    from deploy_queue import telemetry as _telemetry
except Exception:  # pragma: no cover
    _telemetry = None

# 可选宿主模块依赖图（由 deploy_queue.impact 提供；独立开源运行为空）
_DEPS: dict[str, list[str]] = dict(getattr(_impact, "DEPS", {}) or {}) if _impact is not None else {}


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


HOST = ""
try:  # 网关只能探测「本机」的 pid；跨机器（另一台客户端）靠租约兜底
    import socket as _socket
    HOST = _socket.gethostname().lower()
except Exception:  # pragma: no cover
    HOST = ""


def pid_alive(pid) -> bool:
    """pid 还活着吗。Windows 用 OpenProcess+GetExitCodeProcess，POSIX 用信号 0。

    只用于「同机、同用户」的 agent：查不到句柄就当死了（进程已退出）。
    局限：pid 会被系统复用，极端情况下可能误判为存活——所以它只是**最快那一层**，
    后面还有租约兜底，不会因为一次误判永久占着文件。
    """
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
    """把 agent 给的文件/目录摊平成仓库相对路径。

    与 `deploy_queue.fingerprint.normalize_scope` 的区别：这里**保留目录**。
    声明「我要改 ops-stock/src/main/java/.../service/」比逐个列 20 个文件更现实，
    而冲突判定本来就要按前缀匹配。
    """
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
        rel = posixpath.normpath(rel)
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
    """按项目给 scope 命名空间化；默认项目保持历史格式不变。

    历史任务与默认工作区不带前缀，避免影响 dirty-scope、模块依赖分析与已有 CLI 输出；
    只有外部项目才加 `@project::` 前缀。网关不校验外部路径是否存在——任务板是
    协作协议，不是文件系统锁。
    """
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


def _overlap(a, b) -> list[tuple[str, str]]:
    """两份 scope 的交叉点：[(路径, 'file'|'dir')]，file 优先。

    三种命中都算交叉：
      1. 同一个文件；
      2. 一方是另一方的父目录（声明目录 vs 声明具体文件）；
      3. 两个文件同目录 / 目录互为嵌套 —— 「同一目录下同时改」迟早会改到同一个文件。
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
            dp, dq = _dir_of(p), _dir_of(q)
            if dp and dq and (dp == dq or dp.startswith(dq + "/") or dq.startswith(dp + "/")):
                hits.setdefault(dp if len(dp) <= len(dq) else dq, "dir")
    files = [k for k, v in hits.items() if v == "file"]
    return [(k, "file") for k in files] + [(k, "dir") for k, v in hits.items() if v == "dir"]


def _cmp_key(path: str) -> str:
    """Normalize comparison key for case-insensitive filesystems (Windows)."""
    return path.lower() if os.name == "nt" else path


def _lock_overlap(a, b) -> list[tuple[str, str]]:
    """硬锁只认「同一个文件 / 一方是另一方的父目录」。

    不像 `_overlap` 那样把「同目录的另一个文件」也算交叉——那是建议性提示的口径。
    锁要是按目录连带，`service/` 下 183 个类就全被一把锁封死了，排队会变得毫无意义。
    """
    hits: dict[str, str] = {}
    for p in a:
        pk = _cmp_key(p)
        for q in b:
            qk = _cmp_key(q)
            if pk == qk:
                hits[p] = "file"
            elif pk.startswith(qk + "/") or qk.startswith(pk + "/"):
                hits.setdefault(p if len(p) <= len(q) else q, "dir")
    files = [k for k, v in hits.items() if v == "file"]
    return [(k, "file") for k in files] + [(k, "dir") for k, v in hits.items() if v == "dir"]


class Board(BoardChatMixin):
    """任务板本体。一个进程一个实例（网关里就是那个常驻进程）。"""

    def __init__(self, state_dir=None, *, repo_root=None, default_project=None, gateway_url=None):
        self.dir = Path(state_dir) if state_dir else STATE_DIR
        self.repo_root = Path(repo_root or ROOT).expanduser().resolve()
        candidate = default_project or os.environ.get("FLOWOPS_DEFAULT_PROJECT") or self.repo_root.name
        self.default_project = norm_project(candidate) or "default"
        self.gateway_url = str(gateway_url or "").rstrip("/")
        self.state_file = self.dir / "board.json"
        self.log_path = self.dir / "board.log"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._rev_cond = threading.Condition()
        self.storage = SQLiteStore(self.dir, default_project=self.default_project)
        self.storage.migrate_from_json_if_needed(self.state_file)
        self.state = self._load()
        self.revision = int(self.state.pop("_revision", 1) or 1)
        self.runner = HarnessRunner(self, self.dir, self.repo_root)
        self.hub = GatewayHub(
            self.storage,
            self.repo_root,
            default_project=self.default_project,
            default_label=self.default_project,
            gateway_url=self.gateway_url,
        )
        self.hub.ensure_default_project()
        self.chat = AcpChatManager(self, self.repo_root)
        self.storage.mark_orphaned_runs_interrupted(pid_alive)
        self.storage.mark_orphaned_chats_interrupted()

    def project_label(self, key: str) -> str:
        row = None
        try:
            row = self.storage.get_project(self.default_project)
        except Exception:
            row = None
        return project_label(key, self.default_project, (row or {}).get("label") or self.default_project)

    # ---------------------------------------------------------- 持久化 ----
    def _load(self) -> dict:
        return self.storage.load_working_state(KEEP_TASKS)

    def _notify_revision(self) -> None:
        with self._rev_cond:
            self._rev_cond.notify_all()

    def notify_change(
        self,
        event_type: str = "state_change",
        task_id=None,
        run_id=None,
        actor: str = "",
        payload=None,
    ) -> int:
        with self.lock:
            self.revision += 1
            rev = self.revision
            payload = self._event_payload(actor=actor, task_id=task_id, payload=payload)
        self.storage.append_event(
            rev, event_type, task_id=task_id, run_id=run_id, actor=actor, payload=payload
        )
        self._notify_revision()
        return rev

    def wait_revision(self, since_rev: int, timeout: float = 15.0) -> int:
        with self._rev_cond:
            if self.revision > since_rev:
                return self.revision
            self._rev_cond.wait_for(lambda: self.revision > since_rev, timeout=timeout)
            return self.revision

    def close_db(self) -> None:
        self.storage.close()

    def _save(
        self,
        event_type: str = "state_change",
        task_id=None,
        actor: str = "",
        payload=None,
    ) -> None:
        tasks = self.state["tasks"]
        active = [t for t in tasks if t.get("status") in ("active", "waiting")]
        closed = [t for t in tasks if t.get("status") not in ("active", "waiting")][-KEEP_TASKS:]
        self.state["tasks"] = sorted(active + closed, key=lambda t: t["id"])
        self.revision += 1
        rev = self.revision
        payload = self._event_payload(actor=actor, task_id=task_id, payload=payload)
        self.storage.sync_state(self.state, rev)
        self.storage.append_event(
            rev, event_type, task_id=task_id, actor=actor, payload=payload
        )
        self._notify_revision()

    def log(self, msg: str) -> None:
        try:
            with open(self.log_path, "a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
        except OSError:
            pass

    def _emit(self, event: str, **fields) -> None:
        """只在正式任务板目录写入全局遥测，避免自测污染生产 events.jsonl。"""
        if _telemetry is not None and self.dir == STATE_DIR:
            _telemetry.record_event("board", event, **fields)

    def _actor_identity_meta(self, actor: str) -> dict:
        """把会话化 agent 名归并成可展示的客户端身份（只用于审计展示）。"""
        text = str(actor or "").strip()
        if not text:
            return {}
        low = text.lower()
        rec = (self.state.get("agents") or {}).get(text) or {}
        harness = str(rec.get("harness") or "").strip().lower()
        label = str(rec.get("label") or "").strip()
        model = str(rec.get("model") or "").strip()
        if not harness:
            if low in ("operator", "gateway-operator", "console", "cockpit", "board-console"):
                harness, label = "console", label or "Board Console"
            elif low in ("board", "system", "agent-board"):
                harness, label = "board", label or "Agent Board"
            else:
                for hint in _ACTOR_HARNESS_HINTS:
                    if low == hint or low.startswith(hint + "-") or low.startswith(hint + "_"):
                        harness = hint
                        break
        out = {}
        if harness:
            out["actorHarness"] = harness[:60]
        if label:
            out["actorLabel"] = label[:80]
        if model:
            out["actorModel"] = model[:120]
        return out

    def _event_payload(self, actor: str = "", task_id=None, payload=None) -> dict:
        """统一给审计事件补充 actorHarness / taskHarness，前端不用再猜来源。"""
        out = dict(payload or {})
        task = self._find(task_id) if task_id not in (None, "") else None
        task_client = (task or {}).get("client") or {}
        task_harness = str((task or {}).get("active_harness") or task_client.get("harness") or "").strip().lower()
        if task_harness:
            out.setdefault("taskHarness", task_harness[:60])
        if task_client.get("label"):
            out.setdefault("taskClientLabel", str(task_client.get("label"))[:80])

        meta = self._actor_identity_meta(actor)
        if not meta.get("actorHarness") and task and str(actor or "") == str(task.get("agent") or "") and task_harness:
            meta["actorHarness"] = task_harness[:60]
            if task_client.get("label"):
                meta.setdefault("actorLabel", str(task_client.get("label"))[:80])
            if task_client.get("model"):
                meta.setdefault("actorModel", str(task_client.get("model"))[:120])
        for key, value in meta.items():
            out.setdefault(key, value)
        return out

    # ---------------------------------------------------------- 身份 ----
    def _detect(self, harness: str = "") -> dict:
        if _identity is not None:
            return _identity.detect(harness)
        return {"harness": harness or "unknown", "label": harness or "未知客户端",
                "model": "", "confidence": "low", "evidence": "", "instance": ""}

    def _agent_by_key(self, key: str) -> str:
        for name, rec in (self.state.get("agents") or {}).items():
            if key in (rec.get("keys") or []):
                return name
        return ""

    def hello(self, agent: str = "", harness: str = "", client=None) -> dict:
        """报到：确定「我是谁」，返回同板上的其它 agent。

        名字优先级：显式 --name / FLOWOPS_AGENT_NAME > 本会话上次用的名字 >
        按客户端自动生成（客户端名+形容词+动物）。
        """
        ident = self._detect(harness)
        client = dict(client or {})
        for key in ("harness", "label", "model", "confidence", "instance", "evidence",
                    "modelSource", "modelEvidence", "modelConfidence", "modelUpdatedAt"):
            if client.get(key):
                ident[key] = client[key]
        harness_name = (ident.get("harness") or "unknown").strip().lower()
        # 未知客户端也能「自己注册」：用自报 label（--label / FLOWOPS_AGENT_LABEL）当身份。
        # 否则所有认不出的客户端都落在同一个 key（unknown:nosession），
        # 两个不同 agent 会被归并成同一个人——名字互相覆盖，看板也分不清谁是谁。
        label_hint = str(client.get("label") or "").strip()
        if harness_name in ("", "unknown") and label_hint and label_hint.lower() not in (
                "未知客户端", "unknown"):
            slug = re.sub(r"[^a-z0-9_-]+", "-", label_hint.lower()).strip("-")[:24]
            if slug:
                harness_name = slug
                ident["label"] = label_hint[:40]
        key = f"{harness_name}:{ident.get('instance') or 'nosession'}"
        explicit = (agent or os.environ.get("FLOWOPS_AGENT_NAME") or "").strip()[:40]

        with self.lock:
            if self._reap_locked():
                self._save(event_type="reap", actor="board", payload={"autoHealed": True})
            name = explicit
            source = "explicit"
            created = False
            if not name:
                name = self._agent_by_key(key)
                source = "registry"
            if not name:
                name = auto_name(harness_name, key)
                source = "auto"
                created = True
            name = name[:40]
            rec = self.state["agents"].setdefault(name, {
                "name": name, "keys": [], "harness": harness_name,
                "label": ident.get("label") or harness_name,
                "model": ident.get("model") or "",
                "confidence": ident.get("confidence") or "",
                "first_seen": _now(), "last_seen": _now(),
                "tasks": 0, "done": 0,
            })
            if key not in rec["keys"]:
                rec["keys"] = (rec["keys"] + [key])[-3:]
            rec["last_seen"] = _now()
            rec["label"] = ident.get("label") or rec.get("label") or harness_name
            rec["model"] = ident.get("model") or rec.get("model") or ""
            rec["harness"] = harness_name or rec.get("harness") or ""
            for key in ("modelSource", "modelEvidence", "modelConfidence", "modelUpdatedAt"):
                if ident.get(key):
                    rec[key] = ident[key]
            self._save(event_type="hello", actor=name)
            peers = [{"agent": n, "label": r.get("label", ""), "model": r.get("model", ""),
                      "modelSource": r.get("modelSource", ""),
                      "tasks": sum(1 for t in self.state["tasks"]
                                   if t.get("status") == "active" and t.get("agent") == n)}
                     for n, r in self.state["agents"].items() if n != name]
            return {"agent": name, "key": key, "nameSource": source, "created": created,
                    "identity": ident, "board": self.summary_locked(), "peers": peers}

    def rename(self, old: str, new: str) -> dict:
        new = (new or "").strip()[:40]
        if not new:
            return {"ok": False, "error": "新名字不能为空"}
        with self.lock:
            rec = self.state["agents"].pop(old, None)
            if rec is None:
                return {"ok": False, "error": f"没有登记过 {old}"}
            rec["name"] = new
            self.state["agents"][new] = rec
            mine = 0
            for t in self.state["tasks"]:
                if t.get("agent") == old:
                    t["agent"] = new
                    mine += 1
                for m in t.get("messages") or []:
                    if m.get("from") == old:
                        m["from"] = new
            self._save(event_type="rename", actor=new, payload={"from": old, "movedTasks": mine})
            self.log(f"rename {old} -> {new} (tasks={mine})")
            return {"ok": True, "agent": new, "movedTasks": mine}

    # ---------------------------------------------------------- 租约 ----
    def _reap_locked(self) -> int:
        return auto_heal.reap_tasks(self, STALE_AFTER, HOST, pid_alive)

    def reap(self) -> dict:
        with self.lock:
            n = self._reap_locked()
            if n:
                self._save(event_type="reap", actor="board", payload={"expired": n})
            return {"expired": n}

    # ------------------------------------------------------- 独占锁 ----
    def _say_locked(self, task: dict, frm: str, text: str, to: str = "") -> dict:
        mid = self.state["next_msg"]
        self.state["next_msg"] = mid + 1
        msg = {"id": mid, "from": frm, "text": text[:500], "at": _now()}
        if to:
            msg["to"] = to
        task["messages"] = (task.get("messages") or [])[-KEEP_MSG:] + [msg]
        return msg

    def _exclusive_holders_locked(self, scope, exclude=None) -> list[dict]:
        out = []
        for t in self.state["tasks"]:
            if t.get("status") != "active" or t.get("mode") != "exclusive":
                continue
            if exclude is not None and t.get("id") == exclude:
                continue
            if _lock_overlap(scope, t.get("scope") or []):
                out.append(t)
        return out

    def _file_blockers_locked(self, scope, exclude=None, exclude_agent: str = "") -> list[dict]:
        """同文件/父目录级阻塞者：包括独占锁，以及其它 agent 正在写同一文件的建议性任务。"""
        out = []
        for t in self.state["tasks"]:
            if t.get("status") != "active":
                continue
            if exclude is not None and t.get("id") == exclude:
                continue
            is_excl = t.get("mode") == "exclusive"
            if not is_excl and (t.get("intent") == "read"
                                or (exclude_agent and t.get("agent") == exclude_agent)):
                continue
            if _lock_overlap(scope, t.get("scope") or []):
                out.append(t)
        return out

    def _reap_stale_clean_locked(self, blockers: list[dict]) -> int:
        now = _now()
        cands = [b for b in blockers if b.get("mode") != "exclusive"
                 and (now - float(b.get("beat_at") or b.get("updated_at") or now)) > STALE_AFTER]
        if not cands:
            return 0
        dirty_set = auto_heal.cached_dirty_scope(self)
        if dirty_set is None:
            return 0
        reaped = 0
        for b in cands:
            if auto_heal.scope_is_clean(b.get("scope") or [], dirty_set):
                auto_heal.mark_auto_done(self, b, "已提交干净且超时无心跳", now)
                reaped += 1
        return reaped

    def _advisory_overlaps_locked(self, scope, exclude=None) -> list[dict]:
        out = []
        for t in self.state["tasks"]:
            if (t.get("status") != "active" or t.get("mode") == "exclusive"
                    or t.get("intent") == "read"):
                continue
            if exclude is not None and t.get("id") == exclude:
                continue
            if _lock_overlap(scope, t.get("scope") or []):
                out.append(t)
        return out

    @staticmethod
    def _queue_sort(tasks) -> list[dict]:
        """排队顺序：优先级高的先来（数字大），同级按申请时间，最后按 id。"""
        return sorted(tasks, key=lambda t: (-int(t.get("priority") or DEFAULT_PRIORITY),
                                            float(t.get("created_at") or 0), t["id"]))

    def _queue_pos_locked(self, task) -> int:
        """我的排队位置：只算「和我 scope 有重叠、排在我前面」的等待者。"""
        scope = task.get("scope") or []
        ahead = [t for t in self.state["tasks"]
                 if t.get("status") == "waiting" and t.get("id") != task.get("id")
                 and _lock_overlap(scope, t.get("scope") or [])]
        order = [t["id"] for t in self._queue_sort(ahead + [task])]
        return order.index(task["id"]) + 1

    def _grant_next_locked(self) -> list[int]:
        """把空出来的 scope 依次交给队首。按优先级 + 先来先到，逐个判定是否已无同文件写阻塞。"""
        now = _now()
        granted: list[int] = []
        for t in self._queue_sort([x for x in self.state["tasks"]
                                   if x.get("status") == "waiting"]):
            if float(t.get("expires_at") or 0) <= now:
                continue
            blockers = self._file_blockers_locked(
                t.get("scope") or [], exclude=t.get("id"),
                exclude_agent=t.get("agent") or "",
            )
            if blockers:
                continue
            t["status"] = "active"
            t["granted_at"] = now
            t["beat_at"] = now
            t["updated_at"] = now
            t["expires_at"] = now + float(t.get("ttl") or DEFAULT_TTL.get("dev")) * 60
            label = "锁" if t.get("mode") == "exclusive" else "任务"
            done_cmd = "unlock" if t.get("mode") == "exclusive" else "done"
            self._say_locked(t, "board",
                             f"{label}已交给任务 #{t['id']}，现在归你（租约 "
                             f"{int(float(t.get('ttl') or 60))} 分钟，忙不完就 boardq beat {t['id']}，"
                             f"收工 boardq {done_cmd} {t['id']}）")
            granted.append(t["id"])
            self.log(f"grant#{t['id']} agent={t.get('agent')} mode={t.get('mode')} prio={t.get('priority')}")
            self._emit("grant", agent=t.get("agent"), task_id=t["id"], outcome="ok")
        return granted

    def _break_cycles_locked(self) -> list[dict]:
        """等待环检测：A 等 B 手里的锁、B 又等 A 手里的锁 → 必然死锁。

        选 victim：优先级低的先撤（同级撤更年轻的）；只撤销它的**排队请求**，
        不动它已经持有的锁（那会让正在写文件的人莫名失去保护）。
        """
        waiters = [t for t in self.state["tasks"] if t.get("status") == "waiting"]
        if len(waiters) < 2:
            return []
        by_id = {t["id"]: t for t in self.state["tasks"]}
        # 边：waiter -> 「持有它要的锁的那个 agent」名下的其它 waiter。
        # 死锁是 agent 之间的互相等待，所以要把 holder 归一到它的 agent，
        # 再连到同一 agent 正在排队的请求上（只看 holder 本身永远看不到环）。
        agent_waiters: dict[str, list[int]] = {}
        for w in waiters:
            agent_waiters.setdefault(w.get("agent") or "", []).append(w["id"])
        edges: dict[int, set[int]] = {}
        for w in waiters:
            edges[w["id"]] = set()
            for h in self._file_blockers_locked(w.get("scope") or [], exclude=w["id"],
                                                 exclude_agent=w.get("agent") or ""):
                if h.get("agent") == w.get("agent"):
                    continue          # 等自己名下另一个任务：不是死锁，做完即可
                for other in agent_waiters.get(h.get("agent") or "", []):
                    if other != w["id"]:
                        edges[w["id"]].add(other)
        broken: list[dict] = []
        color: dict[int, int] = {}

        def dfs(node, path):
            color[node] = 1
            path.append(node)
            for nxt in edges.get(node, ()):  # 只沿 waiter 之间的等待关系找环
                if by_id.get(nxt, {}).get("status") != "waiting":
                    continue
                if color.get(nxt, 0) == 1:
                    cycle = path[path.index(nxt):]
                    victim = min((by_id[i] for i in cycle),
                                 key=lambda t: (int(t.get("priority") or DEFAULT_PRIORITY),
                                                -float(t.get("created_at") or 0)))
                    victim["status"] = "revoked"
                    victim["result"] = "deadlock-broken"
                    victim["closed_at"] = _now()
                    victim["updated_at"] = _now()
                    victim["note"] = ((victim.get("note") or "")
                                      + " [等待环已解除：先做完手里的任务再重新申请]")[:400]
                    others = "、".join(f"#{i}" for i in cycle if i != victim["id"])
                    self._say_locked(victim, "board",
                                     f"检测到你与 {others} 互相等待（死锁），排队请求已撤销；"
                                     f"手上的任务不受影响，完成后重新 boardq lock 即可")
                    for i in cycle:
                        if i != victim["id"]:
                            self._say_locked(by_id[i], "board",
                                             f"#{victim['id']} 的排队请求因等待环被撤销，你继续等前面的锁释放")
                    broken.append({"cycle": cycle, "victim": victim["id"]})
                    self.log(f"deadlock cycle={cycle} victim=#{victim['id']}")
                    self._emit("deadlock", agent=victim.get("agent"), task_id=victim["id"],
                               outcome="auto_fixed", reason="等待环破环")
                elif color.get(nxt, 0) == 0:
                    dfs(nxt, path)
            path.pop()
            color[node] = 2

        for w in waiters:
            if color.get(w["id"], 0) == 0:
                dfs(w["id"], [])
        return broken

    def acquire(self, agent: str, title: str, scope=None, priority=None, ttl_min=None,
                kind: str = "dev", note: str = "", lane: str = "", worktree: str = "",
                pid=None, host: str = "", client=None, preempt: bool = False,
                project: str = "") -> dict:
        """申请**独占锁**（高优先任务/逐文件改造用）。拿不到就排队，不半占。

        返回 decision：
          granted  —— 已拿到，可以开工
          queued   —— 被占，已排队（position 是前面还有几个）
          existing —— 同一 agent 同 title 同 scope 已在板上
          preempted——优先级更高，已抢占低优先级的持有者
          denied   —— 参数问题 / 优先级不够抢占
        """
        title = (title or "").strip()[:160]
        if not title:
            return {"ok": False, "error": "title 必填：一句话说明你要锁这些文件做什么"}
        agent = (agent or "agent").strip()[:40] or "agent"
        project = norm_project(project) or self.default_project
        scope = scoped_paths(scope, project, repo_root=self.repo_root, default_project=self.default_project)
        if not scope:
            return {"ok": False, "error": "独占锁必须给 scope：锁哪个文件/目录",
                    "hint": "boardq lock --title \"...\" --scope <文件或目录>"}
        kind = kind if kind in KINDS else "dev"
        try:
            prio = int(priority if priority is not None else DEFAULT_PRIORITY)
        except (TypeError, ValueError):
            prio = DEFAULT_PRIORITY
        prio = max(MIN_PRIORITY, min(MAX_PRIORITY, prio))
        try:
            ttl = int(ttl_min or LOCK_TTL)
        except (TypeError, ValueError):
            ttl = LOCK_TTL
        ttl = max(MIN_TTL, min(MAX_TTL, ttl))
        now = _now()

        with self.lock:
            if self._reap_locked():
                self._save(event_type="reap", actor="board", payload={"autoHealed": True})
            for t in self.state["tasks"]:
                if (t.get("status") in ("active", "waiting") and t.get("agent") == agent
                        and t.get("title") == title
                        and set(t.get("scope") or []) == set(scope)):
                    return {"ok": True, "decision": "existing", "agent": agent,
                            "task": self._view(t), "conflicts": [], "blast": {},
                            "message": f"你已经有 #{t['id']} 在板上（{t['status']}），"
                                       f"用 boardq beat {t['id']} 续租"}
            holders = self._file_blockers_locked(scope, exclude_agent=agent)
            if holders and self._reap_stale_clean_locked(holders):
                holders = self._file_blockers_locked(scope, exclude_agent=agent)
            if holders and preempt:
                if all(prio > int(h.get("priority") or DEFAULT_PRIORITY) for h in holders):
                    for h in holders:
                        h["status"] = "revoked"
                        h["result"] = "preempted"
                        h["closed_at"] = now
                        h["updated_at"] = now
                        h["note"] = ((h.get("note") or "")
                                     + f" [被更高优先级 #{prio} 抢占]")[:400]
                        self._say_locked(h, "board",
                                         f"你的占用已被更高优先级的 {agent}（P{prio}）抢占，"
                                         f"请先停手；需要继续就重新 boardq lock")
                    self.log(f"preempt by agent={agent} prio={prio} holders="
                             f"{[h['id'] for h in holders]}")
                    self._emit("acquire", agent=agent, outcome="ok", reason="抢占成功")
                    holders = []
                else:
                    self._emit("acquire", agent=agent, outcome="blocked", reason="优先级不足抢占")
                    return {"ok": False, "decision": "denied", "agent": agent,
                            "error": f"优先级 {prio} 不足以抢占 "
                                     f"{[(h['id'], h.get('priority')) for h in holders]}",
                            "hint": "提高 --priority，或排队等它释放"}
            if holders:
                tid = self.state["next_task"]
                self.state["next_task"] = tid + 1
                task = {
                    "id": tid, "agent": agent, "title": title, "scope": scope,
                    "intent": "edit", "kind": kind, "status": "waiting",
                    "mode": "exclusive", "priority": prio, "project": project, "modules": sorted(
                        {_module_of(p) for p in scope} - {""}),
                    "lane": (lane or "")[:60], "worktree": (worktree or "")[:120],
                    "note": (note or "")[:400],
                    "acceptance": [], "parent": None, "client": dict(client or {}),
                    "pid": pid, "host": host or HOST,
                    "created_at": now, "updated_at": now, "beat_at": now, "ttl": ttl,
                    "expires_at": now + QUEUE_TTL, "granted_at": None,
                    "closed_at": None, "result": "", "messages": [],
                }
                self.state["tasks"].append(task)
                blockers = [{"id": h["id"], "agent": h.get("agent"),
                             "title": h.get("title"), "priority": h.get("priority"),
                             "mode": h.get("mode") or "advisory",
                             "remainingMin": _mins(float(h.get("expires_at") or 0) - now)}
                            for h in holders]
                pos = self._queue_pos_locked(task)
                self._say_locked(task, "board",
                                 f"已排队（第 {pos} 位），等 "
                                 + "、".join(f"#{b['id']} {b['agent']}" for b in blockers)
                                 + " 释放后自动交给你")
                broken = self._break_cycles_locked()
                self._save(event_type="lock_queued", task_id=tid, actor=agent, payload={"priority": prio, "position": pos, "scopeCount": len(scope)})
                self.log(f"queue#{tid} agent={agent} prio={prio} pos={pos} "
                         f"blockers={[b['id'] for b in blockers]}")
                self._emit("acquire", agent=agent, task_id=tid, outcome="queued",
                           reason="同文件已被占用，有序排队", scope_count=len(scope))
                return {"ok": True, "decision": "queued", "agent": agent,
                        "task": self._view(task), "position": pos,
                        "blockers": blockers, "conflicts": [],
                        "deadlockBroken": broken,
                        **({"notices": notices} if (notices := self.active_notices(project=project)) else {}),
                        "message": f"已被占用，排在第 {pos} 位；对方释放/掉线后自动把锁交给你"}
            tid = self.state["next_task"]
            self.state["next_task"] = tid + 1
            task = {
                "id": tid, "agent": agent, "title": title, "scope": scope,
                "intent": "edit", "kind": kind, "status": "active",
                "mode": "exclusive", "priority": prio, "project": project, "modules": sorted(
                    {_module_of(p) for p in scope} - {""}),
                "lane": (lane or "")[:60], "worktree": (worktree or "")[:120],
                "note": (note or "")[:400],
                "acceptance": [], "parent": None, "client": dict(client or {}),
                "pid": pid, "host": host or HOST,
                "created_at": now, "updated_at": now, "beat_at": now, "ttl": ttl,
                "expires_at": now + ttl * 60, "granted_at": now,
                "closed_at": None, "result": "", "messages": [],
            }
            self.state["tasks"].append(task)
            # 提醒正在「建议性」动这块的人：独占锁生效了，先停手
            for other in self._advisory_overlaps_locked(scope, exclude=tid):
                self._say_locked(other, "board",
                                 f"#{tid} {agent} 已对这块文件上独占锁（P{prio}），"
                                 f"请先停手；要动就 boardq lock 排队")
            self._save(event_type="lock_acquired", task_id=tid, actor=agent, payload={"priority": prio, "scopeCount": len(scope)})
            self.log(f"lock#{tid} agent={agent} prio={prio} scope={len(scope)} pid={pid}")
            return {"ok": True, "decision": "granted", "agent": agent,
                    "task": self._view(task), "blockers": [], "conflicts": [],
                    "blast": self._blast_locked(scope),
                    **({"notices": notices} if (notices := self.active_notices(project=project)) else {}),
                    "message": "已上独占锁：同 scope 的其它 agent 会排队等它释放"}

    def wait(self, task_id, timeout: float = 30.0) -> dict:
        """阻塞等到锁到手 / 被撤销 / 超时。给 `boardq lock --wait` 用。"""
        deadline = time.time() + max(0.0, min(float(timeout or 0), LONG_POLL_CAP))
        last = None
        while True:
            with self.lock:
                self._reap_locked()
                t = self._find(task_id)
                if not t:
                    return {"ok": False, "error": f"任务 {task_id} 不存在"}
                status = t.get("status")
                pos = self._queue_pos_locked(t) if status == "waiting" else 0
                payload = {"ok": True, "status": status, "task": self._view(t), "position": pos}
                if status == "waiting":
                    holders = self._file_blockers_locked(t.get("scope") or [],
                                                          exclude=t["id"],
                                                          exclude_agent=t.get("agent") or "")
                    payload["blockers"] = [{"id": h["id"], "agent": h.get("agent"),
                                            "remainingMin": _mins(
                                                float(h.get("expires_at") or 0) - _now())}
                                           for h in holders]
            if status != "waiting" or last != pos:
                last = pos
                if status == "waiting":
                    payload["message"] = f"排队第 {pos} 位"
            if status != "waiting":
                return payload
            if time.time() >= deadline:
                payload["message"] = (f"等待超时（{int(timeout)}s），仍在第 {pos} 位；"
                                      f"用 boardq wait {task_id} 继续等")
                payload["timeout"] = True
                return payload
            time.sleep(0.6)

    # ---------------------------------------------------------- 冲突 ----
    @staticmethod
    def _severity(kind: str, mine: str, theirs: str) -> str:
        """kind: file|dir|module|dep；mine/theirs: edit|read。"""
        if mine == "read" or theirs == "read":
            return "info"           # 读写不互斥：只提示「同一块有人在看」
        return {"file": "block", "dir": "warn", "dep": "warn", "module": "info"}.get(kind, "info")

    def _conflicts_locked(self, scope, agent: str, intent: str = "edit",
                          exclude: int | None = None) -> tuple[str, list[dict]]:
        mine_mods = {_module_of(p) for p in scope}
        mine_mods.discard("")
        items: list[dict] = []
        worst = "none"
        for t in self.state["tasks"]:
            if t.get("status") != "active" or t.get("agent") == agent or t.get("id") == exclude:
                continue
            theirs = t.get("scope") or []
            hits = _overlap(scope, theirs)
            lock_hits = _lock_overlap(scope, theirs)
            if lock_hits and t.get("mode") == "exclusive":
                # 独占锁优先：不管我是读还是写、对方是写还是读，都得排队/协商
                paths = [p for p, _k in lock_hits][:6]
                worst = "block"
                items.append({
                    "task": t["id"], "agent": t.get("agent", ""),
                    "title": t.get("title", ""), "level": "block", "kind": "lock",
                    "paths": paths, "modules": sorted(
                        {_module_of(p) for p in paths} - {""}),
                    "remainingMin": _mins(float(t.get("expires_at") or 0) - _now()),
                    "intent": t.get("intent") or "edit",
                    "reason": f"#{t['id']} 持有独占锁（P{t.get('priority')}），同 scope 需排队",
                    "suggestion": (f"boardq lock --title \"...\" --scope ... 排队；"
                                   f"对方释放或掉线后自动把锁交给你"),
                })
                continue
            their_mods = {_module_of(p) for p in theirs}
            their_mods.discard("")
            common = mine_mods & their_mods
            kind = ""
            paths: list[str] = []
            if hits:
                files = [p for p, k in hits if k == "file"]
                dirs = [p for p, k in hits if k == "dir"]
                if files:
                    kind, paths = "file", files[:6]
                else:
                    kind, paths = "dir", dirs[:6]
            elif common:
                kind, paths = "module", sorted(common)
            else:
                # 文件不相交、模块也不相交，但两边模块有依赖：谁的构建会吃到谁。
                i_up = sorted(m for m in mine_mods
                              if any(m in _DEPS.get(tm, []) for tm in their_mods))
                their_up = sorted(m for m in their_mods
                                  if any(m in _DEPS.get(tm, []) for tm in mine_mods))
                if i_up or their_up:
                    kind, paths = "dep", (i_up or their_up)
            if not kind:
                continue
            level = self._severity(kind, intent, t.get("intent") or "edit")
            worst = max(worst, level, key=lambda v: LEVEL_ORDER.get(v, 0))
            remain = _mins(float(t.get("expires_at") or 0) - _now())
            if kind == "file":
                reason = "同一个文件，两边都在写"
                suggestion = "等他 done/drop，或改用泳道 .agents/worktrees/<lane> 隔离后再合"
            elif kind == "dir":
                reason = "同一目录下同时改，改同一个文件只是时间问题"
                suggestion = "把 scope 收窄到各自负责的文件；公共文件让 Lead 统一改"
            elif kind == "dep":
                reason = "你动的模块是他的上游：他的构建/回归会吃到你的半成品"
                suggestion = "先做完再让他打包，或让他带 --scope 精确发布避开你的改动"
            else:
                reason = "同一模块不同目录，接口/装配面可能相互影响"
                suggestion = "改到公共 DTO / 配置时先在这里说一声（boardq say）"
            items.append({
                "task": t["id"], "agent": t.get("agent", ""),
                "title": t.get("title", ""), "level": level, "kind": kind,
                "paths": paths, "modules": sorted(common),
                "remainingMin": remain, "intent": t.get("intent") or "edit",
                "reason": reason, "suggestion": suggestion,
            })
        items.sort(key=lambda i: (-LEVEL_ORDER.get(i["level"], 0), i["task"]))
        return worst, items

    def _blast_locked(self, scope) -> dict:
        """我这批改动会波及哪些模块，以及谁正在那些模块上干活。"""
        if not scope:
            return {"tier": "", "modules": [], "downstream": [], "affects": []}
        if _impact is not None:
            imp = _impact.classify(scope)
            mods, complete = _impact.install_set(scope)
            tier = imp.get("tier", "")
        else:
            mods = sorted({_module_of(p) for p in scope} - {""})
            complete = False
            tier = "backend" if mods else "none"
        direct = sorted({_module_of(p) for p in scope} - {""})
        downstream = [m for m in mods if m not in direct]
        hit = set(mods or direct)
        affects = []
        for t in self.state["tasks"]:
            if t.get("status") != "active":
                continue
            if set(t.get("modules") or []) & hit:
                affects.append({"task": t["id"], "agent": t.get("agent", ""),
                                "title": t.get("title", ""),
                                "modules": sorted(set(t.get("modules") or []) & hit)})
        return {"tier": tier, "modules": direct, "downstream": downstream,
                "complete": bool(complete), "affects": affects}

    def check(self, agent: str = "", scope=None, intent: str = "edit",
              with_dirty: bool = False, exclude: int | None = None,
              project: str = "") -> dict:
        """只评估、不占位：我要动这些文件，会和谁撞。"""
        project = norm_project(project) or self.default_project
        scope = scoped_paths(scope, project, repo_root=self.repo_root, default_project=self.default_project)
        with self.lock:
            if self._reap_locked():
                self._save(event_type="reap", actor="board", payload={"autoHealed": True})
            level, conflicts = self._conflicts_locked(scope, agent, intent, exclude)
            blast = self._blast_locked(scope)
            claimed = set()
            for t in self.state["tasks"]:
                if t.get("status") == "active":
                    claimed.update(t.get("scope") or [])
            payload = {
                "ok": True, "level": level, "conflicts": conflicts, "blast": blast,
                "scope": [display_path(p) for p in scope], "scopeCount": len(scope),
                "project": project,
                "verdict": {"none": "可以开工", "info": "可以开工（同模块有人，注意接口）",
                            "warn": "建议先协调/隔离", "block": "同一文件已被占用"}[level],
            }
        if with_dirty:
            dirty = self._dirty_scope()
            if dirty is not None:
                unclaimed = [d for d in dirty if not _claimed(d, claimed)]
                payload["dirty"] = {"total": len(dirty), "unclaimed": unclaimed[:12],
                                    "unclaimedCount": len(unclaimed)}
        return payload

    @staticmethod
    def _dirty_scope():
        if _fingerprint is None:
            return None
        try:
            return _fingerprint.git_dirty_scope()
        except Exception:
            return None

    # ---------------------------------------------------------- 认领 ----
    def claim(self, agent: str, title: str, scope=None, intent: str = "edit",
              kind: str = "dev", ttl_min=None, lane: str = "", worktree: str = "",
              note: str = "", acceptance=None, parent=None, force: bool = False,
              client=None, priority=None, pid=None, host: str = "",
              wait: bool = False, project: str = "") -> dict:
        """建议性认领（advisory）：无冲突自由改；遇同文件冲突/独占锁时若 wait=True 自动有序排队。

        碰上别人的**独占锁**时会被挡住（decision=locked）——独占锁就是真锁，
        建议性任务不能用 --force 越过它，只能排队（--wait / boardq lock）或协商。
        """
        title = (title or "").strip()[:160]
        if not title:
            return {"ok": False, "error": "title 必填：一句话说明你要做什么"}
        agent = (agent or "agent").strip()[:40] or "agent"
        intent = intent if intent in INTENTS else "edit"
        kind = kind if kind in KINDS else "dev"
        try:
            ttl = int(ttl_min or DEFAULT_TTL[kind])
        except (TypeError, ValueError):
            ttl = DEFAULT_TTL[kind]
        ttl = max(MIN_TTL, min(MAX_TTL, ttl))
        project = norm_project(project) or self.default_project
        scope = scoped_paths(scope, project, repo_root=self.repo_root, default_project=self.default_project)
        modules = sorted({_module_of(p) for p in scope} - {""})
        try:
            prio = int(priority if priority is not None else DEFAULT_PRIORITY)
        except (TypeError, ValueError):
            prio = DEFAULT_PRIORITY
        prio = max(MIN_PRIORITY, min(MAX_PRIORITY, prio))

        with self.lock:
            if self._reap_locked():
                self._save(event_type="reap", actor="board", payload={"autoHealed": True})
            # 同一 agent 重复报同一件事：复用，不叠任务
            for t in self.state["tasks"]:
                if (t.get("status") in ("active", "waiting") and t.get("agent") == agent
                        and t.get("title") == title and set(t.get("scope") or []) == set(scope)):
                    return {"ok": True, "decision": "existing", "task": self._view(t),
                            "agent": agent, "conflicts": [],
                            "message": f"你已经有任务 #{t['id']} 挂在板上，直接续租即可"}
            auto_heal.heal_old_agent_tasks(self, agent, project, title, scope, _now())
            # 若存在已提交干净且超时无心跳的建议性阻塞者，自动回收交接
            blockers = self._file_blockers_locked(scope, exclude_agent=agent) if intent == "edit" else []
            if blockers and self._reap_stale_clean_locked(blockers):
                self._save(event_type="reap", actor="board")
            level, conflicts = self._conflicts_locked(scope, agent, intent)
            blast = self._blast_locked(scope)
            locked = [c for c in conflicts if c.get("kind") == "lock"]
            blocking = [c for c in conflicts if c["level"] == "block"]
            if (locked or (level == "block" and not force)) and wait and scope:
                now = _now()
                holders = self._file_blockers_locked(scope, exclude_agent=agent)
                if holders:
                    tid = self.state["next_task"]
                    self.state["next_task"] = tid + 1
                    task = {
                        "id": tid, "agent": agent, "title": title, "scope": scope,
                        "intent": intent, "kind": kind, "status": "waiting",
                        "mode": "advisory", "priority": prio, "project": project,
                        "modules": modules, "lane": (lane or "")[:60],
                        "worktree": (worktree or "")[:120], "note": (note or "")[:400],
                        "acceptance": [str(a)[:160] for a in (acceptance or [])][:8],
                        "parent": parent, "client": dict(client or {}),
                        "pid": pid, "host": host or HOST,
                        "created_at": now, "updated_at": now, "beat_at": now, "ttl": ttl,
                        "expires_at": now + QUEUE_TTL, "granted_at": None,
                        "closed_at": None, "result": "", "messages": [],
                    }
                    self.state["tasks"].append(task)
                    blk_views = [{"id": h["id"], "agent": h.get("agent"),
                                  "title": h.get("title"), "priority": h.get("priority"),
                                  "remainingMin": _mins(float(h.get("expires_at") or 0) - now)}
                                 for h in holders]
                    pos = self._queue_pos_locked(task)
                    self._say_locked(task, "board",
                                     f"已进入有序等待（第 {pos} 位），等 "
                                     + "、".join(f"#{b['id']} {b['agent']}" for b in blk_views)
                                     + " 释放后自动交接")
                    broken = self._break_cycles_locked()
                    self._save(event_type="claim_queued", task_id=tid, actor=agent, payload={"priority": prio, "position": pos, "scopeCount": len(scope)})
                    self.log(f"claim-wait#{tid} agent={agent} prio={prio} pos={pos}")
                    self._emit("claim", agent=agent, task_id=tid, outcome="queued",
                               reason="同文件冲突自动排队", scope_count=len(scope))
                    return {"ok": True, "decision": "queued", "agent": agent,
                            "task": self._view(task), "position": pos,
                            "blockers": blk_views, "conflicts": conflicts, "blast": blast,
                            "deadlockBroken": broken,
                            **({"notices": notices} if (notices := self.active_notices(project=project)) else {}),
                            "message": f"同文件有冲突，已排在第 {pos} 位等待自动交接"}
            if locked:
                who = "、".join(f"#{c['task']} {c['agent']}" for c in locked[:3])
                self._emit("claim", agent=agent, outcome="blocked", reason="独占锁阻塞",
                           scope_count=len(scope))
                return {"ok": False, "decision": "locked", "agent": agent,
                        "level": "block", "conflicts": conflicts, "blast": blast,
                        "message": f"{who} 持有独占锁，建议性认领不生效",
                        "hint": ("加上 `--wait 600` 自动排队，或 `boardq lock --title \"...\" --scope ...` 排队；"
                                 "独占锁不能被 --force 越过")}
            if level == "block" and not force:
                who = "、".join(f"#{c['task']} {c['agent']}" for c in blocking[:3])
                self._emit("claim", agent=agent, outcome="blocked", reason="同文件写冲突",
                           scope_count=len(scope))
                return {"ok": False, "decision": "blocked", "agent": agent,
                        "level": level, "conflicts": conflicts, "blast": blast,
                        "message": f"同一文件已被 {who} 占用，未认领",
                        "hint": ("加 `--wait 600` 自动有序排队，等对方 done/drop 后自动交接；"
                                 "或换泳道 .agents/worktrees/<lane> 后 --force 声明「我另开一支」")}
            tid = self.state["next_task"]
            self.state["next_task"] = tid + 1
            now = _now()
            task = {
                "id": tid, "agent": agent, "title": title, "scope": scope,
                "intent": intent, "kind": kind, "status": "active",
                "mode": "advisory", "priority": prio, "project": project,
                "modules": modules, "lane": (lane or "")[:60],
                "worktree": (worktree or "")[:120], "note": (note or "")[:400],
                "acceptance": [str(a)[:160] for a in (acceptance or [])][:8],
                "parent": parent, "client": dict(client or {}),
                "pid": pid, "host": host or HOST,
                "created_at": now, "updated_at": now, "beat_at": now, "ttl": ttl,
                "expires_at": now + ttl * 60, "granted_at": now, "closed_at": None,
                "result": "", "messages": [],
            }
            self.state["tasks"].append(task)
            rec = self.state["agents"].setdefault(agent, {
                "name": agent, "keys": [], "harness": (client or {}).get("harness", ""),
                "label": (client or {}).get("label", ""), "model": (client or {}).get("model", ""),
                "confidence": "", "first_seen": now, "last_seen": now, "tasks": 0, "done": 0})
            for key in ("model", "modelSource", "modelEvidence", "modelConfidence", "modelUpdatedAt"):
                if (client or {}).get(key):
                    rec[key] = client[key]
            rec["tasks"] = int(rec.get("tasks") or 0) + 1
            self._save(event_type="claim", task_id=tid, actor=agent, payload={"kind": kind, "intent": intent, "scopeCount": len(scope), "conflictLevel": level, "forced": bool(force)})
            self.log(f"claim#{tid} agent={agent} kind={kind} intent={intent} "
                     f"scope={len(scope)} level={level} force={int(force)}")
            self._emit("claim", agent=agent, task_id=tid,
                       outcome="warn" if level in ("warn", "block") else "ok",
                       scope_count=len(scope))
            return {"ok": True, "decision": "forced" if (force and level == "block") else "claimed",
                    "agent": agent, "level": level, "conflicts": conflicts, "blast": blast,
                    "task": self._view(task),
                    **({"notices": notices} if (notices := self.active_notices(project=project)) else {}),
                    "message": ("已登记，赶在别人之前把 scope 亮出来" if level in ("none", "info")
                                else "已登记，但和板上其它任务有交叉，先看一眼 conflicts")}

    _CONSOLE_ACTORS = frozenset({"operator", "gateway-operator", "console", "cockpit", "board-console", "agent"})
    _HARNESS_ALIASES = {
        "claude": "claude-code", "claudecode": "claude-code",
        "gemini": "gemini-cli", "geminicli": "gemini-cli",
        "agy-cli": "agy", "agycli": "agy", "antigravity-cli": "agy", "antigravitycli": "agy",
        "chatgpt": "codex", "openai": "codex", "codexchatgpt": "codex",
        "devincli": "devin", "deepseek": "deepseek-harness",
        "mimo": "mimo-harness", "intellij": "idea", "intellijidea": "idea",
        "githubcopilot": "copilot-cli", "copilot": "copilot-cli",
    }

    def _resolve_takeover_target(
        self,
        harness: str,
        model: str,
        agent: str,
        owner: str,
        client: dict | None,
        exec_mode: str = "",
    ) -> dict:
        raw_h = str(harness or "").strip()
        mode = str(exec_mode or "").strip().lower()
        if mode and mode not in ("none", "handoff", "exec", "dry-run"):
            return {"ok": False, "error": f"不支持的接管执行模式：{mode}（可选 none / handoff / exec / dry-run）"}
        if mode == "none":
            mode = ""

        eff_client = dict(client or {})
        inferred_h = raw_h or str(eff_client.get("harness") or "").strip()
        spec = None
        resolved_h = ""

        if inferred_h:
            key = inferred_h.lower()
            compact = re.sub(r"[^a-z0-9]+", "", key)
            cand = self._HARNESS_ALIASES.get(key) or self._HARNESS_ALIASES.get(compact) or key
            items = []
            try:
                if getattr(self, "runner", None) is not None:
                    raw_res = self.runner.list_harnesses(force_probe=False)
                    if isinstance(raw_res, dict):
                        items = raw_res.get("items") or []
                    elif isinstance(raw_res, list):
                        items = raw_res
            except Exception:
                items = []
            by_id = {str(x.get("id") or "").strip().lower(): x for x in items if isinstance(x, dict) and x.get("id")}
            spec = by_id.get(cand) or by_id.get(key)
            if spec is not None:
                resolved_h = str(spec.get("id") or cand)
            elif raw_h:
                return {"ok": False, "error": f"未知客户端 Harness：{raw_h}，请从 Harness 中心支持的客户端中选择"}
            else:
                resolved_h = cand

        if mode and not resolved_h:
            return {"ok": False, "error": f"指定 execMode={mode} 时必须提供目标客户端 harness"}

        if mode == "exec" and spec is not None:
            label = str(spec.get("label") or resolved_h)
            if not spec.get("supportsExec"):
                return {"ok": False, "error": f"客户端 {label} ({resolved_h}) 不支持异步 CLI 执行（exec），请改用对话交接或 handoff 模式"}
            if spec.get("available") is False:
                return {"ok": False, "error": f"客户端 {label} ({resolved_h}) 未检测到本机可用 CLI，请先在 Harness 中心安装或改用其他客户端"}

        eff_model = str(model or "").strip()[:80]
        if resolved_h:
            eff_client["harness"] = resolved_h
            if spec is not None:
                eff_client["label"] = str(spec.get("label") or eff_client.get("label") or resolved_h)[:80]
                if not eff_model:
                    eff_model = str(eff_client.get("model") or spec.get("effectiveModel") or spec.get("defaultModel") or "").strip()[:80]
            elif not eff_client.get("label"):
                eff_client["label"] = resolved_h[:80]
            if eff_model:
                eff_client["model"] = eff_model
        elif eff_model:
            eff_client["model"] = eff_model

        raw_agent = (agent or "").strip()[:40]
        if resolved_h and (not raw_agent or raw_agent.lower() in self._CONSOLE_ACTORS):
            picked = ""
            target_fam = client_family(resolved_h)
            for name, rec in (self.state.get("agents") or {}).items():
                if not name or name == owner or name.lower() in self._CONSOLE_ACTORS:
                    continue
                if client_family(rec.get("harness"), actor=name) == target_fam:
                    picked = name
                    break
            if not picked:
                picked = resolved_h if resolved_h != owner else f"{resolved_h}-takeover"
            eff_agent = picked[:40]
        else:
            eff_agent = raw_agent or "agent"

        return {
            "ok": True,
            "agent": eff_agent,
            "harness": resolved_h,
            "model": eff_model,
            "client": eff_client,
            "execMode": mode,
            "spec": spec,
        }

    def take(self, task_id, agent: str, ttl_min=None, note: str = "",
             force: bool = False, wait: bool = False, priority=None,
             client=None, pid=None, host: str = "",
             harness: str = "", model: str = "", effort: str = "",
             permission_mode: str = "default", exec_mode: str = "",
             instruction: str = "", cwd: str = "", isolation: str = "",
             is_local: bool = False, open_client: bool = False) -> dict:
        """接管无主/掉线任务：换 agent/客户端 Harness 用同一 scope/title/验收标准续干。

        客户端（如 codex）额度耗尽或会话被杀时，旧任务还挂在板上——它的 scope、
        验收标准和留言本身就是最好的交接上下文，不该让别人从零再 start 一条。

        可接管的条件（先跑一遍 reap，把刚死的任务翻成 expired）：
          * expired / abandoned / revoked —— 原主已离场，scope 已释放；
          * active / waiting 但心跳已 stale（>15 分钟无心跳）且 force=True ——
            原占用转 revoked 并留言告知原主；没加 force 只提示不动手；
          * 仍在租约内且有心跳的 active/waiting 不抢：协商走 say，
            急活用 boardq lock --preempt。

        支持显式指定目标客户端 `harness`（及 `model` / `exec_mode` 等）：
          * 自动将 `client.harness` / `active_harness` / `client.model` 规范写入新任务，
            避免接管后退化为「未知客户端 / gateway-operator」；
          * `exec_mode` 为 `exec` / `handoff` / `dry-run` 时在接管成功后自动派发至目标 Harness/CLI。
        """
        now = _now()
        with self.lock:
            if self._reap_locked():
                self._save(event_type="reap", actor="board")
            t = self._find(task_id)
            if not t:
                return {"ok": False, "error": f"任务 {task_id} 不存在"}
            status = t.get("status")
            owner = t.get("agent") or ""
            resolved = self._resolve_takeover_target(
                harness=harness, model=model, agent=agent,
                owner=owner, client=client, exec_mode=exec_mode,
            )
            if not resolved.get("ok"):
                return resolved
            agent = resolved["agent"]
            target_harness = resolved["harness"]
            target_model = resolved["model"]
            eff_client = resolved["client"]
            eff_exec_mode = resolved["execMode"]
            # 先快照原任务参数，再做 force 撤销（撤销会往 note 追加接管说明，
            # 那是给原主看的，不该带进新任务）
            src = {k: t.get(k) for k in ("title", "scope", "intent", "kind", "mode",
                                         "ttl", "lane", "worktree", "acceptance",
                                         "priority", "note", "project")}
            if status in ("active", "waiting"):
                if owner == agent:
                    return {"ok": False, "error": f"任务 #{task_id} 本来就在你名下，"
                                                  f"续租用 boardq beat {task_id}"}
                beat = float(t.get("beat_at") or t.get("updated_at") or now)
                stale_min = _mins(now - beat)
                if now - beat <= STALE_AFTER:
                    what = (f"租约还剩 {_mins(float(t.get('expires_at') or 0) - now)}′"
                            if status == "active" else "排队请求仍有效")
                    return {"ok": False,
                            "error": f"任务 #{task_id} 仍在 {owner} 手里"
                                     f"（{what}，心跳正常），不能接管",
                            "hint": "boardq say 协商；真掉线的话租约到期会自动释放并自动交接队首"}
                if not force:
                    return {"ok": False,
                            "error": f"任务 #{task_id} 心跳已 {stale_min}′ 未动"
                                     f"（可能掉线），确认接管请加 --force",
                            "hint": f"boardq take {task_id} --force"}
                t["status"] = "revoked"
                t["result"] = "taken_over"
                t["closed_at"] = now
                t["updated_at"] = now
                t["note"] = ((t.get("note") or "")
                             + f" [超时无心跳，被 {agent} 接管]")[:400]
                self._say_locked(
                    t, "board",
                    f"任务 #{t['id']} 心跳超时 {stale_min}′，已由 {agent} 接管；"
                    "若你还在做，请重新 boardq start 并在 note 里说明分工")
                self._save(event_type="takeover_revoke", task_id=t["id"], actor=agent, payload={"previousOwner": owner, "staleMin": stale_min, "targetHarness": target_harness})
                self.log(f"take-revoke#{t['id']} agent={owner} staleMin={stale_min}")
            elif status == "done":
                return {"ok": False, "error": f"任务 #{task_id} 已完成；"
                                              "要返工请 boardq start 新任务（--parent 可挂它）"}
        note_txt = (note or "").strip() or (src.get("note") or "")
        prio = priority if priority is not None else src.get("priority")
        if src["mode"] == "exclusive":
            res = self.acquire(agent=agent, title=src["title"], scope=src["scope"],
                               priority=prio, ttl_min=ttl_min, kind=src["kind"],
                               note=note_txt, lane=src["lane"],
                               worktree=src["worktree"], pid=pid, host=host,
                               client=eff_client, project=src.get("project") or self.default_project)
        else:
            res = self.claim(agent=agent, title=src["title"], scope=src["scope"],
                             intent=src["intent"] or "edit",
                             kind=src["kind"] or "dev",
                             ttl_min=ttl_min if ttl_min is not None else src["ttl"],
                             lane=src["lane"], worktree=src["worktree"],
                             note=note_txt, acceptance=src["acceptance"],
                             force=force, client=eff_client, priority=prio,
                             pid=pid, host=host, wait=wait,
                             project=src.get("project") or self.default_project)
        if not res.get("ok") or not (res.get("task") or {}).get("id"):
            return res
        new_id = res["task"]["id"]
        with self.lock:
            new_t = self._find(new_id)
            old_t = self._find(task_id)
            if new_t and old_t and new_t["id"] != old_t["id"]:
                new_t["continued_from"] = old_t["id"]
                if target_harness:
                    new_t["active_harness"] = target_harness
                    new_t["client"] = dict(eff_client)
                    rec = self.state["agents"].setdefault(agent, {
                        "name": agent, "keys": [], "harness": target_harness,
                        "label": eff_client.get("label", ""), "model": target_model,
                        "confidence": "", "first_seen": now, "last_seen": now, "tasks": 0, "done": 0,
                    })
                    rec["harness"] = target_harness
                    if eff_client.get("label"):
                        rec["label"] = eff_client["label"]
                    if target_model:
                        rec["model"] = target_model
                    rec["last_seen"] = now
                # 旧任务的留言是掉线前最后的进展记录，整段带进新任务
                for m in (old_t.get("messages") or [])[-KEEP_MSG:]:
                    mid = self.state["next_msg"]
                    self.state["next_msg"] = mid + 1
                    new_t["messages"] = (new_t.get("messages") or [])[-KEEP_MSG:] + [
                        {"id": mid, "from": str(m.get("from") or "?")[:40],
                         "text": str(m.get("text") or "")[:500],
                         "at": _epoch_seconds(m.get("ts") or m.get("at"), now)}]
                harness_tag = f"（目标客户端 {target_harness}" + (f" · {target_model}" if target_model else "") + "）" if target_harness else ""
                self._say_locked(new_t, "board",
                                 f"本任务接管自 #{old_t['id']}（原主 {owner}，"
                                 f"原状态 {status}）{harness_tag}，上方留言为原任务上下文")
                if old_t.get("status") in ("expired", "abandoned", "revoked"):
                    self._say_locked(old_t, "board",
                                     f"已由 {agent}{harness_tag} 接管 → #{new_id}，原主回归可看该任务")
                self._save(event_type="takeover", task_id=new_id, actor=agent, payload={
                    "continuedFrom": old_t["id"],
                    "previousOwner": owner,
                    "targetHarness": target_harness,
                    "targetModel": target_model,
                    "execMode": eff_exec_mode,
                })
                self.log(f"take#{new_id} from={old_t['id']} agent={agent} harness={target_harness or '-'} status={status}")
                self._emit("take", agent=agent, task_id=new_id, outcome="ok",
                           reason=f"接管 #{old_t['id']}")
                res["task"] = self._view(new_t)
        res["continuedFrom"] = int(task_id)
        res["previousOwner"] = owner
        res["targetHarness"] = target_harness
        res["targetModel"] = target_model
        res["message"] = f"已接管 #{task_id}（原主 {owner}）→ 新任务 #{new_id}：" \
                         + (res.get("message") or "")
        if target_harness and eff_exec_mode in ("exec", "handoff", "dry-run"):
            dispatch_res = self.switch_harness(
                new_id,
                target_harness,
                actor=agent,
                model=target_model,
                exec_mode=eff_exec_mode,
                permission_mode=str(permission_mode or "default"),
                effort=str(effort or ""),
                instruction=(instruction or note_txt or ""),
                cwd=(cwd or src.get("worktree") or ""),
                isolation=(isolation or ("auto" if eff_exec_mode == "exec" else "shared")),
                cancel_running=False,
                is_local=is_local,
                open_client=open_client,
            )
            res["dispatch"] = dispatch_res
            if dispatch_res.get("run"):
                res["run"] = dispatch_res.get("run")
            if not dispatch_res.get("ok"):
                res["dispatchError"] = dispatch_res.get("error") or "目标客户端派发失败"
                res["message"] += f"（接管已登记，但派发 {target_harness} 失败：{res['dispatchError']}）"
            else:
                res["message"] += f"（已派发 {target_harness} [{eff_exec_mode}]）"
        return res

    # ---------------------------------------------------------- 生命周期 ----
    def _find(self, task_id) -> dict | None:
        try:
            tid = int(task_id)
        except (TypeError, ValueError):
            return None
        for t in self.state["tasks"]:
            if t["id"] == tid:
                return t
        return None

    def beat(self, task_id, agent: str = "", ttl_min=None) -> dict:
        with self.lock:
            t = self._find(task_id)
            if not t:
                return {"ok": False, "error": f"任务 {task_id} 不存在"}
            if t.get("status") != "active":
                return {"ok": False, "error": f"任务 {task_id} 已经 {t.get('status')}，不能再续租"}
            if agent and t.get("agent") != agent:
                return {"ok": False, "error": f"任务 {task_id} 属于 {t.get('agent')}，你续不了"}
            now = _now()
            # 续租按原租约长度顺延（不按「距上次心跳」算，避免掉线越久续得越少）
            extend = (float(ttl_min) * 60 if ttl_min
                      else float(t.get("ttl") or DEFAULT_TTL.get(t.get("kind") or "dev", 60)) * 60)
            t["expires_at"] = max(float(t.get("expires_at") or 0), now) + extend
            t["updated_at"] = now
            t["beat_at"] = now
            self._save(event_type="beat", task_id=t["id"], actor=agent or t.get("agent") or "")
            return {"ok": True, "task": self._view(t), "message": "已续租"}

    def close(self, task_id, agent: str = "", result: str = "done", note: str = "") -> dict:
        result = result if result in ("done", "abandoned") else "done"
        with self.lock:
            t = self._find(task_id)
            if not t:
                return {"ok": False, "error": f"任务 {task_id} 不存在"}
            if agent and t.get("agent") != agent:
                return {"ok": False, "error": f"任务 {task_id} 属于 {t.get('agent')}，你关不了"}
            t["status"] = result
            t["result"] = result
            t["note"] = (note or t.get("note") or "")[:400]
            t["closed_at"] = _now()
            t["updated_at"] = _now()
            rec = self.state["agents"].get(t.get("agent") or "")
            if rec is not None and result == "done":
                rec["done"] = int(rec.get("done") or 0) + 1
            close_note = (note or "").strip()
            if result == "done":
                if close_note:
                    self._say_locked(t, agent or t.get("agent") or "agent", "完成结论：" + close_note[:360])
                else:
                    self._say_locked(t, "board", git_evidence.completion_evidence_note(t, self.storage, repo_root=str(self.repo_root))[:500])
            # 释放即交接：同 scope 排在队首的等待者立刻拿到锁，不需要它自己轮询
            granted = self._grant_next_locked()
            self._save(event_type="close", task_id=t["id"], actor=agent or t.get("agent") or "", payload={"result": result, "granted": granted})
            self.log(f"close#{t['id']} agent={t.get('agent')} result={result} granted={granted}")
            self._emit("close", agent=t.get("agent"), task_id=t["id"], outcome="ok")
            return {"ok": True, "task": self._view(t), "granted": granted,
                    "message": f"任务 #{t['id']} 已 {result}"
                               + (f"；锁已交给 #{granted[0]}" if granted else "")}

    def complete_by_deploy(self, round_id: int, participants: list[dict]) -> int:
        return auto_heal.complete_by_deploy(self, round_id, participants)

    def close_all(self, agent: str, note: str = "", result: str = "abandoned") -> dict:
        result = result if result in ("done", "abandoned") else "abandoned"
        with self.lock:
            ids = []
            for t in self.state["tasks"]:
                if t.get("status") in ("active", "waiting") and t.get("agent") == agent:
                    t["status"] = result
                    t["result"] = result
                    t["note"] = (note or "agent 收工")[:400]
                    t["closed_at"] = _now()
                    t["updated_at"] = _now()
                    ids.append(t["id"])
            granted = self._grant_next_locked() if ids else []
            if ids:
                self._save(event_type="close_all", actor=agent, payload={"result": result, "taskIds": ids, "granted": granted})
                self.log(f"close_all agent={agent} result={result} ids={ids} granted={granted}")
                self._emit("close_all", agent=agent, outcome="ok", reason=f"{len(ids)} tasks")
            return {"ok": True, "closed": ids, "granted": granted}

    # ---------------------------------------------------------- 协作留言 ----
    def say(self, task_id, agent: str, text: str) -> dict:
        text = (text or "").strip()[:500]
        if not text:
            return {"ok": False, "error": "留言不能为空"}
        with self.lock:
            t = self._find(task_id)
            if not t:
                return {"ok": False, "error": f"任务 {task_id} 不存在"}
            msg = self._say_locked(t, agent or "agent", text)
            self._save(event_type="say", task_id=t["id"], actor=msg.get("from") or agent or "")
            self.log(f"say#{t['id']} from={msg['from']} {text[:40]}")
            return {"ok": True, "message": msg, "task": self._view(t)}

    def assign(self, task_id, actor: str, assignee: str, note: str = "") -> dict:
        """把任务指派给另一个客户端：不改写当前 owner，避免破坏租约；
        接收方会在 inbox 看到指令，接管/认领后血缘仍可追溯。

        交接态（expired/abandoned/revoked）也必须能指派：最常见的场景就是原客户端
        额度耗尽掉线，正需要点名一个还有额度的客户端去 take 续干。指派只登记意图，
        scope 不在这里占，接收方 take 时照常走冲突检查。done 不指派：返工该开新任务。"""
        actor = (actor or "board").strip()[:40]
        assignee = (assignee or "").strip()[:40]
        if not assignee:
            return {"ok": False, "error": "assignee 不能为空"}
        with self.lock:
            t = self._find(task_id)
            if not t:
                return {"ok": False, "error": f"任务 {task_id} 不存在"}
            status = t.get("status")
            handoff = status in ("expired", "abandoned", "revoked")
            if status not in ("active", "waiting") and not handoff:
                return {"ok": False, "error": f"任务 #{task_id} 已 {status}，不能指派",
                        "hint": f"返工请 boardq start 新任务（--parent {task_id}）"}
            t["assignee"] = assignee
            t["updated_at"] = _now()
            text = (note or "").strip()[:240]
            ask = f"请用 boardq take {t['id']} 接管续干（scope/验收/留言随带）" if handoff else "请接手/关注此任务"
            instruction = f"@{assignee} {ask}" + (f"：{text}" if text else "")
            msg = self._say_locked(t, actor, instruction, to=assignee)
            self._save(event_type="assign", task_id=t["id"], actor=actor, payload={"assignee": assignee, "status": status})
            self.log(f"assign#{t['id']} {actor}->{assignee} status={status}")
            self._emit("assign", agent=actor, task_id=t["id"], outcome="ok", reason=f"to {assignee}")
            out = {"ok": True, "message": msg, "task": self._view(t),
                   "text": f"已指派给 {assignee}，对方 inbox 可见"
                           + (f"；对方需 boardq take {t['id']} 接管" if handoff else "")}
            # 已被别人接管续作过的交接任务，再指派多半是误点旧卡：提示续作任务号，不拦
            follow = [x for x in self.state["tasks"] if x.get("continued_from") == t["id"]]
            if handoff and follow:
                last = follow[-1]
                out["warning"] = f"#{t['id']} 已由 #{last['id']}（{last.get('agent', '')}，{last.get('status')}）续作，确认不是要指派那条"
            return out

    def inbox(self, agent: str, mark: bool = True) -> dict:
        """别人留给我名下任务（或直接点名给我）的留言。"""
        with self.lock:
            rec = self.state["agents"].get(agent) or {}
            cursor = int(rec.get("cursor") or 0)
            out = []
            for t in self.state["tasks"]:
                for m in t.get("messages") or []:
                    if m["id"] <= cursor or m.get("from") == agent:
                        continue
                    if t.get("agent") != agent and m.get("to") not in (agent, ""):
                        continue
                    out.append({**m, "task": t["id"], "taskTitle": t.get("title", ""),
                                "taskOwner": t.get("agent", "")})
            out.sort(key=lambda m: m["id"])
            if mark and out:
                rec["cursor"] = out[-1]["id"]
                self.state["agents"][agent] = rec
                self._save(event_type="inbox_read", actor=agent, payload={"unread": len(out)})
            return {"ok": True, "unread": len(out), "messages": out}

    # ---------------------------------------------------------- 视图 ----
    @staticmethod
    def _view(t: dict, now: float | None = None) -> dict:
        now = now or _now()
        scope = t.get("scope") or []
        expires = float(t.get("expires_at") or 0)
        beat = float(t.get("beat_at") or t.get("updated_at") or 0)
        return {
            "id": t["id"], "agent": t.get("agent", ""), "assignee": t.get("assignee", ""), "title": t.get("title", ""),
            "status": t.get("status"), "intent": t.get("intent", "edit"),
            "kind": t.get("kind", "dev"), "lane": t.get("lane", ""),
            "worktree": t.get("worktree", ""), "modules": t.get("modules") or [],
            "project": t.get("project") or self.default_project,
            "scope": [display_path(p)[:120] for p in scope[:8]], "scopeCount": len(scope),
            "note": t.get("note", ""), "acceptance": t.get("acceptance") or [],
            "parent": t.get("parent"),
            "createdAt": _iso(t.get("created_at")), "updatedAt": _iso(t.get("updated_at")),
            "expiresAt": _iso(expires), "closedAt": _iso(t.get("closed_at")),
            "ageMin": _mins(now - float(t.get("created_at") or now)),
            "remainingMin": _mins(expires - now) if t.get("status") == "active" else 0,
            "stale": bool(t.get("status") == "active" and now - beat > STALE_AFTER),
            "msgs": len(t.get("messages") or []),
            "lastMsg": ((t.get("messages") or [{}])[-1].get("text") or "")[:120]
                       if t.get("messages") else "",
            "client": {"label": (t.get("client") or {}).get("label", ""),
                       "model": (t.get("client") or {}).get("model", ""),
                       "harness": (t.get("client") or {}).get("harness", "")},
            "activeHarness": t.get("active_harness") or (t.get("client") or {}).get("harness", ""),
            "clientFamily": client_family(t.get("active_harness"), (t.get("client") or {}).get("harness"),
                                          actor=t.get("agent")),
            "beatAt": _iso(beat),
            "host": t.get("host", ""),
            "mode": t.get("mode") or "advisory",
            "priority": int(t.get("priority") or DEFAULT_PRIORITY),
            "pid": t.get("pid"),
            "grantedAt": _iso(t.get("granted_at")),
            "expireReason": t.get("expire_reason") or "",
            "continuedFrom": t.get("continued_from"),
        }

    def _pairwise_conflicts(self, tasks, waiting=()) -> list[dict]:
        """看板上两两冲突：给人一眼看出「这几个人正在同一块地上」。"""
        out = []
        for i, a in enumerate(tasks):
            for b in tasks[i + 1:]:
                if a.get("agent") == b.get("agent"):
                    continue
                locked = a.get("mode") == "exclusive" or b.get("mode") == "exclusive"
                hits = (_lock_overlap(a.get("scope") or [], b.get("scope") or []) if locked
                        else _overlap(a.get("scope") or [], b.get("scope") or []))
                if not hits:
                    continue
                kind = "file" if any(k == "file" for _p, k in hits) else "dir"
                out.append({"a": a["id"], "b": b["id"],
                            "agents": [a.get("agent"), b.get("agent")],
                            "titles": [a.get("title"), b.get("title")],
                            "kind": "lock" if locked else kind,
                            "level": "block" if (locked or kind == "file") else "warn",
                            "paths": [p for p, _k in hits][:4]})
        return out

    def active_notices(self, project: str = "") -> list[dict]:
        try:
            from . import notices_store
            return notices_store.list_active_notices(self.storage, project=project)
        except Exception:
            return []

    def board(self, project: str = "") -> dict:
        project_key = str(project or "")

        def visible(t: dict) -> bool:
            return not project_key or str(t.get("project") or self.default_project) == project_key

        with self.lock:
            if self._reap_locked():
                self._save(event_type="reap", actor="board", payload={"autoHealed": True})
            now = _now()
            active = [t for t in self.state["tasks"]
                      if t.get("status") == "active" and visible(t)]
            waiting = self._queue_sort([t for t in self.state["tasks"]
                                        if t.get("status") == "waiting" and visible(t)])
            recent = [t for t in self.state["tasks"]
                      if t.get("status") != "active" and visible(t)][-12:]
            visible_ids = {t["id"] for t in active + waiting}
            heat: dict[str, list[str]] = {}
            for t in active:
                for m in t.get("modules") or []:
                    heat.setdefault(m, [])
                    if t.get("agent") not in heat[m]:
                        heat[m].append(t.get("agent"))
            views = {t["id"]: self._view(t, now) for t in active}
            # 建议性任务碰上独占锁：标出来，别让人以为「没人拦就是没人动」
            for t in active:
                if t.get("mode") == "exclusive":
                    continue
                sup = [h["id"] for h in self._exclusive_holders_locked(t.get("scope") or [],
                                                                      exclude=t["id"])
                       if h["id"] in visible_ids]
                if sup:
                    views[t["id"]]["suppressedBy"] = sup
            queue = []
            for t in waiting:
                v = self._view(t, now)
                v["position"] = self._queue_pos_locked(t)
                v["blockers"] = [{"id": h["id"], "agent": h.get("agent"),
                                  "remainingMin": _mins(float(h.get("expires_at") or 0) - now)}
                                 for h in self._exclusive_holders_locked(t.get("scope") or [],
                                                                         exclude=t["id"])
                                 if h["id"] in visible_ids]
                queue.append(v)
            return {
                "ok": True, "asOf": _iso(now),
                "counts": {"active": len(active),
                           "agents": len({t.get("agent") for t in active}),
                           "locked": sum(1 for t in active if t.get("mode") == "exclusive"),
                           "waiting": len(waiting),
                           "stale": sum(1 for t in active
                                        if now - float(t.get("beat_at") or now) > STALE_AFTER)},
                "tasks": [views[t["id"]] for t in sorted(active, key=lambda x: x["id"])],
                "queue": queue,
                "recent": [self._view(t, now) for t in recent],
                "conflicts": self._pairwise_conflicts(active, waiting),
                "heat": heat,
                "notices": self.active_notices(project=project_key),
            }

    def cockpit(self) -> dict:
        data = self.board()
        active = list(data.get("tasks") or [])
        queued = list(data.get("queue") or [])
        agents: dict[str, dict] = {}
        projects: dict[str, dict] = {}

        def agent_bucket(name: str) -> dict:
            return agents.setdefault(name, {
                "name": name, "label": "", "model": "", "harness": "",
                "modelSource": "", "modelEvidence": "", "modelUpdatedAt": "",
                "active": 0, "waiting": 0, "locks": 0, "stale": 0,
                "projects": set(), "modules": set(), "taskIds": [], "scopeCount": 0,
                "lastSeen": None,
            })

        def project_bucket(key: str) -> dict:
            return projects.setdefault(key, {
                "key": key, "label": self.project_label(key), "active": 0, "waiting": 0,
                "locks": 0, "stale": 0, "agents": set(), "modules": set(),
                "taskIds": [], "scopeCount": 0,
            })

        for task in active + queued:
            name = task.get("agent") or "unknown"
            client = task.get("client") or {}
            a = agent_bucket(name)
            a["label"] = a["label"] or client.get("label", "")
            a["model"] = a["model"] or client.get("model", "")
            a["harness"] = a["harness"] or client.get("harness", "")
            for key in ("modelSource", "modelEvidence", "modelUpdatedAt"):
                a[key] = a[key] or client.get(key, "")
            is_active = task.get("status") == "active"
            a["active" if is_active else "waiting"] += 1
            if is_active and task.get("mode") == "exclusive":
                a["locks"] += 1
            if task.get("stale"):
                a["stale"] += 1
            a["taskIds"].append(task.get("id"))
            a["scopeCount"] += int(task.get("scopeCount") or 0)
            project = task.get("project") or self.default_project
            a["projects"].add(project)
            for module in task.get("modules") or []:
                a["modules"].add(module)

            p = project_bucket(project)
            p["active" if is_active else "waiting"] += 1
            if is_active and task.get("mode") == "exclusive":
                p["locks"] += 1
            if task.get("stale"):
                p["stale"] += 1
            p["agents"].add(name)
            p["taskIds"].append(task.get("id"))
            p["scopeCount"] += int(task.get("scopeCount") or 0)
            for module in task.get("modules") or []:
                p["modules"].add(module)

        registry = []
        with self.lock:
            for name, rec in sorted((self.state.get("agents") or {}).items()):
                row = {"name": name, "label": rec.get("label", ""),
                       "model": rec.get("model", ""), "harness": rec.get("harness", ""),
                       "modelSource": rec.get("modelSource", ""),
                       "modelEvidence": rec.get("modelEvidence", ""),
                       "modelUpdatedAt": rec.get("modelUpdatedAt", ""),
                       "tasks": int(rec.get("tasks") or 0), "done": int(rec.get("done") or 0),
                       "lastSeen": _iso(rec.get("last_seen"))}
                registry.append(row)
                a = agent_bucket(name)
                a["label"] = row["label"] or a["label"]
                a["model"] = row["model"] or a["model"]
                a["harness"] = row["harness"] or a["harness"]
                for key in ("modelSource", "modelEvidence", "modelUpdatedAt"):
                    a[key] = row[key] or a[key]
                a["lastSeen"] = row["lastSeen"]

        def finish_agent(row: dict) -> dict:
            out = dict(row)
            out["projects"] = sorted(out["projects"])
            out["modules"] = sorted(out["modules"])
            out["busy"] = bool(out["active"] or out["waiting"])
            return out

        def finish_project(row: dict) -> dict:
            out = dict(row)
            out["agents"] = sorted(out["agents"])
            out["modules"] = sorted(out["modules"])
            return out

        agent_rows = sorted((finish_agent(a) for a in agents.values()),
                            key=lambda a: (-a["active"], -a["locks"], a["name"]))
        project_rows = sorted((finish_project(p) for p in projects.values()),
                              key=lambda p: (-p["active"], -p["locks"], p["key"]))
        links = [{"agent": a["name"], "project": p, "tasks": a["active"] + a["waiting"],
                  "locks": a["locks"], "stale": a["stale"]}
                 for a in agent_rows for p in a["projects"]]
        data.update({
            "defaultProject": self.default_project,
            "workspace": str(self.repo_root),
            "directory": registry,
            "agents": agent_rows,
            "projects": project_rows,
            "links": links,
            "revision": self.revision,
            "storage": self.storage.stats(),
            "activeRuns": self.storage.active_runs(),
            "harnesses": self.runner.list_harnesses(),
            "registeredProjects": self.hub.list_projects().get("items") or [],
            "hub": {
                "projectsTotal": len(self.storage.list_projects()),
                "skillsTotal": len(self.storage.list_skills()),
                "skillsShared": len(self.storage.list_skills(shared=True)),
                "mcpErrorsTotal": len(self.storage.list_mcp_errors()),
                "mcpErrorsShared": len(self.storage.list_mcp_errors(shared=True)),
            },
            "capabilities": {
                "multiProject": True,
                "interactiveClaim": True,
                "takeover": True,
                "deployQueue": True,
                "skillSharing": "ccp+local",
                "sqliteStorage": True,
                "sseEvents": True,
                "harnessSwitch": True,
                "projectRegistry": True,
                "ruleInjection": True,
                "clientSkillSharing": True,
                "mcpErrorSharing": True,
            },
            "model": "agent-board-cockpit/v1",
        })
        return data

    def query_tasks(
        self,
        *,
        status: str = "",
        project: str = "",
        harness: str = "",
        client: str = "",
        mode: str = "",
        q: str = "",
        sort: str = "updated_desc",
        page: int = 1,
        page_size: int = 20,
        include_closed: bool = True,
    ) -> dict:
        with self.lock:
            if self._reap_locked():
                self._save(event_type="reap", actor="board")
            rev = self.revision
        res = self.storage.query_tasks(
            status=status,
            project=project,
            harness=harness,
            client=client,
            mode=mode,
            q=q,
            sort=sort,
            page=page,
            page_size=page_size,
            include_closed=include_closed,
            stale_after=STALE_AFTER,
            default_project=self.default_project,
            display_path_fn=display_path,
        )
        res["revision"] = rev
        return res

    def task_detail(self, task_id) -> dict:
        try:
            tid = int(task_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"任务 {task_id} 不存在"}
        with self.lock:
            mem_task = self._find(tid)
            mem_view = self._view(mem_task) if mem_task else None
            mem_scope = [display_path(p) for p in (mem_task.get("scope") or [])] if mem_task else []
            mem_msgs = list(mem_task.get("messages") or []) if mem_task else []
        db_task, db_msgs, runs = self.storage.get_task_full(tid)
        if not mem_task and not db_task:
            return {"ok": False, "error": f"任务 {task_id} 不存在"}
        if mem_view is not None:
            view = mem_view
            view["fullScope"] = mem_scope
            msgs = mem_msgs
        else:
            assert db_task is not None
            view = self._view(db_task)
            view["fullScope"] = [display_path(p) for p in (db_task.get("scope") or [])]
            msgs = db_msgs
        try:
            chats = self.chat.list_task_chats(tid)
        except Exception:
            chats = []
        return {"ok": True, "task": view, "messages": msgs, "runs": runs, "chats": chats, "revision": self.revision}

    # ---------------------------------------------------- gateway hub ----
    def list_projects(self, *, page: int | None = None, page_size: int = 20, q: str = "", status: str = "") -> dict:
        return self.hub.list_projects(page=page, page_size=page_size, q=q, status=status)

    def import_project(self, path: str, label: str = "", actor: str = "") -> dict:
        res = self.hub.import_project(path, label=label, actor=actor)
        if res.get("ok"):
            self.notify_change("project_import", actor=actor,
                               payload={"project": (res.get("project") or {}).get("key"), "path": path[:160]})
        return res

    def inject_project_rules(self, key_or_path: str, clients=None, actor: str = "", gateway: str = "") -> dict:
        res = self.hub.inject_rules(key_or_path, clients=clients or [], actor=actor, gateway=gateway)
        if res.get("ok"):
            self.notify_change("project_rules_injected", actor=actor,
                               payload={"project": (res.get("project") or {}).get("key"),
                                        "files": len(res.get("files") or [])})
        return res

    def scan_local_skills(
        self,
        force: bool = False,
        *,
        page: int | None = None,
        page_size: int = 50,
        q: str = "",
        harness: str = "",
        origin: str = "",
        project_key: str = "",
        root_path: str = "",
        shared=None,
    ) -> dict:
        return self.hub.scan_skills(
            force=force,
            page=page,
            page_size=page_size,
            q=q,
            harness=harness,
            origin=origin,
            project_key=project_key,
            root_path=root_path,
            shared=shared,
        )

    def get_skill_detail(self, skill_id: str) -> dict:
        return self.hub.get_skill_detail(skill_id)

    def import_skill_dir(self, path: str, label: str = "", harness: str = "", actor: str = "") -> dict:
        res = self.hub.import_skill_dir(path, label=label, harness=harness, actor=actor)
        if res.get("ok"):
            self.notify_change("skill_root_import", actor=actor,
                               payload={"root": (res.get("root") or {}).get("rootPath"), "skills": res.get("skillsScanned", 0)})
        return res

    def remove_skill_dir(self, root_id_or_path: str, actor: str = "") -> dict:
        res = self.hub.remove_skill_dir(root_id_or_path)
        if res.get("ok"):
            self.notify_change("skill_root_remove", actor=actor,
                               payload={"root": (res.get("removed") or {}).get("rootPath")})
        return res

    def browse_directories(self, path: str = "", limit: int = 220, mode: str = "project") -> dict:
        return self.hub.browse_directories(path, limit=limit, mode=mode)

    def set_skill_shared(self, skill_id: str, shared: bool, actor: str = "") -> dict:
        res = self.hub.set_skill_shared(skill_id, bool(shared), actor=actor)
        if res.get("ok"):
            self.notify_change("skill_share", actor=actor,
                               payload={"skill": skill_id, "shared": bool(shared)})
        return res

    def set_skills_shared_bulk(self, skill_ids: list[str], shared: bool, actor: str = "") -> dict:
        res = self.hub.set_skills_shared_bulk(skill_ids, bool(shared), actor=actor)
        if res.get("ok"):
            self.notify_change("skill_share_bulk", actor=actor,
                               payload={"count": res.get("updated", 0), "shared": bool(shared)})
        return res

    def list_mcp_errors(
        self,
        shared=None,
        *,
        harness: str = "",
        project_key: str = "",
        q: str = "",
        page: int | None = None,
        page_size: int = 30,
    ) -> dict:
        if page is not None or q or harness or project_key:
            res = self.storage.query_mcp_errors(
                shared=shared, harness=harness, project_key=project_key, q=q, page=page or 1, page_size=page_size
            )
            res["clients"] = self.hub.clients()
            return res
        rows = self.storage.list_mcp_errors(shared=shared)
        return {"ok": True, "items": rows, "total": len(rows), "page": 1, "pageSize": max(1, len(rows)), "pages": 1, "clients": self.hub.clients()}

    def report_mcp_error(self, payload: dict, actor: str = "") -> dict:
        res = self.hub.report_mcp_error(payload or {}, actor=actor)
        if res.get("ok"):
            self.notify_change("mcp_error_report", actor=actor,
                               payload={"id": (res.get("item") or {}).get("id"),
                                        "server": (res.get("item") or {}).get("server")})
        return res

    def set_mcp_error_shared(self, error_id, shared: bool, solution: str = "", actor: str = "") -> dict:
        res = self.hub.set_mcp_error_shared(error_id, bool(shared), solution=solution, actor=actor)
        if res.get("ok"):
            self.notify_change("mcp_error_share", actor=actor,
                               payload={"id": error_id, "shared": bool(shared)})
        return res

    def shared_context(self, project: str = "", harness: str = "") -> dict:
        return self.hub.shared_context(project=project, harness=harness)

    def run_detail(self, run_id) -> dict:
        return self.runner.get_run_detail(run_id)

    def open_run_terminal(self, **kwargs) -> dict:
        return self.runner.open_run_terminal(**kwargs)

    def open_ide_client(self, **kwargs) -> dict:
        return self.runner.open_ide_client(**kwargs)

    def query_runs(self, *, task_id=None, harness: str = "", status: str = "", project: str = "", page: int = 1, page_size: int = 20) -> dict:
        tid = None
        if task_id not in (None, ""):
            try:
                tid = int(task_id)
            except (TypeError, ValueError):
                tid = -1
        return self.storage.query_runs(task_id=tid, harness=harness, status=status, project=project, page=page, page_size=page_size)

    def cancel_run(self, run_id, actor: str = "") -> dict:
        return self.runner.cancel_run(run_id, actor=actor)

    def read_run_log(self, run_id, offset: int = 0, limit: int = 32768) -> dict:
        return self.runner.read_log(run_id, offset=offset, limit=limit)

    def recent_events(self, limit: int = 50) -> dict:
        return {"ok": True, "revision": self.revision, "items": self.storage.recent_events(limit=limit)}

    def query_events(self, *, event_type: str = "", task_id=None, actor: str = "", q: str = "", project: str = "", page: int = 1, page_size: int = 50) -> dict:
        tid = int(task_id) if str(task_id or "").isdigit() else None
        res = self.storage.query_events(event_type=event_type, task_id=tid, actor=actor, q=q, project=project, page=page, page_size=page_size)
        res["revision"] = self.revision
        return res

    def query_agents(self, *, harness: str = "", q: str = "", page: int = 1, page_size: int = 50) -> dict:
        return self.storage.query_agents(harness=harness, q=q, page=page, page_size=page_size)

    def query_task_messages(self, task_id, *, page: int = 1, page_size: int = 50) -> dict:
        try:
            tid = int(task_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "无效的任务 ID"}
        return self.storage.query_task_messages(tid, page=page, page_size=page_size)

    def list_acp_chat_messages(self, chat_id, *, limit: int = 120, before_id: int = 0, offset: int = 0) -> dict:
        try:
            cid = int(chat_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": "无效的对话 ID"}
        items = self.storage.list_chat_messages(cid, limit=limit, before_id=before_id, offset=offset)
        total = self.storage.count_chat_messages(cid)
        return {"ok": True, "chatId": cid, "items": items, "total": total, "limit": limit, "beforeId": before_id, "offset": offset, "hasMore": len(items) >= limit and (items[0].get("id", 0) > 1 if items else False)}

    def storage_stats(self) -> dict:
        return {"ok": True, **self.storage.stats()}

    def summary_locked(self) -> dict:
        now = _now()
        active = [t for t in self.state["tasks"] if t.get("status") == "active"]
        waiting = [t for t in self.state["tasks"] if t.get("status") == "waiting"]
        heat: dict[str, int] = {}
        for t in active:
            for m in t.get("modules") or []:
                heat[m] = heat.get(m, 0) + 1
        return {"defaultProject": self.default_project,
                "workspace": str(self.repo_root),
                "active": len(active), "heat": heat,
                "agents": sorted({t.get("agent") for t in active}),
                "locked": sum(1 for t in active if t.get("mode") == "exclusive"),
                "waiting": len(waiting),
                "conflicts": len(self._pairwise_conflicts(active, waiting)),
                "stale": sum(1 for t in active
                             if now - float(t.get("beat_at") or now) > STALE_AFTER),
                "notices": self.active_notices()}

    def brief(self, project: str = "") -> dict:
        """一眼看板（ps 口径）：一行一个任务，**不带 scope 明细**。

        为什么单独一个视图：`board()` 面向页面（要路径、留言、模块热度），任务多时
        序列化会到几十上百 KB；而 agent 盯进度只需要「谁、在干什么、还剩多久、有没有锁」。
        这个口径 ~60 字符/任务，20 个任务也才 1–2KB，慢网/超时场景用它。
        纯读：`_reap_locked` 只改内存态，不落盘（不在只读视图里写别人的状态）。
        """
        project_key = str(project or "")

        def visible(t: dict) -> bool:
            return not project_key or str(t.get("project") or self.default_project) == project_key

        with self.lock:
            if self._reap_locked():
                self._save(event_type="reap", actor="board", payload={"autoHealed": True})
            now = _now()
            active = sorted([t for t in self.state["tasks"]
                             if t.get("status") == "active" and visible(t)],
                            key=lambda t: t["id"])
            waiting = self._queue_sort([t for t in self.state["tasks"]
                                        if t.get("status") == "waiting" and visible(t)])

            def row(t):
                return {"id": t["id"], "agent": t.get("agent") or "",
                        "title": (t.get("title") or "")[:40],
                        "kind": t.get("kind") or "dev",
                        "mode": t.get("mode") or "advisory",
                        "priority": int(t.get("priority") or DEFAULT_PRIORITY),
                        "project": str(t.get("project") or self.default_project),
                        "remainingMin": _mins(float(t.get("expires_at") or 0) - now),
                        "stale": now - float(t.get("beat_at") or now) > STALE_AFTER,
                        "msgs": len(t.get("messages") or [])}

            rows = [row(t) for t in active]
            return {
                "ok": True, "asOf": _iso(now), "brief": True,
                "counts": {"active": len(rows),
                           "locked": sum(1 for r in rows if r["mode"] == "exclusive"),
                           "waiting": len(waiting),
                           "stale": sum(1 for r in rows if r["stale"]),
                           "conflicts": len(self._pairwise_conflicts(active, waiting))},
                "tasks": rows,
                "queue": [dict(row(t), position=self._queue_pos_locked(t)) for t in waiting],
                "notices": self.active_notices(project=project_key),
            }

    def locks(self, project: str = "") -> dict:
        """独占锁与排队全景：谁持有、等多久、后面排了谁。"""
        project_key = str(project or "")

        def visible(t: dict) -> bool:
            return not project_key or str(t.get("project") or self.default_project) == project_key

        with self.lock:
            if self._reap_locked():
                self._save(event_type="reap", actor="board", payload={"autoHealed": True})
            now = _now()
            holders = [t for t in self.state["tasks"]
                       if t.get("status") == "active" and t.get("mode") == "exclusive" and visible(t)]
            waiting = self._queue_sort([t for t in self.state["tasks"]
                                        if t.get("status") == "waiting" and visible(t)])
            visible_ids = {t["id"] for t in holders + waiting}
            return {
                "ok": True, "asOf": _iso(now),
                "locks": [{"id": t["id"], "agent": t.get("agent"), "title": t.get("title"),
                           "priority": t.get("priority"), "project": t.get("project") or self.default_project,
                           "scope": [display_path(p) for p in (t.get("scope") or [])[:8]],
                           "scopeCount": len(t.get("scope") or []),
                           "remainingMin": _mins(float(t.get("expires_at") or 0) - now),
                           "pid": t.get("pid"), "host": t.get("host", "")}
                          for t in holders],
                "queue": [{"id": t["id"], "agent": t.get("agent"), "title": t.get("title"),
                           "priority": t.get("priority"), "position": self._queue_pos_locked(t),
                           "waitingMin": _mins(now - float(t.get("created_at") or now)),
                           "blockers": [{"id": h["id"], "agent": h.get("agent"),
                                         "remainingMin": _mins(
                                             float(h.get("expires_at") or 0) - now)}
                                        for h in self._exclusive_holders_locked(
                                            t.get("scope") or [], exclude=t["id"])
                                        if h["id"] in visible_ids]}
                          for t in waiting],
            }

    def summary(self) -> dict:
        with self.lock:
            if self._reap_locked():
                self._save(event_type="reap", actor="board", payload={"autoHealed": True})
            return {"ok": True, "asOf": _iso(_now()), **self.summary_locked()}

    def metrics(self, limit: int = 300) -> dict:
        if _telemetry is None:
            return {"ok": True, "eventsAnalyzed": 0, "board": {}, "topIssues": [], "recommendations": []}
        return _telemetry.summarize_metrics(limit=limit, subsystem="board")


def _claimed(rel: str, claimed: set) -> bool:
    """dirty 文件是否已被某个在册任务声明过（按前缀算，目录声明也认）。"""
    for c in claimed:
        if rel == c or rel.startswith(c + "/"):
            return True
    return False


_BOARD: Board | None = None
_BOARD_LOCK = threading.Lock()


def get_board() -> Board:
    global _BOARD
    with _BOARD_LOCK:
        if _BOARD is None:
            _BOARD = Board(
                default_project=(
                    os.environ.get("ALLHARNESS_DEFAULT_PROJECT") or os.environ.get("SCOPEBATON_DEFAULT_PROJECT")
                    or os.environ.get("FLOWOPS_DEFAULT_PROJECT")
                    or ""
                ),
                gateway_url=(
                    os.environ.get("ALLHARNESS_URL") or os.environ.get("SCOPEBATON_URL")
                    or os.environ.get("FLOWOPS_MAINT_URL")
                    or "http://127.0.0.1:8787"
                ).rstrip("/"),
            )
        return _BOARD
