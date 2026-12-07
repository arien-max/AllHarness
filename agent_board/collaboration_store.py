from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid

from .session_discovery import _redact_secrets

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_THINK_TAG_RE = re.compile(r"<(?:think|thinking|reasoning)>[\s\S]*?</(?:think|thinking|reasoning)>", re.IGNORECASE)
_MD_DECOR_RE = re.compile(r"(?:```[\s\S]*?```|`([^`]*)`|^#{1,6}\s+|\*\*|__|~~|^>\s+)", re.MULTILINE)
DEFAULT_LANE = "main"
_LANE_CLEAN_RE = re.compile(r"[^A-Za-z0-9._-]+")
EXECUTING_RUN_STATUSES = ("queued", "running", "awaiting_approval")
LIVE_ROOM_RUN_STATUSES = ("queued", "running", "awaiting_approval", "awaiting_user", "interrupted")
SETTLED_RUN_STATUSES = ("awaiting_acceptance", "completed", "failed", "rejected", "cancelled", "interrupted")


def normalize_lane(raw) -> str:
    """Extract and normalize room topic lane into `[A-Za-z0-9._-]{1,64}` (default `'main'`)."""
    if isinstance(raw, dict):
        raw = raw.get("lane") or raw.get("topicId")
    cleaned = _LANE_CLEAN_RE.sub("-", str(raw or "").strip()).strip("-")[:64]
    if not cleaned or cleaned in (".", ".."):
        return DEFAULT_LANE
    return cleaned


def _is_meaningful_msg(obj: dict) -> bool:
    sender = str(obj.get("sender") or "")
    if sender and sender != "system":
        return True
    return str(obj.get("step") or "") in ("error", "compact", "context-clear", "auto-accept", "resume")


def _is_unread_candidate(obj: dict) -> bool:
    sender = str(obj.get("sender") or "")
    if sender in ("", "user", "operator"):
        return False
    if sender != "system":
        return True
    return str(obj.get("step") or "") == "error"


def _clean_preview_text(raw: str, max_len: int = 68) -> str:
    txt = _THINK_TAG_RE.sub(" ", str(raw or ""))
    txt = _MD_DECOR_RE.sub(lambda m: m.group(1) or " ", txt)
    txt = " ".join(txt.split()).strip()
    if len(txt) > max_len:
        return txt[: max_len - 1] + "…"
    return txt

SCHEMA = """
CREATE TABLE IF NOT EXISTS collaboration_objects (
    kind TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
    updated REAL NOT NULL, data TEXT NOT NULL, PRIMARY KEY(kind,id)
);
CREATE INDEX IF NOT EXISTS idx_collab_obj_kind_updated ON collaboration_objects(kind, updated DESC);
CREATE INDEX IF NOT EXISTS idx_collab_obj_room_updated ON collaboration_objects(kind, json_extract(data,'$.roomId'), updated DESC);
CREATE INDEX IF NOT EXISTS idx_collab_obj_room_lane ON collaboration_objects(kind, json_extract(data,'$.roomId'), COALESCE(json_extract(data,'$.lane'),'main'), updated DESC);
CREATE INDEX IF NOT EXISTS idx_collab_obj_room_status ON collaboration_objects(kind, json_extract(data,'$.roomId'), json_extract(data,'$.status'), updated DESC);
CREATE INDEX IF NOT EXISTS idx_collab_obj_batch ON collaboration_objects(kind, json_extract(data,'$.batchId'), updated DESC);
CREATE TABLE IF NOT EXISTS collaboration_messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL,
    created REAL NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_collaboration_room ON collaboration_messages(room_id,seq);
"""


class Conflict(ValueError):
    pass


class CollaborationStore:
    normalize_lane = staticmethod(normalize_lane)

    def __init__(self, storage):
        self.storage = storage
        self._stats_lock = threading.Lock()
        self._stats_cache: dict[str, tuple[int, int, int, int, int, int]] = {}
        self._rev_lock = threading.Lock()
        self._global_rev = 1
        self._room_revs: dict[str, int] = {}
        self._list_cache: dict[tuple[str, bool, int], list[dict]] = {}
        self._summary_cache: dict[str, dict] = {}
        self._run_meta_cache: dict[str, tuple[int, dict]] = {}
        self._qindex_cache: dict[str, tuple[int, list[dict]]] = {}
        self._ensure_indexes()

    def global_rev(self) -> int:
        with self._rev_lock:
            return self._global_rev

    def room_rev(self, room_id: str) -> int:
        rid = str(room_id or "")
        with self._rev_lock:
            return self._room_revs.get(rid, 1)

    def _bump_rev(self, room_id: str = "", invalidate_kind: str = "") -> None:
        rid = str(room_id or "")
        with self._rev_lock:
            self._global_rev += 1
            if rid:
                self._room_revs[rid] = self._room_revs.get(rid, 1) + 1
                if invalidate_kind == "run":
                    self._run_meta_cache.pop(rid, None)
                if invalidate_kind == "message":
                    self._qindex_cache.pop(rid, None)
            if invalidate_kind in ("expert", "room"):
                for k in [ck for ck in self._list_cache if ck[0] == invalidate_kind]:
                    self._list_cache.pop(k, None)

    def _ensure_indexes(self):
        with self.storage._db_lock, self.storage.conn:
            for stmt in (
                "CREATE INDEX IF NOT EXISTS idx_collab_obj_kind_updated ON collaboration_objects(kind, updated DESC)",
                "CREATE INDEX IF NOT EXISTS idx_collab_obj_room_updated ON collaboration_objects(kind, json_extract(data,'$.roomId'), updated DESC)",
                "CREATE INDEX IF NOT EXISTS idx_collab_obj_room_lane ON collaboration_objects(kind, json_extract(data,'$.roomId'), COALESCE(json_extract(data,'$.lane'),'main'), updated DESC)",
                "CREATE INDEX IF NOT EXISTS idx_collab_obj_room_status ON collaboration_objects(kind, json_extract(data,'$.roomId'), json_extract(data,'$.status'), updated DESC)",
                "CREATE INDEX IF NOT EXISTS idx_collab_obj_batch ON collaboration_objects(kind, json_extract(data,'$.batchId'), updated DESC)",
            ):
                try:
                    self.storage.conn.execute(stmt)
                except sqlite3.Error:
                    pass

    def _ro(self):
        if hasattr(self.storage, "_ro_conn"):
            return self.storage._ro_conn()
        return self.storage.conn, self.storage._db_lock

    def get(self, kind, ident, read_only=False):
        conn, lock = self._ro() if read_only else (self.storage.conn, self.storage._db_lock)
        with lock:
            row = conn.execute(
                "SELECT data FROM collaboration_objects WHERE kind=? AND id=?", (kind, ident)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def list(self, kind, limit=200, include_archived=False):
        cacheable = kind in ("expert", "room")
        ckey = (str(kind), bool(include_archived), int(limit))
        if cacheable:
            with self._rev_lock:
                hit = self._list_cache.get(ckey)
                if hit is not None:
                    return [dict(x) for x in hit]
        clauses = ["kind=?"]
        args = [kind]
        if not include_archived:
            clauses.append("COALESCE(json_extract(data,'$.archived'),0)=0")
        args.append(limit)
        conn, lock = self._ro()
        with lock:
            rows = conn.execute(
                "SELECT data FROM collaboration_objects WHERE " + " AND ".join(clauses) + " ORDER BY updated DESC LIMIT ?",
                args,
            ).fetchall()
        parsed = [json.loads(r[0]) for r in rows]
        if cacheable:
            with self._rev_lock:
                self._list_cache[ckey] = [dict(x) for x in parsed]
        return parsed

    def runs(self, room_id="", active=False, limit=30, offset=0, include_archived=False, lane=""):
        clauses = ["kind='run'"]
        args = []
        if room_id:
            clauses.append("json_extract(data,'$.roomId')=?")
            args.append(room_id)
        if lane:
            clauses.append("COALESCE(json_extract(data,'$.lane'),'main')=?")
            args.append(normalize_lane(lane))
        if active:
            clauses.append("json_extract(data,'$.status') IN ('queued','running','awaiting_approval','awaiting_user','interrupted','awaiting_acceptance')")
        if not include_archived:
            clauses.append("COALESCE(json_extract(data,'$.archived'),0)=0")
        args.extend([max(1, min(200, int(limit))), max(0, int(offset))])
        conn, lock = self._ro()
        with lock:
            rows = conn.execute(
                "SELECT data FROM collaboration_objects WHERE " + " AND ".join(clauses) + " ORDER BY updated DESC LIMIT ? OFFSET ?",
                args,
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def runs_by_statuses(self, statuses, limit=1000, include_archived=False) -> list[dict]:
        """按状态集合精确查询 run，避免被全量活跃列表 200 条上限或 awaiting_acceptance 历史记录截断。"""
        status_list = [str(s).strip() for s in (statuses or ()) if str(s or "").strip()]
        if not status_list:
            return []
        placeholders = ",".join("?" for _ in status_list)
        clauses = ["kind='run'", f"json_extract(data,'$.status') IN ({placeholders})"]
        args: list = list(status_list)
        if not include_archived:
            clauses.append("COALESCE(json_extract(data,'$.archived'),0)=0")
        args.append(min(2000, max(1, int(limit))))
        conn, lock = self._ro()
        with lock:
            rows = conn.execute(
                "SELECT data FROM collaboration_objects WHERE " + " AND ".join(clauses) + " ORDER BY updated DESC LIMIT ?",
                args,
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def active_runs_in_room(self, room_id: str, limit: int = 50) -> list[dict]:
        if not room_id:
            return []
        return self.runs(room_id=str(room_id), active=True, limit=limit)

    def runs_in_room_by_statuses(
        self,
        room_id: str,
        statuses,
        limit: int = 64,
        include_archived: bool = False,
    ) -> list[dict]:
        """Query runs in one room by exact status set without awaiting_acceptance starvation."""
        rid = str(room_id or "").strip()
        status_list = [str(s).strip() for s in (statuses or ()) if str(s or "").strip()]
        if not rid or not status_list:
            return []
        placeholders = ",".join("?" for _ in status_list)
        clauses = [
            "kind='run'",
            "json_extract(data,'$.roomId')=?",
            f"json_extract(data,'$.status') IN ({placeholders})",
        ]
        args: list = [rid, *status_list]
        if not include_archived:
            clauses.append("COALESCE(json_extract(data,'$.archived'),0)=0")
        args.append(max(1, min(200, int(limit))))
        conn, lock = self._ro()
        with lock:
            rows = conn.execute(
                "SELECT data FROM collaboration_objects WHERE " + " AND ".join(clauses) + " ORDER BY updated DESC LIMIT ?",
                args,
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def runs_by_batch(
        self,
        batch_id: str,
        room_id: str = "",
        limit: int = 64,
        include_archived: bool = False,
    ) -> list[dict]:
        """Fetch all runs belonging to a concurrent batchId ordered by (batchIndex, createdAt)."""
        bid = str(batch_id or "").strip()
        if not bid:
            return []
        clauses = ["kind='run'", "json_extract(data,'$.batchId')=?"]
        args: list = [bid]
        rid = str(room_id or "").strip()
        if rid:
            clauses.append("json_extract(data,'$.roomId')=?")
            args.append(rid)
        if not include_archived:
            clauses.append("COALESCE(json_extract(data,'$.archived'),0)=0")
        args.append(max(1, min(200, int(limit))))
        conn, lock = self._ro()
        with lock:
            rows = conn.execute(
                "SELECT data FROM collaboration_objects WHERE " + " AND ".join(clauses) + " ORDER BY updated DESC LIMIT ?",
                args,
            ).fetchall()
        items = [json.loads(r[0]) for r in rows]
        items.sort(key=lambda r: (int(r["batchIndex"]) if r.get("batchIndex") is not None else 999999, float(r.get("createdAt") or 0.0)))
        return items

    def runs_by_ids(self, run_ids: list[str], room_id: str = "") -> list[dict]:
        """Batch-fetch runs by ID list preserving caller order (deduped, capped at 64)."""
        ordered_ids: list[str] = []
        seen: set[str] = set()
        for raw_id in (run_ids or ()):
            rid_item = str(raw_id or "").strip()
            if rid_item and rid_item not in seen:
                seen.add(rid_item)
                ordered_ids.append(rid_item)
                if len(ordered_ids) >= 64:
                    break
        if not ordered_ids:
            return []
        placeholders = ",".join("?" for _ in ordered_ids)
        clauses = ["kind='run'", f"id IN ({placeholders})"]
        args: list = list(ordered_ids)
        rm_filter = str(room_id or "").strip()
        if rm_filter:
            clauses.append("json_extract(data,'$.roomId')=?")
            args.append(rm_filter)
        conn, lock = self._ro()
        with lock:
            rows = conn.execute(
                "SELECT id, data FROM collaboration_objects WHERE " + " AND ".join(clauses),
                args,
            ).fetchall()
        by_id = {str(r[0]): json.loads(r[1]) for r in rows}
        return [by_id[i] for i in ordered_ids if i in by_id]

    def active_run_in_lane(self, room_id: str, lane: str = DEFAULT_LANE) -> dict | None:
        if not room_id:
            return None
        items = self.runs(room_id=str(room_id), active=True, limit=1, lane=normalize_lane(lane))
        return items[0] if items else None

    def runs_page(self, room_id="", active=False, limit=20, offset=0, include_archived=False):
        limit = max(1, min(100, int(limit)))
        offset = max(0, int(offset))
        rows = self.runs(room_id=room_id, active=active, limit=limit + 1, offset=offset, include_archived=include_archived)
        has_more = len(rows) > limit
        return {"items": rows[:limit], "hasMore": has_more, "offset": offset, "limit": limit}

    def runs_slim_page(self, room_id="", limit=20, offset=0, include_archived=False, full_first=False):
        """Fetch paginated runs while stripping heavy blobs inside SQLite for historical rows."""
        limit = max(1, min(100, int(limit)))
        offset = max(0, int(offset))
        clauses = ["kind='run'"]
        args = []
        if room_id:
            clauses.append("json_extract(data,'$.roomId')=?")
            args.append(room_id)
        if not include_archived:
            clauses.append("COALESCE(json_extract(data,'$.archived'),0)=0")
        where_sql = " AND ".join(clauses)
        conn, lock = self._ro()
        with lock:
            first_full = None
            slim_offset = offset
            slim_limit = limit + 1
            if full_first and offset == 0:
                first_row = conn.execute(
                    f"SELECT data FROM collaboration_objects WHERE {where_sql} ORDER BY updated DESC LIMIT 1",
                    args,
                ).fetchone()
                if not first_row:
                    return {"firstFull": None, "items": [], "hasMore": False, "offset": 0, "limit": limit}
                first_full = json.loads(first_row[0])
                slim_offset = 1
                slim_limit = limit
            if slim_limit <= 0:
                rows = []
            else:
                q_args = list(args) + [slim_limit, slim_offset]
                try:
                    rows = conn.execute(
                        "SELECT COALESCE(json_remove(data,'$.team','$.final','$.calls','$.results','$.toolCalls','$.room','$.ledger','$.peerExchanges','$.clarification'), data) "
                        f"FROM collaboration_objects WHERE {where_sql} ORDER BY updated DESC LIMIT ? OFFSET ?",
                        q_args,
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = conn.execute(
                        f"SELECT data FROM collaboration_objects WHERE {where_sql} ORDER BY updated DESC LIMIT ? OFFSET ?",
                        q_args,
                    ).fetchall()
        slim_items = [json.loads(r[0]) for r in rows]
        if full_first and offset == 0:
            has_more = len(slim_items) > max(0, limit - 1)
            return {
                "firstFull": first_full,
                "items": slim_items[: max(0, limit - 1)],
                "hasMore": has_more,
                "offset": 0,
                "limit": limit,
            }
        has_more = len(slim_items) > limit
        return {"firstFull": None, "items": slim_items[:limit], "hasMore": has_more, "offset": offset, "limit": limit}

    def archive(self, kind, ident, archived=True):
        with self.storage._db_lock, self.storage.conn:
            old = self.get(kind, ident)
            if not old:
                raise ValueError("对象不存在")
            data = dict(old)
            data["archived"] = bool(archived)
            if archived:
                data["archivedAt"] = time.time()
            else:
                data.pop("archivedAt", None)
            return self.save(kind, data)

    def save(self, kind, data, version=None):
        data = dict(data)
        if kind == "run":
            data["lane"] = normalize_lane(data)
        ident = data.get("id") or uuid.uuid4().hex
        with self.storage._db_lock, self.storage.conn:
            ver_row = self.storage.conn.execute(
                "SELECT version FROM collaboration_objects WHERE kind=? AND id=?", (kind, ident)
            ).fetchone()
            current = int(ver_row[0]) if ver_row else 0
            if version is not None and int(version) != current:
                raise Conflict("配置已被更新，请刷新后再保存")
            data.update(id=ident, version=current + 1, updatedAt=time.time())
            self.storage.conn.execute(
                "INSERT INTO collaboration_objects(kind,id,version,updated,data) VALUES(?,?,?,?,?) "
                "ON CONFLICT(kind,id) DO UPDATE SET version=excluded.version,updated=excluded.updated,data=excluded.data",
                (kind, ident, current + 1, data["updatedAt"], json.dumps(data, ensure_ascii=False)),
            )
        rid = str(ident if kind in ("room", "room_memory") else (data.get("roomId") or ""))
        self._bump_rev(room_id=rid, invalidate_kind=kind)
        return data

    def save_run_tools(self, run_id: str, room_id: str, tools: list[dict]) -> None:
        """Upsert structured tool call history for a run without optimistic-lock Conflict."""
        r_id = str(run_id or "").strip()
        if not r_id:
            return
        now = time.time()
        payload = {
            "id": r_id,
            "roomId": str(room_id or ""),
            "tools": list(tools or []),
            "updatedAt": now,
        }
        encoded = json.dumps(payload, ensure_ascii=False)
        with self.storage._db_lock, self.storage.conn:
            self.storage.conn.execute(
                "INSERT INTO collaboration_objects(kind,id,version,updated,data) VALUES('run_tools',?,1,?,?) "
                "ON CONFLICT(kind,id) DO UPDATE SET version=collaboration_objects.version+1,updated=excluded.updated,data=excluded.data",
                (r_id, now, encoded),
            )
        if room_id:
            self._bump_rev(room_id=str(room_id), invalidate_kind="run_tools")

    def messages_batch(self, items: list[tuple[str, str, str, dict]]) -> list[dict]:
        """Insert a micro-batch of collaboration messages in a single SQLite transaction."""
        if not items:
            return []
        records: list[tuple[str, float, dict]] = []
        now = time.time()
        for room_id, sender, text, meta in items:
            rid = str(room_id or "").strip()
            if not rid:
                continue
            m = dict(meta or {})
            created_at = float(m.pop("createdAt", 0.0) or now)
            data = dict(sender=str(sender or "system"), text=_redact_secrets(str(text)), **m)
            data["createdAt"] = created_at
            records.append((rid, created_at, data))
        if not records:
            return []
        with self.storage._db_lock, self.storage.conn:
            for rid, created_at, data in records:
                cur = self.storage.conn.execute(
                    "INSERT INTO collaboration_messages(room_id,created,data) VALUES(?,?,?)",
                    (rid, created_at, json.dumps(data, ensure_ascii=False)),
                )
                data["seq"] = cur.lastrowid
        touched_rooms: set[str] = set()
        with self._stats_lock:
            for rid, created_at, data in records:
                touched_rooms.add(rid)
                seq_val = int(data.get("seq") or 0)
                prev_sum = self._summary_cache.get(rid)
                if prev_sum is not None:
                    upd = dict(prev_sum)
                    upd["lastSeq"] = max(int(upd.get("lastSeq") or 0), seq_val)
                    upd["totalCount"] = int(upd.get("totalCount") or 0) + 1
                    if not float(upd.get("firstAt") or 0.0):
                        upd["firstAt"] = created_at
                    upd["lastAnyAt"] = max(float(upd.get("lastAnyAt") or 0.0), created_at)
                    if _is_meaningful_msg(data):
                        upd["lastDialogSeq"] = seq_val
                        upd["lastSender"] = str(data.get("sender") or "")
                        upd["lastStep"] = str(data.get("step") or "")
                        upd["lastPreview"] = _clean_preview_text(data.get("text") or "")
                        upd["lastAt"] = created_at
                    elif not float(upd.get("lastAt") or 0.0):
                        upd["lastAt"] = created_at
                    if _is_unread_candidate(data):
                        u_seqs = list(upd.get("unreadSeqs") or [])
                        u_seqs.append(seq_val)
                        if len(u_seqs) > 60:
                            u_seqs = u_seqs[-60:]
                        upd["unreadSeqs"] = u_seqs
                    self._summary_cache[rid] = upd
        for rid in touched_rooms:
            self._bump_rev(room_id=rid, invalidate_kind="message")
        return [d for _, _, d in records]

    def message(self, room_id, sender, text, **meta):
        data = dict(sender=sender, text=_redact_secrets(str(text)), **meta)
        data["createdAt"] = time.time()
        with self.storage._db_lock, self.storage.conn:
            cur = self.storage.conn.execute(
                "INSERT INTO collaboration_messages(room_id,created,data) VALUES(?,?,?)",
                (room_id, data["createdAt"], json.dumps(data, ensure_ascii=False)),
            )
            data["seq"] = cur.lastrowid
        seq_val = int(data["seq"] or 0)
        with self._stats_lock:
            prev_sum = self._summary_cache.get(room_id)
            if prev_sum is not None:
                upd = dict(prev_sum)
                upd["lastSeq"] = max(int(upd.get("lastSeq") or 0), seq_val)
                upd["totalCount"] = int(upd.get("totalCount") or 0) + 1
                msg_ts = float(data["createdAt"])
                if not float(upd.get("firstAt") or 0.0):
                    upd["firstAt"] = msg_ts
                upd["lastAnyAt"] = max(float(upd.get("lastAnyAt") or 0.0), msg_ts)
                if _is_meaningful_msg(data):
                    upd["lastDialogSeq"] = seq_val
                    upd["lastSender"] = str(sender or "")
                    upd["lastStep"] = str(data.get("step") or "")
                    upd["lastPreview"] = _clean_preview_text(data.get("text") or "")
                    upd["lastAt"] = msg_ts
                elif not float(upd.get("lastAt") or 0.0):
                    upd["lastAt"] = msg_ts
                if _is_unread_candidate(data):
                    u_seqs = list(upd.get("unreadSeqs") or [])
                    u_seqs.append(seq_val)
                    if len(u_seqs) > 60:
                        u_seqs = u_seqs[-60:]
                    upd["unreadSeqs"] = u_seqs
                self._summary_cache[room_id] = upd
        self._bump_rev(room_id=room_id, invalidate_kind="message")
        return data

    def messages(self, room_id, after=0, limit=100, before=0, tail=False):
        capped = min(200, max(1, int(limit)))
        conn, lock = self._ro()
        with lock:
            if before > 0:
                rows = conn.execute(
                    "SELECT seq,data FROM collaboration_messages WHERE room_id=? AND seq<? ORDER BY seq DESC LIMIT ?",
                    (room_id, int(before), capped),
                ).fetchall()
                rows = list(reversed(rows))
            elif tail and after == 0:
                rows = conn.execute(
                    "SELECT seq,data FROM collaboration_messages WHERE room_id=? ORDER BY seq DESC LIMIT ?",
                    (room_id, capped),
                ).fetchall()
                rows = list(reversed(rows))
            else:
                rows = conn.execute(
                    "SELECT seq,data FROM collaboration_messages WHERE room_id=? AND seq>? ORDER BY seq LIMIT ?",
                    (room_id, int(after), capped),
                ).fetchall()
        return [dict(json.loads(r[1]), seq=r[0]) for r in rows]

    def room_question_index(self, room_id: str, limit: int = 300) -> list[dict]:
        """Return lightweight full-history user question index (cached by room_rev)."""
        rid = str(room_id or "").strip()
        if not rid:
            return []
        cur_rev = self.room_rev(rid)
        with self._rev_lock:
            hit = self._qindex_cache.get(rid)
            if hit is not None and hit[0] == cur_rev:
                return [dict(x) for x in hit[1]]
        cap = max(1, min(500, int(limit or 300)))
        conn, lock = self._ro()
        with lock:
            u_rows = conn.execute(
                "SELECT seq, created, data FROM collaboration_messages "
                "WHERE room_id=? AND json_extract(data,'$.sender')='user' "
                "ORDER BY seq ASC LIMIT ?",
                (rid, cap),
            ).fetchall()
            err_rows = conn.execute(
                "SELECT DISTINCT json_extract(data,'$.runId') FROM collaboration_messages "
                "WHERE room_id=? AND json_extract(data,'$.sender')='system' AND json_extract(data,'$.step')='error'",
                (rid,),
            ).fetchall()
        err_run_ids = {str(r[0]) for r in err_rows if r and r[0]}
        items: list[dict] = []
        for idx, (seq_v, created_v, raw_json) in enumerate(u_rows, 1):
            try:
                obj = json.loads(raw_json)
            except Exception:
                continue
            run_id = str(obj.get("runId") or "")
            items.append({
                "idx": idx,
                "seq": int(seq_v),
                "text": _clean_preview_text(obj.get("text") or "", max_len=140),
                "createdAt": float(obj.get("createdAt") or created_v or 0.0),
                "step": str(obj.get("step") or ""),
                "runId": run_id,
                "hasError": bool(run_id and run_id in err_run_ids),
            })
        with self._rev_lock:
            self._qindex_cache[rid] = (cur_rev, [dict(x) for x in items])
        return items

    def messages_around(self, room_id: str, target_seq: int, before_count: int = 12, after_count: int = 48) -> dict:
        """O(log N) indexed window fetch centered around `target_seq`."""
        rid = str(room_id or "").strip()
        t_seq = max(1, int(target_seq or 1))
        b_lim = max(1, min(100, int(before_count or 12)))
        a_lim = max(1, min(160, int(after_count or 48)))
        conn, lock = self._ro()
        with lock:
            older_rows = conn.execute(
                "SELECT seq,data FROM collaboration_messages WHERE room_id=? AND seq<=? ORDER BY seq DESC LIMIT ?",
                (rid, t_seq, b_lim + 1),
            ).fetchall()
            newer_rows = conn.execute(
                "SELECT seq,data FROM collaboration_messages WHERE room_id=? AND seq>? ORDER BY seq ASC LIMIT ?",
                (rid, t_seq, a_lim + 1),
            ).fetchall()
        has_more_older = len(older_rows) > b_lim
        older_slice = list(reversed(older_rows[:b_lim]))
        has_more_newer = len(newer_rows) > a_lim
        newer_slice = newer_rows[:a_lim]
        merged = [dict(json.loads(r[1]), seq=r[0]) for r in (older_slice + newer_slice)]
        return {
            "messages": merged,
            "hasMoreOlder": has_more_older,
            "hasMoreNewer": has_more_newer,
        }

    def has_older_messages(self, room_id, min_seq):
        if not min_seq or int(min_seq) <= 1:
            return False
        conn, lock = self._ro()
        with lock:
            row = conn.execute(
                "SELECT 1 FROM collaboration_messages WHERE room_id=? AND seq<? LIMIT 1",
                (room_id, int(min_seq)),
            ).fetchone()
        return row is not None

    def get_message(self, room_id, seq):
        conn, lock = self._ro()
        with lock:
            row = conn.execute(
                "SELECT seq,data FROM collaboration_messages WHERE room_id=? AND seq=?",
                (room_id, int(seq)),
            ).fetchone()
        return dict(json.loads(row[1]), seq=row[0]) if row else None

    def delete_messages_from(self, room_id, from_seq):
        with self.storage._db_lock, self.storage.conn:
            cur = self.storage.conn.execute(
                "DELETE FROM collaboration_messages WHERE room_id=? AND seq>=?",
                (room_id, int(from_seq)),
            )
            deleted = cur.rowcount
        with self._stats_lock:
            self._stats_cache.pop(room_id, None)
            self._summary_cache.pop(room_id, None)
        self._bump_rev(room_id=room_id, invalidate_kind="message")
        return deleted

    def _compute_room_msg_summary(self, conn, room_id: str) -> dict:
        meta = conn.execute(
            "SELECT COUNT(*), COALESCE(MAX(seq), 0), COALESCE(MIN(created), 0), COALESCE(MAX(created), 0) "
            "FROM collaboration_messages WHERE room_id=?",
            (room_id,),
        ).fetchone()
        cnt = int(meta[0] or 0) if meta else 0
        max_seq = int(meta[1] or 0) if meta else 0
        first_at = float(meta[2] or 0.0) if meta else 0.0
        last_any_at = float(meta[3] or 0.0) if meta else 0.0
        with self._stats_lock:
            cached = self._summary_cache.get(room_id)
            if cached is not None and cached.get("lastSeq") == max_seq and cached.get("totalCount") == cnt and "firstAt" in cached:
                return dict(cached)
        if cnt == 0:
            res = {
                "lastSeq": 0,
                "totalCount": 0,
                "lastDialogSeq": 0,
                "unreadSeqs": [],
                "lastSender": "",
                "lastStep": "",
                "lastPreview": "",
                "lastAt": 0.0,
                "firstAt": 0.0,
                "lastAnyAt": 0.0,
            }
            with self._stats_lock:
                self._summary_cache[room_id] = dict(res)
            return res
        # Scan recent tail descending (fast index scan) for preview + unread candidate seqs
        rows = conn.execute(
            "SELECT seq, created, data FROM collaboration_messages WHERE room_id=? ORDER BY seq DESC LIMIT 240",
            (room_id,),
        ).fetchall()
        last_dialog_seq = 0
        last_sender = ""
        last_step = ""
        last_preview = ""
        last_at = 0.0
        unread_desc: list[int] = []
        for seq_v, created_v, raw_json in rows:
            try:
                obj = json.loads(raw_json)
            except Exception:
                continue
            if last_dialog_seq == 0 and _is_meaningful_msg(obj):
                last_dialog_seq = int(seq_v)
                last_sender = str(obj.get("sender") or "")
                last_step = str(obj.get("step") or "")
                last_preview = _clean_preview_text(obj.get("text") or "")
                last_at = float(obj.get("createdAt") or created_v or 0.0)
            if len(unread_desc) < 60 and _is_unread_candidate(obj):
                unread_desc.append(int(seq_v))
            if last_dialog_seq > 0 and len(unread_desc) >= 60:
                break
        if last_at <= 0.0 and last_any_at > 0.0:
            last_at = last_any_at
        res = {
            "lastSeq": max_seq,
            "totalCount": cnt,
            "lastDialogSeq": last_dialog_seq,
            "unreadSeqs": list(reversed(unread_desc)),
            "lastSender": last_sender,
            "lastStep": last_step,
            "lastPreview": last_preview,
            "lastAt": last_at,
            "firstAt": first_at,
            "lastAnyAt": last_any_at,
        }
        with self._stats_lock:
            self._summary_cache[room_id] = dict(res)
        return res

    def room_summaries(self, room_ids: list[str]) -> dict[str, dict]:
        """Return lightweight unread/preview/run-status summaries for a batch of rooms."""
        ids = [str(r) for r in (room_ids or []) if str(r or "").strip()]
        if not ids:
            return {}
        out: dict[str, dict] = {}
        missing_run_ids: list[str] = []
        conn, lock = self._ro()
        with lock:
            for rid in ids:
                base = self._compute_room_msg_summary(conn, rid)
                r_rev = self.room_rev(rid)
                base["roomRev"] = r_rev
                with self._rev_lock:
                    rm_hit = self._run_meta_cache.get(rid)
                if rm_hit is not None and rm_hit[0] == r_rev:
                    base.update(rm_hit[1])
                else:
                    missing_run_ids.append(rid)
                out[rid] = base
            for rid in missing_run_ids:
                r_row = conn.execute(
                    "SELECT json_extract(data,'$.status'), json_extract(data,'$.phase'), "
                    "json_extract(data,'$.inFlight.expertId'), updated, json_extract(data,'$.contextClearedSeq') "
                    "FROM collaboration_objects "
                    "WHERE kind='run' AND json_extract(data,'$.roomId')=? AND COALESCE(json_extract(data,'$.archived'),0)=0 "
                    "ORDER BY updated DESC LIMIT 1",
                    (rid,),
                ).fetchone()
                cnt_row = conn.execute(
                    "SELECT "
                    "COALESCE(SUM(CASE WHEN json_extract(data,'$.status') IN ('queued','running','awaiting_approval') THEN 1 ELSE 0 END), 0), "
                    "COALESCE(SUM(CASE WHEN json_extract(data,'$.status')='awaiting_acceptance' THEN 1 ELSE 0 END), 0) "
                    "FROM collaboration_objects "
                    "WHERE kind='run' AND json_extract(data,'$.roomId')=? AND COALESCE(json_extract(data,'$.archived'),0)=0",
                    (rid,),
                ).fetchone()
                active_cnt = int(cnt_row[0] or 0) if cnt_row else 0
                pending_acc_cnt = int(cnt_row[1] or 0) if cnt_row else 0
                eff_row = r_row
                if active_cnt > 0 and (not r_row or str(r_row[0] or "") not in EXECUTING_RUN_STATUSES):
                    exec_row = conn.execute(
                        "SELECT json_extract(data,'$.status'), json_extract(data,'$.phase'), "
                        "json_extract(data,'$.inFlight.expertId'), updated, json_extract(data,'$.contextClearedSeq') "
                        "FROM collaboration_objects "
                        "WHERE kind='run' AND json_extract(data,'$.roomId')=? AND COALESCE(json_extract(data,'$.archived'),0)=0 "
                        "AND json_extract(data,'$.status') IN ('queued','running','awaiting_approval') "
                        "ORDER BY updated DESC LIMIT 1",
                        (rid,),
                    ).fetchone()
                    if exec_row:
                        eff_row = exec_row
                run_status = str(eff_row[0] or "") if eff_row else ""
                run_phase = str(eff_row[1] or "") if eff_row else ""
                inflight_eid = str(eff_row[2] or "") if eff_row else ""
                if eff_row and run_status not in EXECUTING_RUN_STATUSES:
                    mem_row = conn.execute(
                        "SELECT json_extract(data,'$.contextClearedUpToSeq'), json_extract(data,'$.contextClearedAt') "
                        "FROM collaboration_objects WHERE kind='room_memory' AND id=?",
                        (rid,),
                    ).fetchone()
                    c_seq = int((mem_row[0] or 0) if mem_row else 0)
                    c_at = float((mem_row[1] or 0.0) if mem_row else 0.0)
                    r_cseq = int(eff_row[4] or 0)
                    r_upd = float(eff_row[3] or 0.0)
                    if c_seq > 0 and (r_cseq >= c_seq or (c_at > 0.0 and r_upd <= c_at + 1.5)):
                        run_status = ""
                        run_phase = ""
                        inflight_eid = ""
                rmeta = {
                    "runStatus": run_status,
                    "runPhase": run_phase,
                    "inFlightExpertId": inflight_eid,
                    "runUpdatedAt": float(r_row[3] or 0.0) if r_row else 0.0,
                    "activeRunCount": active_cnt,
                    "pendingAcceptanceCount": pending_acc_cnt,
                }
                r_rev = out[rid]["roomRev"]
                with self._rev_lock:
                    self._run_meta_cache[rid] = (r_rev, rmeta)
                out[rid].update(rmeta)
        return out

    @staticmethod
    def _accumulate_stats(rows, base=(0, 0, 0, 0, 0)):
        total_msgs, dialog_msgs, total_chars, dialog_chars, cjk_chars = base
        total_msgs += len(rows)
        for row in rows:
            try:
                obj = json.loads(row[0])
            except Exception:
                continue
            txt = str(obj.get("text") or "")
            n = len(txt)
            total_chars += n
            if obj.get("sender") != "system":
                dialog_msgs += 1
                dialog_chars += n
                cjk_chars += n - len(_CJK_RE.sub("", txt))
        return total_msgs, dialog_msgs, total_chars, dialog_chars, cjk_chars

    def room_context_stats(self, room_id, after_seq=0):
        """Return lightweight message count, character volume, and estimated token length for a room."""
        after_n = max(0, int(after_seq or 0))
        conn, lock = self._ro()
        with lock:
            if after_n > 0:
                rows = conn.execute(
                    "SELECT data FROM collaboration_messages WHERE room_id=? AND seq>? ORDER BY seq ASC",
                    (room_id, after_n),
                ).fetchall()
                totals = self._accumulate_stats(rows)
            else:
                meta = conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM collaboration_messages WHERE room_id=?",
                    (room_id,),
                ).fetchone()
                cnt = int(meta[0] or 0) if meta else 0
                max_seq = int(meta[1] or 0) if meta else 0
                with self._stats_lock:
                    cached = self._stats_cache.get(room_id)
                if cnt == 0:
                    totals = (0, 0, 0, 0, 0)
                elif cached and cached[0] == max_seq and cached[1] == cnt:
                    totals = cached[1:]
                elif cached and cached[1] > 0 and cnt > cached[1] and max_seq > cached[0]:
                    delta_rows = conn.execute(
                        "SELECT data FROM collaboration_messages WHERE room_id=? AND seq>? ORDER BY seq ASC",
                        (room_id, cached[0]),
                    ).fetchall()
                    totals = self._accumulate_stats(delta_rows, cached[1:])
                else:
                    rows = conn.execute(
                        "SELECT data FROM collaboration_messages WHERE room_id=? ORDER BY seq ASC",
                        (room_id,),
                    ).fetchall()
                    totals = self._accumulate_stats(rows)
                with self._stats_lock:
                    self._stats_cache[room_id] = (max_seq, *totals)
        total_msgs, dialog_msgs, total_chars, dialog_chars, cjk_chars = totals
        other_chars = max(0, dialog_chars - cjk_chars)
        est_tokens = int(cjk_chars * 0.72 + other_chars * 0.28) if dialog_chars else 0
        if dialog_chars > 0 and est_tokens < 1:
            est_tokens = 1
        return {
            "totalMessages": total_msgs,
            "messageCount": dialog_msgs,
            "totalChars": total_chars,
            "dialogChars": dialog_chars,
            "estTokens": est_tokens,
        }
