"""任务板（Agent Board）：网关挂载的跨客户端共享看板（先声明再动手，与部署队列互补）。

设计约束：
1. 两档占用：`advisory`（冲突分级提示不硬拦）与 `exclusive`（真锁排队、高优优先、压制重叠建议任务）。
2. 零死锁三层兜底：本机进程存活秒级探测、分钟级 `beat` 租约到期释放、等待环检测按低优/更年轻撤销排队。
3. 原子获取：一次申请要么全拿到要么整单排队，杜绝半占死锁；身份仅用于展示归并，冲突保守分级（file=block, dir/dep=warn, module=info）。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from .harness import HarnessRunner
from .chat_runtime import AcpChatManager, DEFAULT_CONTEXT_BUDGET
from .client_family import client_family
from . import env_compat, git_evidence
from .hub import GatewayHub
from .storage import SQLiteStore
from .store_chat import BoardChatMixin
from . import store_topology
from .store_helpers import (
    ADJ,
    ANI,
    DEFAULT_PROJECT,
    HOST,
    MAX_SCOPE,
    ROOT,
    _DEPS,
    _EXT_SEP,
    _PROJECT_SAFE,
    _dir_of,
    _epoch_seconds,
    _iso,
    _lock_overlap,
    _mins,
    _module_of,
    _now,
    _overlap,
    _pick,
    auto_name,
    display_path,
    norm_project,
    norm_scope,
    path_project,
    pid_alive,
    project_label,
    scoped_paths,
)
from .stream_bus import StreamBus
from . import auto_heal, conflict_engine, liveness, worktree_policy

STATE_DIR = ROOT / "var" / "board"
STATE_FILE = STATE_DIR / "board.json"
BOARD_LOG = STATE_DIR / "board.log"

# 不同工种的心智时长不同：评审 25 分钟、研究 2 小时、改代码 1 小时、长任务 4 小时。
DEFAULT_TTL = {"dev": 60, "review": 25, "data": 90, "research": 120, "ops": 45, "long_running": 240}
MIN_TTL, MAX_TTL = 5, 480
STALE_AFTER = 600          # 10 分钟没心跳：还有租约，但先标「可能掉线」并检查是否已干净可自动收敛
KEEP_TASKS = 400
KEEP_MSG = 40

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


class Board(BoardChatMixin):
    """任务板本体。一个进程一个实例（网关里就是那个常驻进程）。"""

    def __init__(self, state_dir=None, *, repo_root=None, default_project=None, gateway_url=None, auto_watch: bool = False, reconcile_orphans: bool = True):
        self.dir = Path(state_dir) if state_dir else STATE_DIR
        self.repo_root = Path(repo_root or ROOT).expanduser().resolve()
        candidate = default_project or env_compat.env_str("ALLHARNESS_DEFAULT_PROJECT", "FLOWOPS_DEFAULT_PROJECT", default="") or self.repo_root.name
        self.default_project = norm_project(candidate) or "default"
        self.gateway_url = str(gateway_url or "").rstrip("/")
        self.state_file = self.dir / "board.json"
        self.log_path = self.dir / "board.log"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._rev_cond = threading.Condition()
        self._reap_watcher = None
        self.stream_bus = StreamBus(on_publish=self._notify_revision)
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
        from .chat_chain_engine import ChatChainManager
        self.chains = ChatChainManager(self)
        if reconcile_orphans:
            self.storage.mark_orphaned_runs_interrupted(pid_alive)
            self.storage.mark_orphaned_chats_interrupted()
            self.chains.rehydrate_on_boot()
        if auto_watch:
            self.start_watcher()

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

    def wait_activity(self, since_rev: int, since_stream_seq: int = 0, timeout: float = 15.0) -> tuple[int, int, list[dict]]:
        """Wait for either a board revision bump or new StreamBus events with zero polling."""
        deadline = time.monotonic() + max(0.05, float(timeout or 15.0))
        while True:
            latest_seq, items = self.stream_bus.since(since_stream_seq, limit=200)
            if self.revision > since_rev or items:
                return self.revision, latest_seq, items
            rem = deadline - time.monotonic()
            if rem <= 0:
                return self.revision, latest_seq, []
            with self._rev_cond:
                latest_seq, items = self.stream_bus.since(since_stream_seq, limit=200)
                if self.revision > since_rev or items:
                    return self.revision, latest_seq, items
                self._rev_cond.wait(timeout=min(rem, 0.25 if self.stream_bus._pending else rem))

    def start_watcher(self, interval_sec: float | None = None) -> None:
        if self._reap_watcher is None:
            self._reap_watcher = auto_heal.BoardReapWatcher(
                self, interval_sec=interval_sec, stale_after=STALE_AFTER, host=HOST, pid_alive_fn=pid_alive
            )
        self._reap_watcher.start()

    def stop_watcher(self, timeout: float = 2.0) -> None:
        if self._reap_watcher is not None:
            self._reap_watcher.stop(timeout=timeout)

    def watcher_stats(self) -> dict:
        if self._reap_watcher is not None:
            return self._reap_watcher.stats()
        wt_heal = auto_heal.get_worktree_heal_summary(self)
        return {"running": False, "orphanWorktreeCount": int(wt_heal.get("orphanCount", 0) or 0), "worktreeHeal": wt_heal}

    def close_db(self) -> None:
        if getattr(self, "chains", None) is not None:
            self.chains.shutdown()
        self.stop_watcher(timeout=1.0)
        try:
            from . import mcp_audit
            key = str(Path(self.dir).resolve())
            with mcp_audit._STORES_LOCK:
                aud = mcp_audit._STORES.pop(key, None)
            if aud is not None:
                aud.close()
        except Exception:
            pass
        try:
            from . import usage_telemetry
            for k in {str(Path(self.dir).resolve()), str(Path(self.storage.db_path).parent.resolve())}:
                with usage_telemetry._STORES_LOCK:
                    ust = usage_telemetry._STORES.pop(k, None)
                if ust is not None:
                    ust.close()
        except Exception:
            pass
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
        self.storage.sync_state(
            self.state,
            rev,
            dirty_task_id=task_id,
            fast_dirty=True,
            event={"type": event_type, "task_id": task_id, "actor": actor, "payload": payload},
        )
        self._notify_revision()
        if self._reap_watcher is not None and event_type != "reap":
            self._reap_watcher.poke()

    def log(self, msg: str) -> None:
        try:
            with open(self.log_path, "a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
        except OSError:
            pass

    def _task_or_agent_harness(self, task=None, task_id=None, agent: str = "", client=None) -> str:
        t = task or (self._find(task_id) if task_id not in (None, "") else None) or {}
        tc = t.get("client") if isinstance(t.get("client"), dict) else {}
        cc = client if isinstance(client, dict) else {}
        ag_key = str(agent or t.get("agent") or "")
        ag_rec = (self.state.get("agents") or {}).get(ag_key) or {}
        for cand in (
            t.get("activeHarness"), t.get("active_harness"), tc.get("harness"),
            cc.get("harness"), ag_rec.get("harness"),
            self._actor_identity_meta(ag_key).get("actorHarness"),
        ):
            val = str(cand or "").strip()
            if val and val.lower() != "unknown":
                return val[:60]
        return ""

    def _emit(self, event: str, **fields) -> None:
        """只在正式任务板目录（或显式重定向 EVENTS_FILE 测试时）写入遥测，避免自测污染生产 events.jsonl。"""
        if _telemetry is None:
            return
        prod_ev = getattr(_telemetry, "_DEFAULT_EVENTS_FILE", None)
        if self.dir != STATE_DIR and prod_ev is not None and _telemetry.EVENTS_FILE == prod_ev:
            return
        client = fields.pop("client", None)
        task = fields.pop("task", None)
        if not str(fields.get("harness") or "").strip():
            har = self._task_or_agent_harness(task=task, task_id=fields.get("task_id"), agent=str(fields.get("agent") or ""), client=client)
            if har:
                fields["harness"] = har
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
        task_harness = str((task or {}).get("activeHarness") or (task or {}).get("active_harness") or task_client.get("harness") or "").strip().lower()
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
        """报到（名字优先级：显式参数/ALLHARNESS_AGENT_NAME > 会话复用 > 自动生成），返回同板其它 agent。"""
        ident = self._detect(harness)
        client = dict(client or {})
        for key in ("harness", "label", "model", "confidence", "instance", "evidence",
                    "modelSource", "modelEvidence", "modelConfidence", "modelUpdatedAt"):
            if client.get(key):
                ident[key] = client[key]
        harness_name = (ident.get("harness") or "unknown").strip().lower()
        # 未知客户端用自报 label 作身份，防止不同 agent 撞在同一个 unknown:nosession key 上
        label_hint = str(client.get("label") or "").strip()
        if harness_name in ("", "unknown") and label_hint and label_hint.lower() not in (
                "未知客户端", "unknown"):
            slug = re.sub(r"[^a-z0-9_-]+", "-", label_hint.lower()).strip("-")[:24]
            if slug:
                harness_name = slug
                ident["label"] = label_hint[:40]
        key = f"{harness_name}:{ident.get('instance') or 'nosession'}"
        explicit = (agent or env_compat.env_str("ALLHARNESS_AGENT_NAME", "FLOWOPS_AGENT_NAME", default="")).strip()[:40]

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
    def _reap_locked(self, *, probe_snapshot=None, allow_sync_probe: bool = True) -> int:
        return auto_heal.reap_tasks(
            self, STALE_AFTER, HOST, pid_alive,
            probe_snapshot=probe_snapshot, allow_sync_probe=allow_sync_probe,
        )

    def reap(self, *, force_probe: bool = True) -> dict:
        snapshot = auto_heal.collect_probe_snapshot(self, force=force_probe, stale_after=STALE_AFTER)
        with self.lock:
            n = self._reap_locked(probe_snapshot=snapshot, allow_sync_probe=False)
            if n:
                self._save(event_type="reap", actor="board", payload={"expired": n})
            return {"expired": n, "watcher": self.watcher_stats()}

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

    def _file_blockers_locked(self, scope, exclude=None, exclude_agent: str = "", worktree: str = "") -> list[dict]:
        """同文件/父目录级阻塞者：包括独占锁，以及同工作区其它 agent 正在写同一文件的建议性任务。"""
        out = []
        for t in self.state["tasks"]:
            if t.get("status") != "active":
                continue
            if exclude is not None and t.get("id") == exclude:
                continue
            is_excl = t.get("mode") == "exclusive"
            if not is_excl:
                if t.get("intent") == "read" or (exclude_agent and t.get("agent") == exclude_agent):
                    continue
                if conflict_engine.tasks_physically_isolated(worktree, t.get("worktree", ""), self.repo_root):
                    continue
            if _lock_overlap(scope, t.get("scope") or []):
                out.append(t)
        return out

    def _reap_stale_clean_locked(self, blockers: list[dict]) -> int:
        return auto_heal.reap_stale_clean_blockers(self, blockers, STALE_AFTER)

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
                             f"{int(float(t.get('ttl') or 60))} 分钟，忙不完请及时续租心跳，"
                             f"收工 allharness {done_cmd} {t['id']}）")
            granted.append(t["id"])
            self.log(f"grant#{t['id']} agent={t.get('agent')} mode={t.get('mode')} prio={t.get('priority')}")
            self._emit("grant", agent=t.get("agent"), task_id=t["id"], outcome="ok")
        return granted

    def _break_cycles_locked(self) -> list[dict]:
        """等待环检测：按优先级低→更年轻撤销排队请求（不动已持有的锁）。"""
        waiters = [t for t in self.state["tasks"] if t.get("status") == "waiting"]
        if len(waiters) < 2:
            return []
        by_id = {t["id"]: t for t in self.state["tasks"]}
        # 边：waiter -> 持有它要的锁的那个 agent 名下的其它 waiter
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
                                     f"手上的任务不受影响，完成后重新 allharness lock 即可")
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
        """申请独占锁（拿不到就排队，不半占；decision: granted|queued|existing|preempted|denied）。"""
        title = (title or "").strip()[:160]
        if not title:
            return {"ok": False, "error": "title 必填：一句话说明你要锁这些文件做什么"}
        agent = (agent or "agent").strip()[:40] or "agent"
        project = norm_project(project) or self.default_project
        scope = scoped_paths(scope, project, repo_root=self.repo_root, default_project=self.default_project)
        if not scope:
            return {"ok": False, "error": "独占锁必须给 scope：锁哪个文件/目录",
                    "hint": "allharness lock --title \"...\" --scope <文件或目录>"}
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
                                       f"请通过 task_heartbeat 续租 #{t['id']}"}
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
                                         f"请先停手；需要继续就重新 allharness lock")
                    self.log(f"preempt by agent={agent} prio={prio} holders="
                             f"{[h['id'] for h in holders]}")
                    self._emit("acquire", agent=agent, outcome="ok", reason="抢占成功", client=client)
                    holders = []
                else:
                    self._emit("acquire", agent=agent, outcome="blocked", reason="优先级不足抢占", client=client)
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
                    "lane": (lane or "")[:60], "worktree": (worktree or "")[:512],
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
                           reason="同文件已被占用，有序排队", scope_count=len(scope), task=task, client=client)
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
                "lane": (lane or "")[:60], "worktree": (worktree or "")[:512],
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
                                 f"请先停手；要动就 allharness lock 排队")
            self._save(event_type="lock_acquired", task_id=tid, actor=agent, payload={"priority": prio, "scopeCount": len(scope)})
            self.log(f"lock#{tid} agent={agent} prio={prio} scope={len(scope)} pid={pid}")
            return {"ok": True, "decision": "granted", "agent": agent,
                    "task": self._view(task), "blockers": [], "conflicts": [],
                    "blast": self._blast_locked(scope),
                    **({"notices": notices} if (notices := self.active_notices(project=project)) else {}),
                    "message": "已上独占锁：同 scope 的其它 agent 会排队等它释放"}

    def wait(self, task_id, timeout: float = 30.0) -> dict:
        """阻塞等到锁到手 / 被撤销 / 超时。给 `allharness lock --wait` 用。"""
        deadline = time.time() + max(0.0, min(float(timeout or 0), LONG_POLL_CAP))
        last = None
        while True:
            with self.lock:
                self._reap_locked()
                seen_rev = self.revision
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
            rem_wait = deadline - time.time()
            if rem_wait <= 0:
                payload["message"] = (f"等待超时（{int(timeout)}s），仍在第 {pos} 位；"
                                      f"用 allharness wait {task_id} 继续等")
                payload["timeout"] = True
                return payload
            with self._rev_cond:
                if self.revision == seen_rev:
                    self._rev_cond.wait(timeout=min(0.6, max(0.01, rem_wait)))

    # ---------------------------------------------------------- 冲突 ----
    @staticmethod
    def _severity(kind: str, mine: str, theirs: str) -> str:
        """kind: file|dir|module|dep；mine/theirs: edit|read。"""
        if mine == "read" or theirs == "read":
            return "info"           # 读写不互斥：只提示「同一块有人在看」
        return {"file": "block", "dir": "warn", "dep": "warn", "module": "info"}.get(kind, "info")

    def _conflicts_locked(self, scope, agent: str, intent: str = "edit",
                          exclude: int | None = None, worktree: str = "") -> tuple[str, list[dict]]:
        mine_mods = {_module_of(p) for p in scope}
        mine_mods.discard("")
        items: list[dict] = []
        worst = "none"
        for t in self.state["tasks"]:
            if t.get("status") != "active" or t.get("agent") == agent or t.get("id") == exclude:
                continue
            theirs = t.get("scope") or []
            hits = _overlap(scope, theirs, repo_root=self.repo_root)
            lock_hits = _lock_overlap(scope, theirs)
            if lock_hits and t.get("mode") == "exclusive":
                paths = [p for p, _k in lock_hits][:6]
                worst = "block"
                items.append({
                    "task": t["id"], "agent": t.get("agent", ""),
                    "title": t.get("title", ""), "level": "block", "kind": "lock",
                    "isolated": False, "relation": "exclusive_lock",
                    "paths": paths, "modules": sorted({_module_of(p) for p in paths} - {""}),
                    "remainingMin": _mins(float(t.get("expires_at") or 0) - _now()),
                    "intent": t.get("intent") or "edit",
                    "reason": f"#{t['id']} 持有独占锁（P{t.get('priority')}），同 scope 需排队",
                    "suggestion": "allharness lock --title \"...\" --scope ... 排队；对方释放或掉线后自动把锁交给你",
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
                kind, paths = ("file", files[:6]) if files else ("dir", dirs[:6])
            elif common:
                kind, paths = "module", sorted(common)
            else:
                i_up = sorted(m for m in mine_mods if any(m in _DEPS.get(tm, []) for tm in their_mods))
                their_up = sorted(m for m in their_mods if any(m in _DEPS.get(tm, []) for tm in mine_mods))
                if i_up or their_up:
                    kind, paths = "dep", (i_up or their_up)
            if not kind:
                continue
            isolated = conflict_engine.tasks_physically_isolated(worktree, t.get("worktree", ""), self.repo_root)
            level = "info" if isolated else self._severity(kind, intent, t.get("intent") or "edit")
            worst = max(worst, level, key=lambda v: LEVEL_ORDER.get(v, 0))
            remain = _mins(float(t.get("expires_at") or 0) - _now())
            if isolated:
                reason = "不同 Worktree 物理隔离中；合入主仓前将由冲突雷达预检"
                suggestion = "独立 Worktree 互不踩踏，收工后通过 worktree_integrate 预检合并"
            elif kind == "file":
                reason = "同一个文件，两边都在写"
                suggestion = "等他 done/drop，或改用独立 Worktree 隔离后再合"
            elif kind == "dir":
                reason = "同一目录下同时改，改同一个文件只是时间问题"
                suggestion = "把 scope 收窄到各自负责的文件；超过 3 并发将自动隔离 Worktree"
            elif kind == "dep":
                reason = "你动的模块是他的上游：他的构建/回归会吃到你的半成品"
                suggestion = "先做完再让他打包，或让他带 --scope 精确发布避开你的改动"
            else:
                reason = "同一模块不同目录，接口/装配面可能相互影响"
                suggestion = "改到公共 DTO / 配置时先在任务留言说一声（allharness comment）"
            items.append({
                "task": t["id"], "agent": t.get("agent", ""),
                "title": t.get("title", ""), "level": level, "kind": kind,
                "isolated": isolated, "relation": "merge_watch" if isolated else "live_collision",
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
        建议性任务不能用 --force 越过它，只能排队（--wait / allharness lock）或协商。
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
            blockers = self._file_blockers_locked(scope, exclude_agent=agent, worktree=worktree) if intent == "edit" else []
            if blockers and self._reap_stale_clean_locked(blockers):
                self._save(event_type="reap", actor="board")
            level, conflicts = self._conflicts_locked(scope, agent, intent, worktree=worktree)
            blast = self._blast_locked(scope)
            isolation_advice = None
            if intent == "edit" and not worktree and scope:
                from . import worktree_auto
                target_root = worktree_auto.resolve_repo_root(self, project=project)
                proj_active = worktree_auto.filter_tasks_for_project(
                    [t for t in self.state["tasks"] if t.get("status") in ("active", "waiting")],
                    project,
                    self.default_project,
                    roots_map=worktree_auto.all_project_roots(self),
                )
                isolation_advice = worktree_policy.decide_isolation(
                    repo_root=target_root,
                    task={"agent": agent, "scope": scope},
                    active_tasks=proj_active,
                    rel_path=(scope[0] if len(scope) == 1 else ""),
                    purpose="claim",
                    state_dir=self.dir,
                )
            locked = [c for c in conflicts if c.get("kind") == "lock"]
            blocking = [c for c in conflicts if c["level"] == "block"]
            if (locked or (level == "block" and not force)) and wait and scope:
                now = _now()
                holders = self._file_blockers_locked(scope, exclude_agent=agent, worktree=worktree)
                if holders:
                    tid = self.state["next_task"]
                    self.state["next_task"] = tid + 1
                    task = {
                        "id": tid, "agent": agent, "title": title, "scope": scope,
                        "intent": intent, "kind": kind, "status": "waiting",
                        "mode": "advisory", "priority": prio, "project": project,
                        "modules": modules, "lane": (lane or "")[:60],
                        "worktree": (worktree or "")[:512], "note": (note or "")[:400],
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
                               reason="同文件冲突自动排队", scope_count=len(scope), task=task, client=client)
                    return {"ok": True, "decision": "queued", "agent": agent,
                            "task": self._view(task), "position": pos,
                            "blockers": blk_views, "conflicts": conflicts, "blast": blast,
                            "deadlockBroken": broken,
                            **({"notices": notices} if (notices := self.active_notices(project=project)) else {}),
                            "message": f"同文件有冲突，已排在第 {pos} 位等待自动交接"}
            if locked:
                who = "、".join(f"#{c['task']} {c['agent']}" for c in locked[:3])
                self._emit("claim", agent=agent, outcome="blocked", reason="独占锁阻塞",
                           scope_count=len(scope), client=client)
                return {"ok": False, "decision": "locked", "agent": agent,
                        "level": "block", "conflicts": conflicts, "blast": blast,
                        "message": f"{who} 持有独占锁，建议性认领不生效",
                        "hint": ("加上 `--wait 600` 自动排队，或 `allharness lock --title \"...\" --scope ...` 排队；"
                                 "独占锁不能被 --force 越过")}
            if level == "block" and not force:
                who = "、".join(f"#{c['task']} {c['agent']}" for c in blocking[:3])
                self._emit("claim", agent=agent, outcome="blocked", reason="同文件写冲突",
                           scope_count=len(scope), client=client)
                return {"ok": False, "decision": "blocked", "agent": agent,
                        "level": level, "conflicts": conflicts, "blast": blast,
                        **({"isolationAdvice": isolation_advice} if isolation_advice else {}),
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
                "worktree": (worktree or "")[:512], "note": (note or "")[:400],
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
                       scope_count=len(scope), task=task, client=client)
            extra_fork = {}
            if isolation_advice:
                extra_fork["isolationAdvice"] = isolation_advice
                if isolation_advice.get("mode") == "worktree":
                    extra_fork["canForkWorktree"] = True
                    extra_fork["forkHint"] = "建议分叉独立 Git Worktree 隔离开发（allharness claim 默认自动隔离）"
            return {"ok": True, "decision": "forced" if (force and level == "block") else "claimed",
                    "agent": agent, "level": level, "conflicts": conflicts, "blast": blast,
                    "task": self._view(task),
                    **extra_fork,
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
            急活用 allharness lock --preempt。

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
                                                  f"续租请用 task_heartbeat #{task_id}"}
                beat = float(t.get("beat_at") or t.get("updated_at") or now)
                stale_min = _mins(now - beat)
                if now - beat <= STALE_AFTER:
                    what = (f"租约还剩 {_mins(float(t.get('expires_at') or 0) - now)}′"
                            if status == "active" else "排队请求仍有效")
                    return {"ok": False,
                            "error": f"任务 #{task_id} 仍在 {owner} 手里"
                                     f"（{what}，心跳正常），不能接管",
                            "hint": "allharness comment 协商；真掉线的话租约到期会自动释放并自动交接队首"}
                if not force:
                    return {"ok": False,
                            "error": f"任务 #{task_id} 心跳已 {stale_min}′ 未动"
                                     f"（可能掉线），确认接管请加 --force",
                            "hint": f"allharness take {task_id} --force"}
                t["status"] = "revoked"
                t["result"] = "taken_over"
                t["closed_at"] = now
                t["updated_at"] = now
                t["note"] = ((t.get("note") or "")
                             + f" [超时无心跳，被 {agent} 接管]")[:400]
                self._say_locked(
                    t, "board",
                    f"任务 #{t['id']} 心跳超时 {stale_min}′，已由 {agent} 接管；"
                    "若你还在做，请重新 allharness claim 并在 note 里说明分工")
                self._save(event_type="takeover_revoke", task_id=t["id"], actor=agent, payload={"previousOwner": owner, "staleMin": stale_min, "targetHarness": target_harness})
                self.log(f"take-revoke#{t['id']} agent={owner} staleMin={stale_min}")
            elif status == "done":
                return {"ok": False, "error": f"任务 #{task_id} 已完成；"
                                              "要返工请 allharness claim 新任务（--parent 可挂它）"}
        from . import worktree_auto
        wt_val, wt_warn = worktree_auto.sanitize_takeover_worktree(
            self, src.get("worktree"), project=src.get("project") or self.default_project,
        )
        src["worktree"] = wt_val
        note_txt = (note or "").strip() or (src.get("note") or "")
        if wt_warn:
            note_txt = f"{note_txt} | {wt_warn}".strip(" |")[:400]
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

    def beat(self, task_id, agent: str = "", ttl_min=None, *, phase: str = "", activity: str = "", files=None, progress=None) -> dict:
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
            if phase or activity or files is not None or progress is not None:
                liveness.record_heartbeat_meta(self, t["id"], phase=phase, activity=activity, files=files, progress=progress, now=now)
            self._save(event_type="beat", task_id=t["id"], actor=agent or t.get("agent") or "")
            return {"ok": True, "task": self._view(t), "message": "已续租"}

    def close(self, task_id, agent: str = "", result: str = "done", note: str = "", force: bool = False) -> dict:
        result = result if result in ("done", "abandoned") else "done"
        if not force and result == "done":
            from . import agent_mesh
            if (guard := agent_mesh.check_close_guard(self.storage, int(task_id))):
                return guard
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
            try:
                from . import mcp_fs
                mcp_fs.clear_task_workspace_mode(self, int(t["id"]))
            except Exception:
                pass
            return {"ok": True, "task": self._view(t), "granted": granted,
                    "message": f"任务 #{t['id']} 已 {result}"
                               + (f"；锁已交给 #{granted[0]}" if granted else "")}

    def complete_by_deploy(self, round_id, participants: list[dict], *, only_clean: bool = False, reason_prefix: str = "") -> int:
        return auto_heal.complete_by_deploy(
            self, round_id, participants, only_clean=only_clean, reason_prefix=reason_prefix
        )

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
                try:
                    from . import mcp_fs
                    for cid in ids:
                        mcp_fs.clear_task_workspace_mode(self, int(cid))
                except Exception:
                    pass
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
                        "hint": f"返工请 allharness claim 新任务（--parent {task_id}）"}
            t["assignee"] = assignee
            t["updated_at"] = _now()
            text = (note or "").strip()[:240]
            ask = f"请用 allharness take {t['id']} 接管续干（scope/验收/留言随带）" if handoff else "请接手/关注此任务"
            instruction = f"@{assignee} {ask}" + (f"：{text}" if text else "")
            msg = self._say_locked(t, actor, instruction, to=assignee)
            self._save(event_type="assign", task_id=t["id"], actor=actor, payload={"assignee": assignee, "status": status})
            self.log(f"assign#{t['id']} {actor}->{assignee} status={status}")
            self._emit("assign", agent=actor, task_id=t["id"], outcome="ok", reason=f"to {assignee}")
            out = {"ok": True, "message": msg, "task": self._view(t),
                   "text": f"已指派给 {assignee}，对方 inbox 可见"
                           + (f"；对方需 allharness take {t['id']} 接管" if handoff else "")}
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
            "scope": [display_path(p)[:120] for p in scope[:8]], "fullScope": [display_path(p)[:240] for p in scope], "scopeCount": len(scope),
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
            "longRunning": auto_heal.is_long_running_task(t),
        }

    def _pairwise_conflicts(self, tasks, waiting=()) -> list[dict]:
        """看板上两两冲突（区分主仓实时冲突与已隔离 Worktree 合入关注）。"""
        policy = worktree_policy.load_worktree_policy(self.repo_root)
        return conflict_engine.compute_pairwise_conflicts(
            tasks,
            repo_root=self.repo_root,
            dir_threshold=int(policy.get("dirConcurrencyThreshold") or 3),
        )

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
            live_run_ids = auto_heal.active_run_task_ids(self)
            active = [t for t in self.state["tasks"]
                      if (t.get("status") == "active" or int(t.get("id") or 0) in live_run_ids) and visible(t)]
            active_ids = {t["id"] for t in active}
            waiting = self._queue_sort([t for t in self.state["tasks"]
                                        if t.get("status") == "waiting" and t["id"] not in active_ids and visible(t)])
            recent = [t for t in self.state["tasks"]
                      if t["id"] not in active_ids and t.get("status") != "waiting" and visible(t)][-12:]
            visible_ids = {t["id"] for t in active + waiting}
            heat: dict[str, list[str]] = {}
            for t in active:
                for m in t.get("modules") or []:
                    heat.setdefault(m, [])
                    if t.get("agent") not in heat[m]:
                        heat[m].append(t.get("agent"))
            views = {t["id"]: self._view(t, now) for t in active}
            for t in active:
                if int(t.get("id") or 0) in live_run_ids:
                    views[t["id"]]["hasLiveRun"] = True
                    views[t["id"]]["longRunning"] = True
                    views[t["id"]]["stale"] = False
            liveness.attach_to_task_views(self, views)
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
            conflicts = self._pairwise_conflicts(active, waiting)
            policy = worktree_policy.load_worktree_policy(self.repo_root)
            conflict_clusters = conflict_engine.build_conflict_clusters(
                active,
                conflicts,
                repo_root=self.repo_root,
                dir_threshold=int(policy.get("dirConcurrencyThreshold") or 3),
                hotspots=list(policy.get("hotspots") or ()),
            )
            return {
                "ok": True, "asOf": _iso(now),
                "counts": {"active": len(active),
                           "agents": len({t.get("agent") for t in active}),
                           "locked": sum(1 for t in active if t.get("mode") == "exclusive"),
                           "waiting": len(waiting),
                           "longRunning": sum(1 for t in active if auto_heal.is_long_running_task(t, live_run_ids)),
                           "stale": sum(1 for v in views.values() if v.get("stale")),
                           "liveConflicts": sum(1 for c in conflicts if not c.get("isolated")),
                           "mergeWatch": sum(1 for c in conflicts if c.get("isolated")),
                           "liveConflictClusters": sum(1 for cl in conflict_clusters if cl.get("relation") != "merge_watch"),
                           "conflictClusters": len(conflict_clusters)},
                "tasks": [views[t["id"]] for t in sorted(active, key=lambda x: (0 if int(x.get("id") or 0) in live_run_ids else 1, x["id"]))],
                "queue": queue,
                "recent": [self._view(t, now) for t in recent],
                "conflicts": conflicts,
                "conflictClusters": conflict_clusters,
                "heat": heat,
                "notices": self.active_notices(project=project_key),
            }

    def cockpit(self) -> dict:
        return store_topology.build_cockpit_snapshot(self, self.board(), _iso)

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
        liveness.attach_to_task_views(self, res.get("items"))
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
        liveness.attach_to_task_views(self, [view], detailed=True)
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
        policy_check=None,
    ) -> dict:
        res = self.hub.set_project_skill_shared(
            skill_id,
            shared=bool(shared),
            project_key=project_key,
            rel_path=rel_path,
            allowed_projects=allowed_projects,
            actor=actor,
            refresh_if_missing=refresh_if_missing,
            policy_check=policy_check,
        )
        if res.get("ok"):
            self.notify_change(
                "skill_share",
                actor=actor,
                payload={"skill": (res.get("skill") or {}).get("id") or skill_id, "shared": bool(shared), "project": res.get("projectKey", "")},
            )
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

    def shared_context(self, project: str = "", harness: str = "", **kwargs) -> dict:
        try:
            return self.hub.shared_context(project=project, harness=harness, **kwargs)
        except TypeError:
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
        """一眼看板（ps 口径）：一行一个任务，不带 scope 明细，供慢网或高频轮询轻量读取。"""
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

    def metrics(self, limit: int = 500) -> dict:
        if _telemetry is None:
            return {"ok": True, "eventsAnalyzed": 0, "heartbeatEventsSkipped": 0, "deploy": {}, "board": {}, "gate": {}, "topIssues": [], "recommendations": []}
        return _telemetry.summarize_metrics(limit=limit, subsystem="")


def _claimed(rel: str, claimed: set) -> bool:
    """dirty 文件是否已被某个在册任务声明过（按前缀算，目录声明也认）。"""
    for c in claimed:
        if rel == c or rel.startswith(c + "/"):
            return True
    return False


_BOARD: Board | None = None
_BOARD_LOCK = threading.Lock()


def get_board() -> Board:
    from . import env_compat
    global _BOARD
    with _BOARD_LOCK:
        if _BOARD is None:
            _BOARD = Board(
                default_project=env_compat.env_str(
                    "ALLHARNESS_DEFAULT_PROJECT",
                    "SCOPEBATON_DEFAULT_PROJECT",
                    "FLOW" + "OPS_DEFAULT_PROJECT",
                    default="",
                ),
                gateway_url=env_compat.env_str(
                    "ALLHARNESS_URL",
                    "SCOPEBATON_URL",
                    "FLOW" + "OPS_MAINT_URL",
                    default=env_compat.DEFAULT_STANDALONE_URL,
                ).rstrip("/"),
            )
        return _BOARD
