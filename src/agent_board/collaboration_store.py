from __future__ import annotations

import json
import time
import uuid

from .session_discovery import _redact_secrets

SCHEMA = """
CREATE TABLE IF NOT EXISTS collaboration_objects (
    kind TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
    updated REAL NOT NULL, data TEXT NOT NULL, PRIMARY KEY(kind,id)
);
CREATE TABLE IF NOT EXISTS collaboration_messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL,
    created REAL NOT NULL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_collaboration_room ON collaboration_messages(room_id,seq);
"""


class Conflict(ValueError):
    pass


class CollaborationStore:
    def __init__(self, storage):
        self.storage = storage

    def get(self, kind, ident):
        with self.storage._db_lock:
            row = self.storage.conn.execute(
                "SELECT data FROM collaboration_objects WHERE kind=? AND id=?", (kind, ident)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def list(self, kind, limit=200, include_archived=False):
        clauses = ["kind=?"]
        args = [kind]
        if not include_archived:
            clauses.append("COALESCE(json_extract(data,'$.archived'),0)=0")
        args.append(limit)
        with self.storage._db_lock:
            rows = self.storage.conn.execute(
                "SELECT data FROM collaboration_objects WHERE " + " AND ".join(clauses) + " ORDER BY updated DESC LIMIT ?",
                args,
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def runs(self, room_id="", active=False, limit=30, offset=0, include_archived=False):
        clauses = ["kind='run'"]
        args = []
        if room_id:
            clauses.append("json_extract(data,'$.roomId')=?")
            args.append(room_id)
        if active:
            clauses.append("json_extract(data,'$.status') IN ('queued','running','awaiting_approval','awaiting_user','interrupted','awaiting_acceptance')")
        if not include_archived:
            clauses.append("COALESCE(json_extract(data,'$.archived'),0)=0")
        args.extend([max(1, min(200, int(limit))), max(0, int(offset))])
        with self.storage._db_lock:
            rows = self.storage.conn.execute(
                "SELECT data FROM collaboration_objects WHERE " + " AND ".join(clauses) + " ORDER BY updated DESC LIMIT ? OFFSET ?",
                args,
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def runs_page(self, room_id="", active=False, limit=20, offset=0, include_archived=False):
        limit = max(1, min(100, int(limit)))
        offset = max(0, int(offset))
        rows = self.runs(room_id=room_id, active=active, limit=limit + 1, offset=offset, include_archived=include_archived)
        has_more = len(rows) > limit
        return {"items": rows[:limit], "hasMore": has_more, "offset": offset, "limit": limit}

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
        ident = data.get("id") or uuid.uuid4().hex
        with self.storage._db_lock, self.storage.conn:
            old = self.get(kind, ident)
            current = int((old or {}).get("version", 0))
            if version is not None and int(version) != current:
                raise Conflict("配置已被更新，请刷新后再保存")
            data.update(id=ident, version=current + 1, updatedAt=time.time())
            self.storage.conn.execute(
                "INSERT INTO collaboration_objects(kind,id,version,updated,data) VALUES(?,?,?,?,?) "
                "ON CONFLICT(kind,id) DO UPDATE SET version=excluded.version,updated=excluded.updated,data=excluded.data",
                (kind, ident, current + 1, data["updatedAt"], json.dumps(data, ensure_ascii=False)),
            )
        return data

    def message(self, room_id, sender, text, **meta):
        data = dict(sender=sender, text=_redact_secrets(str(text)), **meta)
        data["createdAt"] = time.time()
        with self.storage._db_lock, self.storage.conn:
            cur = self.storage.conn.execute(
                "INSERT INTO collaboration_messages(room_id,created,data) VALUES(?,?,?)",
                (room_id, data["createdAt"], json.dumps(data, ensure_ascii=False)),
            )
            data["seq"] = cur.lastrowid
        return data

    def messages(self, room_id, after=0, limit=100, before=0, tail=False):
        capped = min(200, max(1, int(limit)))
        with self.storage._db_lock:
            if before > 0:
                rows = self.storage.conn.execute(
                    "SELECT seq,data FROM collaboration_messages WHERE room_id=? AND seq<? ORDER BY seq DESC LIMIT ?",
                    (room_id, int(before), capped),
                ).fetchall()
                rows = list(reversed(rows))
            elif tail and after == 0:
                rows = self.storage.conn.execute(
                    "SELECT seq,data FROM collaboration_messages WHERE room_id=? ORDER BY seq DESC LIMIT ?",
                    (room_id, capped),
                ).fetchall()
                rows = list(reversed(rows))
            else:
                rows = self.storage.conn.execute(
                    "SELECT seq,data FROM collaboration_messages WHERE room_id=? AND seq>? ORDER BY seq LIMIT ?",
                    (room_id, int(after), capped),
                ).fetchall()
        return [dict(json.loads(r[1]), seq=r[0]) for r in rows]

    def has_older_messages(self, room_id, min_seq):
        if not min_seq or int(min_seq) <= 1:
            return False
        with self.storage._db_lock:
            row = self.storage.conn.execute(
                "SELECT 1 FROM collaboration_messages WHERE room_id=? AND seq<? LIMIT 1",
                (room_id, int(min_seq)),
            ).fetchone()
        return row is not None

    def get_message(self, room_id, seq):
        with self.storage._db_lock:
            row = self.storage.conn.execute(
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
            return cur.rowcount
