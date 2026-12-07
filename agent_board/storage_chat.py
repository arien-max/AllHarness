"""Agent Board chat and compressed-context persistence."""
from __future__ import annotations

from collections import OrderedDict
import re
import sqlite3
import threading
import time
from typing import Any

from .storage_utils import _iso, _json_dumps, _json_loads


class SQLiteChatStore:
    """Mixin using SQLiteStore's connection, lock, and metadata methods."""

    # -------------------------------------------------------- ACP Chat Sessions
    @staticmethod
    def _row_to_chat_session(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        return {
            "id": row["id"],
            "task_id": row["task_id"],
            "harness": row["harness"],
            "cwd": row["cwd"],
            "model": row["model"],
            "permission_mode": row["permission_mode"],
            "effort": row["effort"],
            "acp_session_id": row["acp_session_id"],
            "status": row["status"],
            "title": row["title"],
            "created_by": row["created_by"],
            "last_error": row["last_error"],
            "process_pid": row["process_pid"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "meta": _json_loads(row["meta_json"], {}),
        }

    @staticmethod
    def _row_to_chat_message(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        return {
            "id": row["id"],
            "chat_id": row["chat_id"],
            "role": row["role"],
            "kind": row["kind"],
            "message_key": row["message_key"],
            "content": row["content"],
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "meta": _json_loads(row["meta_json"], {}),
        }

    @staticmethod
    def _row_to_chat_permission(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        return {
            "id": row["id"],
            "chat_id": row["chat_id"],
            "json_request_id": row["json_request_id"],
            "acp_session_id": row["acp_session_id"],
            "title": row["title"],
            "description": row["description"],
            "subject": _json_loads(row["subject_json"], {}),
            "options": _json_loads(row["options_json"], []),
            "status": row["status"],
            "selected_option_id": row["selected_option_id"],
            "resolver": row["resolver"],
            "created_at": row["created_at"],
            "resolved_at": row["resolved_at"],
        }

    def create_chat_session(
        self,
        *,
        task_id: int,
        harness: str,
        cwd: str,
        model: str = "",
        permission_mode: str = "default",
        effort: str = "",
        created_by: str = "",
        title: str = "",
        meta: dict | None = None,
    ) -> dict:
        now = time.time()
        with self._db_lock:
            with self.conn:
                cur = self.conn.execute(
                    """
                    INSERT INTO chat_sessions(
                        task_id, harness, cwd, model, permission_mode, effort,
                        status, title, created_by, created_at, updated_at, meta_json
                    ) VALUES(?, ?, ?, ?, ?, ?, 'created', ?, ?, ?, ?, ?)
                    """,
                    (int(task_id), str(harness), str(cwd), str(model or ""), str(permission_mode or "default"),
                     str(effort or ""), str(title or ""), str(created_by or "")[:80], now, now, _json_dumps(meta or {})),
                )
                row = self.conn.execute("SELECT * FROM chat_sessions WHERE id = ?", (int(cur.lastrowid),)).fetchone()
        return self._row_to_chat_session(row) or {}

    def get_chat_session(self, chat_id) -> dict | None:
        try:
            cid = int(chat_id)
        except (TypeError, ValueError):
            return None
        with self._db_lock:
            row = self.conn.execute("SELECT * FROM chat_sessions WHERE id = ?", (cid,)).fetchone()
        return self._row_to_chat_session(row)

    def find_chat_session(self, task_id: int, harness: str, cwd: str = "") -> dict | None:
        cwd_key = str(cwd or "")
        with self._db_lock:
            row = self.conn.execute(
                """
                SELECT * FROM chat_sessions
                WHERE task_id = ? AND harness = ? AND cwd = ? AND status != 'closed'
                ORDER BY id DESC LIMIT 1
                """,
                (int(task_id), str(harness), cwd_key),
            ).fetchone()
        return self._row_to_chat_session(row)

    def update_chat_session(self, chat_id, meta_patch: dict | None = None, **fields) -> dict | None:
        allowed = {
            "cwd", "model", "permission_mode", "effort", "acp_session_id", "status", "title",
            "last_error", "process_pid",
        }
        sets: list[str] = []
        args: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            sets.append(f"{key} = ?")
            args.append(value)
        sets.append("updated_at = ?")
        args.append(time.time())
        with self._db_lock:
            with self.conn:
                if meta_patch:
                    row = self.conn.execute("SELECT meta_json FROM chat_sessions WHERE id = ?", (int(chat_id),)).fetchone()
                    if row:
                        meta = _json_loads(row["meta_json"], {})
                        meta.update(meta_patch)
                        sets.append("meta_json = ?")
                        args.append(_json_dumps(meta))
                if sets:
                    args.append(int(chat_id))
                    self.conn.execute(f"UPDATE chat_sessions SET {', '.join(sets)} WHERE id = ?", args)
            row = self.conn.execute("SELECT * FROM chat_sessions WHERE id = ?", (int(chat_id),)).fetchone()
        return self._row_to_chat_session(row)

    def add_chat_message(
        self,
        chat_id: int,
        *,
        role: str,
        kind: str = "text",
        message_key: str = "",
        content: str = "",
        status: str = "complete",
        meta: dict | None = None,
    ) -> dict:
        now = time.time()
        with self._db_lock:
            with self.conn:
                cur = self.conn.execute(
                    """
                    INSERT INTO chat_messages(chat_id, role, kind, message_key, content, status, created_at, updated_at, meta_json)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (int(chat_id), str(role or "system"), str(kind or "text"), str(message_key or ""),
                     str(content or ""), str(status or "complete"), now, now, _json_dumps(meta or {})),
                )
                row = self.conn.execute("SELECT * FROM chat_messages WHERE id = ?", (int(cur.lastrowid),)).fetchone()
        return self._row_to_chat_message(row) or {}

    def get_chat_message_by_key(self, chat_id: int, message_key: str) -> dict | None:
        if not message_key:
            return None
        with self._db_lock:
            row = self.conn.execute(
                "SELECT * FROM chat_messages WHERE chat_id = ? AND message_key = ? ORDER BY id DESC LIMIT 1",
                (int(chat_id), str(message_key)),
            ).fetchone()
        return self._row_to_chat_message(row)

    def update_chat_message(self, message_id, meta_patch: dict | None = None, **fields) -> dict | None:
        allowed = {"content", "status", "kind", "role"}
        sets: list[str] = []
        args: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            sets.append(f"{key} = ?")
            args.append(value)
        sets.append("updated_at = ?")
        args.append(time.time())
        with self._db_lock:
            with self.conn:
                if meta_patch:
                    row = self.conn.execute("SELECT meta_json FROM chat_messages WHERE id = ?", (int(message_id),)).fetchone()
                    if row:
                        meta = _json_loads(row["meta_json"], {})
                        meta.update(meta_patch)
                        sets.append("meta_json = ?")
                        args.append(_json_dumps(meta))
                if sets:
                    args.append(int(message_id))
                    self.conn.execute(f"UPDATE chat_messages SET {', '.join(sets)} WHERE id = ?", args)
            row = self.conn.execute("SELECT * FROM chat_messages WHERE id = ?", (int(message_id),)).fetchone()
        return self._row_to_chat_message(row)

    def get_chat_message(self, chat_id: int, message_id: int) -> dict | None:
        with self._db_lock:
            row = self.conn.execute(
                "SELECT * FROM chat_messages WHERE id = ? AND chat_id = ?",
                (int(message_id), int(chat_id)),
            ).fetchone()
        return self._row_to_chat_message(row)

    def delete_chat_messages_from(self, chat_id: int, from_message_id: int) -> int:
        with self._db_lock:
            with self.conn:
                cur = self.conn.execute(
                    "DELETE FROM chat_messages WHERE chat_id = ? AND id >= ?",
                    (int(chat_id), int(from_message_id)),
                )
                return int(cur.rowcount or 0)

    def list_chat_messages(self, chat_id: int, limit: int = 240, before_id: int = 0, offset: int = 0) -> list[dict]:
        lim = max(1, min(1000, int(limit or 240)))
        off = max(0, int(offset or 0))
        bid = int(before_id or 0)
        with self._db_lock:
            if bid > 0:
                rows = self.conn.execute(
                    "SELECT * FROM (SELECT * FROM chat_messages WHERE chat_id = ? AND id < ? ORDER BY id DESC LIMIT ? OFFSET ?) ORDER BY id ASC",
                    (int(chat_id), bid, lim, off),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM (SELECT * FROM chat_messages WHERE chat_id = ? ORDER BY id DESC LIMIT ? OFFSET ?) ORDER BY id ASC",
                    (int(chat_id), lim, off),
                ).fetchall()
        return [self._row_to_chat_message(r) or {} for r in rows]

    @staticmethod
    def _clean_question_preview(text: str, meta: dict | None = None, max_len: int = 140) -> str:
        raw = ""
        if isinstance(meta, dict):
            raw = str(meta.get("userText") or meta.get("displayText") or "").strip()
        if not raw:
            raw = str(text or "")
            if raw.startswith("[CONTEXT_TRANSFER") or raw.startswith("--- CONTEXT"):
                parts = raw.split("\n\n", 1)
                raw = parts[1] if len(parts) > 1 else raw
        cleaned = re.sub(r"\s+", " ", raw).strip()
        if len(cleaned) > max_len:
            return cleaned[: max(1, max_len - 1)].rstrip() + "…"
        return cleaned

    def _qindex_state(self) -> tuple[threading.Lock, OrderedDict]:
        lock = getattr(self, "_qindex_lock", None)
        cache = getattr(self, "_qindex_cache", None)
        if lock is None or cache is None:
            lock = threading.Lock()
            cache = OrderedDict()
            self._qindex_lock = lock
            self._qindex_cache = cache
        return lock, cache

    def get_chat_messages_fingerprint(self, chat_id: int) -> tuple[int, int, float]:
        cid = int(chat_id)
        with self._db_lock:
            row = self.conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(updated_at), 0) FROM chat_messages WHERE chat_id = ?",
                (cid,),
            ).fetchone()
        if not row:
            return (0, 0, 0.0)
        return (int(row[0] or 0), int(row[1] or 0), float(row[2] or 0.0))

    def list_chat_question_index(self, chat_id: int) -> list[dict]:
        cid = int(chat_id)
        fp = self.get_chat_messages_fingerprint(cid)
        qlock, qcache = self._qindex_state()
        with qlock:
            hit = qcache.get(cid)
            if hit is not None and hit[0] == fp:
                qcache.move_to_end(cid)
                return [dict(x) for x in hit[1]]
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT id, role, status, content, created_at, meta_json FROM chat_messages WHERE chat_id = ? AND (role = 'user' OR status IN (?, ?, ?)) ORDER BY id ASC LIMIT ?",
                (cid, "error", "failed", "interrupted", 2000),
            ).fetchall()
        items: list[dict] = []
        for row in rows:
            role = str(row["role"] or "")
            status = str(row["status"] or "")
            if role == "user":
                meta = _json_loads(row["meta_json"], {})
                if isinstance(meta, dict) and meta.get("contextTransfer"):
                    continue
                preview = self._clean_question_preview(row["content"] or "", meta, max_len=140)
                items.append({
                    "idx": len(items) + 1,
                    "id": int(row["id"]),
                    "text": preview,
                    "createdAt": float(row["created_at"] or 0.0),
                    "hasError": False,
                })
            elif status in ("error", "failed", "interrupted") and items:
                items[-1]["hasError"] = True
        with qlock:
            qcache[cid] = (fp, [dict(x) for x in items])
            qcache.move_to_end(cid)
            while len(qcache) > 64:
                qcache.popitem(last=False)
        return items

    def has_older_chat_messages(self, chat_id: int, before_id: int) -> bool:
        bid = int(before_id or 0)
        if bid <= 0:
            return False
        with self._db_lock:
            row = self.conn.execute(
                "SELECT 1 FROM chat_messages WHERE chat_id = ? AND id < ? LIMIT 1",
                (int(chat_id), bid),
            ).fetchone()
        return row is not None

    def has_newer_chat_messages(self, chat_id: int, after_id: int) -> bool:
        aid = int(after_id or 0)
        if aid <= 0:
            return False
        with self._db_lock:
            row = self.conn.execute(
                "SELECT 1 FROM chat_messages WHERE chat_id = ? AND id > ? LIMIT 1",
                (int(chat_id), aid),
            ).fetchone()
        return row is not None

    def list_chat_messages_before(self, chat_id: int, before_id: int, limit: int = 80) -> dict:
        cid = int(chat_id)
        bid = int(before_id or 0)
        lim = max(1, min(200, int(limit or 80)))
        if bid <= 0:
            return {"messages": [], "hasMore": False}
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT * FROM chat_messages WHERE chat_id = ? AND id < ? ORDER BY id DESC LIMIT ?",
                (cid, bid, lim + 1),
            ).fetchall()
        has_more = len(rows) > lim
        sliced = list(reversed(rows[:lim]))
        return {
            "messages": [self._row_to_chat_message(r) or {} for r in sliced],
            "hasMore": has_more,
        }

    def list_chat_messages_after(self, chat_id: int, after_id: int, limit: int = 80) -> dict:
        cid = int(chat_id)
        aid = int(after_id or 0)
        lim = max(1, min(200, int(limit or 80)))
        if aid <= 0:
            return {"messages": [], "hasNewer": False}
        with self._db_lock:
            rows = self.conn.execute(
                "SELECT * FROM chat_messages WHERE chat_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
                (cid, aid, lim + 1),
            ).fetchall()
        has_newer = len(rows) > lim
        sliced = rows[:lim]
        return {
            "messages": [self._row_to_chat_message(r) or {} for r in sliced],
            "hasNewer": has_newer,
        }

    def list_chat_messages_around(
        self,
        chat_id: int,
        target_id: int,
        before_count: int = 20,
        after_count: int = 60,
    ) -> dict:
        cid = int(chat_id)
        tid = max(1, int(target_id or 1))
        b_lim = max(1, min(100, int(before_count or 20)))
        a_lim = max(1, min(160, int(after_count or 60)))
        with self._db_lock:
            older_rows = self.conn.execute(
                "SELECT * FROM chat_messages WHERE chat_id = ? AND id <= ? ORDER BY id DESC LIMIT ?",
                (cid, tid, b_lim + 1),
            ).fetchall()
            newer_rows = self.conn.execute(
                "SELECT * FROM chat_messages WHERE chat_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
                (cid, tid, a_lim + 1),
            ).fetchall()
        has_more = len(older_rows) > b_lim
        has_newer = len(newer_rows) > a_lim
        merged = list(reversed(older_rows[:b_lim])) + list(newer_rows[:a_lim])
        return {
            "messages": [self._row_to_chat_message(r) or {} for r in merged],
            "hasMore": has_more,
            "hasNewer": has_newer,
            "aroundId": tid,
        }

    def query_task_messages(self, task_id: int, *, page: int = 1, page_size: int = 50) -> dict:
        t0 = time.perf_counter()
        tid = int(task_id)
        page = max(1, int(page or 1))
        page_size = max(1, min(200, int(page_size or 50)))
        with self._db_lock:
            total = int(self.conn.execute("SELECT COUNT(*) FROM messages WHERE task_id = ?", (tid,)).fetchone()[0])
            pages = max(1, (total + page_size - 1) // page_size)
            if page > pages:
                page = pages
            offset = (page - 1) * page_size
            rows = self.conn.execute(
                "SELECT * FROM messages WHERE task_id = ? ORDER BY id ASC LIMIT ? OFFSET ?",
                (tid, page_size, offset),
            ).fetchall()
        items = [
            {
                "id": r["id"],
                "from": r["sender"],
                "to": r["recipient"],
                "text": r["text"],
                "at": _iso(r["created_at"]),
                "client": _json_loads(r["meta_json"], {}).get("client") or {},
            }
            for r in rows
        ]
        return {
            "ok": True,
            "taskId": tid,
            "items": items,
            "total": total,
            "page": page,
            "pageSize": page_size,
            "pages": pages,
            "queryMs": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def count_chat_messages(self, chat_id: int) -> int:
        with self._db_lock:
            return int(self.conn.execute("SELECT COUNT(*) FROM chat_messages WHERE chat_id = ?", (int(chat_id),)).fetchone()[0])

    def chat_message_summaries(self, chat_ids: list[int] | tuple[int, ...]) -> dict[int, dict]:
        ids = sorted({int(cid) for cid in (chat_ids or []) if int(cid or 0) > 0})
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        out: dict[int, dict] = {}
        with self._db_lock:
            rows = self.conn.execute(
                f"SELECT chat_id, COUNT(*) AS c, MAX(id) AS max_id FROM chat_messages WHERE chat_id IN ({placeholders}) GROUP BY chat_id",
                ids,
            ).fetchall()
            for row in rows:
                out[int(row["chat_id"])] = {
                    "messageCount": int(row["c"] or 0),
                    "lastMessage": "",
                    "lastMessageAt": None,
                    "lastMessageId": int(row["max_id"] or 0),
                }
            max_ids = [int(item["lastMessageId"]) for item in out.values() if int(item.get("lastMessageId") or 0) > 0]
            if max_ids:
                latest_ph = ",".join("?" for _ in max_ids)
                for row in self.conn.execute(
                    f"SELECT id, chat_id, substr(content, 1, 241) AS content, created_at, updated_at FROM chat_messages WHERE id IN ({latest_ph}) LIMIT 500",
                    max_ids,
                ).fetchall():
                    item = out.get(int(row["chat_id"]))
                    if item is not None:
                        item["lastMessage"] = str(row["content"] or "")
                        item["lastMessageAt"] = row["updated_at"] or row["created_at"]
        return out

    def get_chat_first_user(self, chat_id: int) -> dict | None:
        with self._db_lock:
            row = self.conn.execute(
                "SELECT * FROM chat_messages WHERE chat_id = ? AND role = 'user' AND content != '' ORDER BY id ASC LIMIT 1",
                (int(chat_id),),
            ).fetchone()
        return self._row_to_chat_message(row)

    def _chat_session_where(
        self,
        task_id: int | None = None,
        harness: str = "",
        include_closed: bool = True,
        q: str = "",
        harnesses: list[str] | tuple[str, ...] | None = None,
        project_key: str = "",
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        args: list[Any] = []
        if task_id not in (None, ""):
            clauses.append("task_id = ?")
            args.append(int(task_id))
        if harness:
            clauses.append("harness = ?")
            args.append(str(harness))
        if harnesses:
            clean_h = [str(h).strip() for h in harnesses if str(h).strip()]
            if clean_h:
                clauses.append("harness IN (" + ",".join("?" for _ in clean_h) + ")")
                args.extend(clean_h)
        if not include_closed:
            clauses.append("status != 'closed'")
        pk = str(project_key or "").strip()
        if pk:
            clauses.append("CASE WHEN json_valid(meta_json) THEN COALESCE(json_extract(meta_json, '$.projectKey'), '') ELSE '' END = ?")
            args.append(pk)
        q_norm = str(q or "").strip().lower()
        if q_norm:
            like = f"%{q_norm}%"
            clauses.append(
                "(LOWER(title) LIKE ? OR LOWER(harness) LIKE ? OR CAST(task_id AS TEXT) LIKE ?"
                " OR LOWER(cwd) LIKE ?"
                " OR LOWER(CASE WHEN json_valid(meta_json) THEN COALESCE(json_extract(meta_json, '$.projectKey'), '') ELSE '' END) LIKE ?)"
            )
            args.extend([like, like, like, like, like])
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return where_sql, args

    def count_chat_sessions(
        self,
        task_id: int | None = None,
        harness: str = "",
        include_closed: bool = True,
        q: str = "",
        harnesses: list[str] | tuple[str, ...] | None = None,
        project_key: str = "",
    ) -> int:
        where_sql, args = self._chat_session_where(
            task_id=task_id,
            harness=harness,
            include_closed=include_closed,
            q=q,
            harnesses=harnesses,
            project_key=project_key,
        )
        sql = f"SELECT COUNT(*) AS c FROM chat_sessions{where_sql}"
        with self._db_lock:
            row = self.conn.execute(sql, args).fetchone()
        return int(row["c"] if row else 0)

    def list_chat_sessions(
        self,
        task_id: int | None = None,
        harness: str = "",
        limit: int = 50,
        offset: int = 0,
        include_closed: bool = True,
        q: str = "",
        harnesses: list[str] | tuple[str, ...] | None = None,
        project_key: str = "",
    ) -> list[dict]:
        lim = max(1, min(200, int(limit or 50)))
        off = max(0, int(offset or 0))
        where_sql, args = self._chat_session_where(
            task_id=task_id,
            harness=harness,
            include_closed=include_closed,
            q=q,
            harnesses=harnesses,
            project_key=project_key,
        )
        sql = f"SELECT * FROM chat_sessions{where_sql} ORDER BY updated_at DESC, id DESC LIMIT ? OFFSET ?"
        args.extend([lim, off])
        with self._db_lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [self._row_to_chat_session(r) or {} for r in rows]

    def create_chat_permission(
        self,
        chat_id: int,
        *,
        json_request_id: str,
        acp_session_id: str,
        title: str,
        description: str = "",
        subject: dict | None = None,
        options: list | None = None,
    ) -> dict:
        now = time.time()
        with self._db_lock:
            with self.conn:
                cur = self.conn.execute(
                    """
                    INSERT INTO chat_permissions(
                        chat_id, json_request_id, acp_session_id, title, description,
                        subject_json, options_json, status, created_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (int(chat_id), str(json_request_id or ""), str(acp_session_id or ""), str(title or "")[:500],
                     str(description or "")[:4000], _json_dumps(subject or {}), _json_dumps(options or []), now),
                )
                row = self.conn.execute("SELECT * FROM chat_permissions WHERE id = ?", (int(cur.lastrowid),)).fetchone()
        return self._row_to_chat_permission(row) or {}

    def get_chat_permission(self, permission_id) -> dict | None:
        try:
            pid = int(permission_id)
        except (TypeError, ValueError):
            return None
        with self._db_lock:
            row = self.conn.execute("SELECT * FROM chat_permissions WHERE id = ?", (pid,)).fetchone()
        return self._row_to_chat_permission(row)

    def resolve_chat_permission(self, permission_id, *, status: str, option_id: str = "", resolver: str = "") -> dict | None:
        with self._db_lock:
            with self.conn:
                self.conn.execute(
                    """
                    UPDATE chat_permissions
                    SET status = ?, selected_option_id = ?, resolver = ?, resolved_at = ?
                    WHERE id = ? AND status = 'pending'
                    """,
                    (str(status), str(option_id or ""), str(resolver or "")[:80], time.time(), int(permission_id)),
                )
            row = self.conn.execute("SELECT * FROM chat_permissions WHERE id = ?", (int(permission_id),)).fetchone()
        return self._row_to_chat_permission(row)

    def list_chat_permissions(self, chat_id: int, status: str = "", limit: int = 30) -> list[dict]:
        lim = max(1, min(100, int(limit or 30)))
        args: list[Any] = [int(chat_id)]
        sql = "SELECT * FROM chat_permissions WHERE chat_id = ?"
        if status:
            sql += " AND status = ?"
            args.append(str(status))
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(lim)
        with self._db_lock:
            rows = self.conn.execute(sql, args).fetchall()
        return [self._row_to_chat_permission(r) or {} for r in rows]

    def mark_orphaned_chats_interrupted(self) -> int:
        now = time.time()
        with self._db_lock:
            with self.conn:
                cur = self.conn.execute(
                    "UPDATE chat_sessions SET status = 'interrupted', process_pid = NULL, updated_at = ? WHERE status IN ('starting','ready','running')",
                    (now,),
                )
                self.conn.execute(
                    "UPDATE chat_messages SET status = 'interrupted', updated_at = ? WHERE status = 'streaming'",
                    (now,),
                )
                self.conn.execute(
                    "UPDATE chat_permissions SET status = 'cancelled', resolved_at = ?, resolver = 'gateway-restart' WHERE status = 'pending'",
                    (now,),
                )
        return int(cur.rowcount or 0)

    # ----------------------------------------------------- compressed contexts
    @staticmethod
    def _compressed_validation_from_row(row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        data = _json_loads(row["validation_json"], {})
        if not isinstance(data, dict):
            data = {}
        data.update({
            "status": row["status"],
            "score": float(row["score"] or 0),
            "coveragePct": float(row["coverage_pct"] or 0),
            "factCount": int(row["fact_count"] or 0),
            "missingCount": int(row["missing_count"] or 0),
            "unexpectedCount": int(row["unexpected_count"] or 0),
            "updatedAt": float(row["updated_at"] or 0),
        })
        return data

    def get_compressed_validation(self, source_key: str) -> dict | None:
        key = str(source_key or "").strip()
        if not key:
            return None
        with self._db_lock:
            row = self.conn.execute(
                "SELECT source_key, status, score, coverage_pct, fact_count, missing_count, unexpected_count, validation_json, updated_at "
                "FROM compressed_context_validations WHERE source_key = ?",
                (key,),
            ).fetchone()
        return self._compressed_validation_from_row(row)

    def save_compressed_context(
        self,
        source_key: str,
        *,
        task_id: int = 0,
        mode: str = "handoff",
        backend: str = "api",
        model: str = "",
        compressed_text: str = "",
        raw_chars: int = 0,
        compressed_chars: int = 0,
        validation: dict | None = None,
    ) -> dict:
        key = str(source_key or "").strip()
        if not key:
            raise ValueError("source_key 不能为空")
        now = time.time()
        text = str(compressed_text or "")
        c_chars = int(compressed_chars or len(text))
        with self._db_lock:
            self.conn.execute(
                """
                INSERT INTO compressed_contexts(
                    source_key, task_id, mode, backend, model,
                    compressed_text, raw_chars, compressed_chars, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_key) DO UPDATE SET
                    task_id = CASE WHEN excluded.task_id > 0 THEN excluded.task_id ELSE compressed_contexts.task_id END,
                    mode = excluded.mode,
                    backend = excluded.backend,
                    model = excluded.model,
                    compressed_text = excluded.compressed_text,
                    raw_chars = excluded.raw_chars,
                    compressed_chars = excluded.compressed_chars,
                    updated_at = excluded.updated_at
                """,
                (
                    key, int(task_id or 0), str(mode or "handoff"),
                    str(backend or "api"), str(model or "")[:120],
                    text, int(raw_chars or 0), c_chars, now,
                ),
            )
            if validation is None:
                self.conn.execute("DELETE FROM compressed_context_validations WHERE source_key = ?", (key,))
            else:
                self.conn.execute(
                    """
                    INSERT INTO compressed_context_validations(
                        source_key, status, score, coverage_pct, fact_count, missing_count,
                        unexpected_count, validation_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_key) DO UPDATE SET
                        status = excluded.status,
                        score = excluded.score,
                        coverage_pct = excluded.coverage_pct,
                        fact_count = excluded.fact_count,
                        missing_count = excluded.missing_count,
                        unexpected_count = excluded.unexpected_count,
                        validation_json = excluded.validation_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        key,
                        str(validation.get("status") or "unknown"),
                        float(validation.get("score") or 0),
                        float(validation.get("coveragePct") or 0),
                        int(validation.get("factCount") or 0),
                        int(validation.get("missingCount") or 0),
                        int(validation.get("unexpectedCount") or 0),
                        _json_dumps(validation),
                        now,
                    ),
                )
            rev = int(self._get_meta("revision", "1") or 1) + 1
            self._set_meta("revision", rev)
            self.conn.commit()
        return self.get_compressed_context(key) or {}

    def get_compressed_context(self, source_key: str) -> dict | None:
        key = str(source_key or "").strip()
        if not key:
            return None
        with self._db_lock:
            row = self.conn.execute(
                "SELECT source_key, task_id, mode, backend, model, compressed_text, raw_chars, compressed_chars, updated_at "
                "FROM compressed_contexts WHERE source_key = ?",
                (key,),
            ).fetchone()
        if not row:
            return None
        out = {
            "sourceKey": row["source_key"],
            "taskId": int(row["task_id"] or 0),
            "mode": row["mode"],
            "backend": row["backend"],
            "model": row["model"],
            "compressedText": row["compressed_text"],
            "rawChars": int(row["raw_chars"] or 0),
            "compressedChars": int(row["compressed_chars"] or 0),
            "updatedAt": float(row["updated_at"] or 0),
        }
        validation = self.get_compressed_validation(key)
        if validation:
            out["validation"] = validation
        return out

    def list_compressed_contexts(self, source_keys: list[str] | None = None) -> dict[str, dict]:
        with self._db_lock:
            if source_keys is not None:
                keys = [str(k).strip() for k in source_keys if str(k).strip()]
                if not keys:
                    return {}
                ph = ",".join("?" for _ in keys)
                rows = self.conn.execute(
                    "SELECT source_key, task_id, mode, backend, model, compressed_text, raw_chars, compressed_chars, updated_at "
                    f"FROM compressed_contexts WHERE source_key IN ({ph})",
                    keys,
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT source_key, task_id, mode, backend, model, compressed_text, raw_chars, compressed_chars, updated_at "
                    "FROM compressed_contexts ORDER BY updated_at DESC LIMIT 400"
                ).fetchall()
            validations: dict[str, dict] = {}
            if rows:
                row_keys = [str(row["source_key"]) for row in rows]
                vph = ",".join("?" for _ in row_keys)
                validation_rows = self.conn.execute(
                    "SELECT source_key, status, score, coverage_pct, fact_count, missing_count, unexpected_count, validation_json, updated_at "
                    f"FROM compressed_context_validations WHERE source_key IN ({vph})",
                    row_keys,
                ).fetchall()
                validations = {
                    str(vrow["source_key"]): self._compressed_validation_from_row(vrow)
                    for vrow in validation_rows
                }
        out: dict[str, dict] = {}
        for row in rows:
            txt = str(row["compressed_text"] or "")
            out[str(row["source_key"])] = {
                "sourceKey": row["source_key"],
                "taskId": int(row["task_id"] or 0),
                "mode": row["mode"],
                "backend": row["backend"],
                "model": row["model"],
                "compressedText": txt,
                "preview": " ".join(txt.split())[:200],
                "rawChars": int(row["raw_chars"] or 0),
                "compressedChars": int(row["compressed_chars"] or 0),
                "updatedAt": float(row["updated_at"] or 0),
            }
            validation = validations.get(str(row["source_key"]))
            if validation:
                out[str(row["source_key"])]["validation"] = validation
        return out

    def delete_compressed_context(self, source_key: str) -> bool:
        key = str(source_key or "").strip()
        if not key:
            return False
        with self._db_lock:
            cur = self.conn.execute("DELETE FROM compressed_contexts WHERE source_key = ?", (key,))
            self.conn.execute("DELETE FROM compressed_context_validations WHERE source_key = ?", (key,))
            rev = int(self._get_meta("revision", "1") or 1) + 1
            self._set_meta("revision", rev)
            self.conn.commit()
            return cur.rowcount > 0

    def append_chat_message_chunk(
        self,
        chat_id: int,
        *,
        role: str,
        kind: str = "text",
        message_key: str = "",
        chunk: str = "",
        status: str = "streaming",
        turn_id: str = "",
    ) -> None:
        """Append a delta chunk directly in SQLite (O(delta) instead of O(N^2) rewrite)."""
        if not chunk:
            return
        now = time.time()
        cid = int(chat_id)
        mkey = str(message_key or "")
        st = str(status or "streaming")
        with self._db_lock:
            with self.conn:
                if mkey:
                    cur = self.conn.execute(
                        "UPDATE chat_messages SET content = content || ?, status = ?, updated_at = ? "
                        "WHERE chat_id = ? AND message_key = ?",
                        (str(chunk), st, now, cid, mkey),
                    )
                    if cur.rowcount and cur.rowcount > 0:
                        return
                self.conn.execute(
                    """
                    INSERT INTO chat_messages(chat_id, role, kind, message_key, content, status, created_at, updated_at, meta_json)
                    VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (cid, str(role or "assistant"), str(kind or "text"), mkey,
                     str(chunk), st, now, now, _json_dumps({"turnId": turn_id} if turn_id else {})),
                )

    def list_chat_messages_delta(
        self,
        chat_id: int,
        *,
        after_id: int = 0,
        updated_after: float = 0.0,
        limit: int = 300,
    ) -> list[dict]:
        """Return only newly created or updated chat messages for incremental polling."""
        lim = max(1, min(500, int(limit or 300)))
        cid = int(chat_id)
        aid = max(0, int(after_id or 0))
        ua = float(updated_after or 0.0)
        with self._db_lock:
            if aid > 0 and ua > 0:
                rows = self.conn.execute(
                    "SELECT * FROM chat_messages WHERE chat_id = ? AND (id > ? OR updated_at > ?) ORDER BY id ASC LIMIT ?",
                    (cid, aid, ua, lim),
                ).fetchall()
            elif aid > 0:
                rows = self.conn.execute(
                    "SELECT * FROM chat_messages WHERE chat_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
                    (cid, aid, lim),
                ).fetchall()
            elif ua > 0:
                rows = self.conn.execute(
                    "SELECT * FROM chat_messages WHERE chat_id = ? AND updated_at > ? ORDER BY id ASC LIMIT ?",
                    (cid, ua, lim),
                ).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT * FROM (SELECT * FROM chat_messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                    (cid, lim),
                ).fetchall()
        return [self._row_to_chat_message(r) or {} for r in rows]

    def search_all_conversations(
        self,
        q: str,
        *,
        scope: str = "all",
        project_key: str = "",
        harness: str = "",
        limit: int = 40,
    ) -> list[dict]:
        """Fast cross-session & cross-room substring search with highlighted snippets."""
        query = str(q or "").strip()
        if not query:
            return []
        lim = max(1, min(100, int(limit or 40)))
        like = f"%{query.lower()}%"
        sc = str(scope or "all").strip().lower()
        hits: list[dict] = []

        def _snippet(text_val: str) -> str:
            raw = str(text_val or "")
            pos = raw.lower().find(query.lower())
            if pos < 0:
                return raw[:180]
            start = max(0, pos - 60)
            end = min(len(raw), pos + len(query) + 120)
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(raw) else ""
            return prefix + raw[start:end].replace("\n", " ") + suffix

        with self._db_lock:
            if sc in ("all", "chat", "chats"):
                clauses = ["LOWER(m.content) LIKE ?"]
                args: list[Any] = [like]
                if harness:
                    clauses.append("s.harness = ?")
                    args.append(str(harness).strip())
                if project_key:
                    clauses.append("LOWER(s.meta_json) LIKE ?")
                    args.append(f"%{str(project_key).strip().lower()}%")
                args.append(lim)
                rows = self.conn.execute(
                    "SELECT m.id, m.chat_id, m.role, m.kind, m.content, m.created_at, "
                    "s.title AS chat_title, s.harness, s.task_id, s.meta_json "
                    "FROM chat_messages m JOIN chat_sessions s ON s.id = m.chat_id "
                    f"WHERE {' AND '.join(clauses)} ORDER BY m.id DESC LIMIT ?",
                    args,
                ).fetchall()
                for r in rows:
                    smeta = _json_loads(r["meta_json"], {})
                    hits.append({
                        "source": "chat",
                        "chatId": int(r["chat_id"]),
                        "messageId": int(r["id"]),
                        "taskId": int(r["task_id"] or 0),
                        "title": str(r["chat_title"] or f"Chat #{r['chat_id']}"),
                        "harness": str(r["harness"] or ""),
                        "projectKey": str(smeta.get("projectKey") or ""),
                        "role": str(r["role"] or ""),
                        "kind": str(r["kind"] or "text"),
                        "snippet": _snippet(r["content"]),
                        "createdAt": float(r["created_at"] or 0),
                    })
            if sc in ("all", "room", "rooms", "collaboration"):
                try:
                    room_rows = self.conn.execute(
                        "SELECT seq, room_id, created, data FROM collaboration_messages "
                        "WHERE LOWER(data) LIKE ? ORDER BY seq DESC LIMIT ?",
                        (like, lim),
                    ).fetchall()
                    room_names: dict[str, str] = {}
                    for rr in room_rows:
                        rid = str(rr["room_id"] or "")
                        if rid and rid not in room_names:
                            orow = self.conn.execute(
                                "SELECT data FROM collaboration_objects WHERE kind='room' AND id=? LIMIT 1",
                                (rid,),
                            ).fetchone()
                            room_names[rid] = str((_json_loads(orow["data"], {}) if orow else {}).get("name") or rid)
                        dobj = _json_loads(rr["data"], {})
                        hits.append({
                            "source": "collaboration",
                            "roomId": rid,
                            "seq": int(rr["seq"]),
                            "title": room_names.get(rid, rid),
                            "sender": str(dobj.get("sender") or ""),
                            "step": str(dobj.get("step") or ""),
                            "snippet": _snippet(str(dobj.get("text") or "")),
                            "createdAt": float(rr["created"] or 0),
                        })
                except sqlite3.OperationalError:
                    pass
        hits.sort(key=lambda x: float(x.get("createdAt") or 0), reverse=True)
        return hits[:lim]
