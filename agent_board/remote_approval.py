"""Safe, single-use signed remote approval channel for AllHarness.

Preserves AllHarness's direct-loopback operator boundary: remote surfaces
(Feishu, WeCom, Telegram, generic Webhook, or mobile approval card) never
receive an operator ticket and can only execute an explicit allowlist of
bounded approval actions using short-lived, single-use HMAC-bound tokens.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import secrets
import time
from typing import Any
import urllib.error
import urllib.request

from .session_discovery import _redact_secrets

ALLOWED_ACTIONS = frozenset((
    "approve_permission",
    "deny_permission",
    "pause_run",
    "resume_run",
    "accept_review",
    "reject_review",
))
CHANNEL_KINDS = frozenset(("feishu", "wecom", "telegram", "webhook"))
_SCHEMA_DONE: set[int] = set()


def ensure_schema(storage: Any) -> None:
    key = id(storage)
    if key in _SCHEMA_DONE:
        return
    with storage._db_lock:
        storage.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS remote_approval_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                kind TEXT NOT NULL,
                endpoint_url TEXT NOT NULL DEFAULT '',
                secret_token TEXT NOT NULL DEFAULT '',
                public_base_url TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS remote_approval_requests (
                id TEXT PRIMARY KEY,
                target_type TEXT NOT NULL,
                target_id TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                allowed_actions_json TEXT NOT NULL DEFAULT '[]',
                token_hash TEXT NOT NULL,
                token_hmac TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                expires_at REAL NOT NULL,
                decided_action TEXT NOT NULL DEFAULT '',
                decided_by TEXT NOT NULL DEFAULT '',
                decided_note TEXT NOT NULL DEFAULT '',
                decided_at REAL,
                created_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_remote_req_status ON remote_approval_requests(status, created_at DESC);
            """
        )
        storage.conn.commit()
    _SCHEMA_DONE.add(key)


def _mask_secret(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "••••"
    return s[:4] + "••••" + s[-4:]


def _mask_url(url: str) -> str:
    s = str(url or "").strip()
    if not s:
        return ""
    if len(s) <= 20:
        return s[:8] + "••••"
    return s[:18] + "••••" + s[-6:]


def _signing_key(storage: Any) -> bytes:
    from .evidence_ledger import _load_or_create_chain_key
    return _load_or_create_chain_key(storage).encode("utf-8")


def _token_hash(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _token_mac(key: bytes, req_id: str, expires_at: float, raw_token: str) -> str:
    msg = f"{req_id}|{expires_at:.3f}|{raw_token}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def list_channels(storage: Any) -> list[dict[str, Any]]:
    ensure_schema(storage)
    with storage._db_lock:
        rows = storage.conn.execute("SELECT * FROM remote_approval_channels ORDER BY id ASC").fetchall()
    return [
        {
            "id": int(r["id"]),
            "name": r["name"],
            "kind": r["kind"],
            "endpointMasked": _mask_url(r["endpoint_url"]),
            "secretMasked": _mask_secret(r["secret_token"]),
            "publicBaseUrl": r["public_base_url"],
            "enabled": bool(r["enabled"]),
            "updatedAt": r["updated_at"],
        }
        for r in rows
    ]


def save_channel(storage: Any, payload: dict[str, Any]) -> dict[str, Any]:
    ensure_schema(storage)
    kind = str(payload.get("kind") or "webhook").strip().lower()
    if kind not in CHANNEL_KINDS:
        raise ValueError(f"Unsupported channel kind '{kind}'; expected one of {sorted(CHANNEL_KINDS)}")
    name = str(payload.get("name") or f"{kind}-channel").strip()[:80]
    endpoint = str(payload.get("endpointUrl") or "").strip()
    secret = str(payload.get("secretToken") or "").strip()
    pub_base = str(payload.get("publicBaseUrl") or "").strip().rstrip("/")
    enabled = 1 if payload.get("enabled", True) else 0
    cid = int(payload.get("id") or 0) if str(payload.get("id") or "").isdigit() else 0
    now = time.time()

    with storage._db_lock:
        if cid > 0:
            old = storage.conn.execute("SELECT * FROM remote_approval_channels WHERE id=?", (cid,)).fetchone()
            if not old:
                raise ValueError(f"Channel #{cid} not found")
            storage.conn.execute(
                """
                UPDATE remote_approval_channels
                SET name=?, kind=?, endpoint_url=?, secret_token=?, public_base_url=?, enabled=?, updated_at=?
                WHERE id=?
                """,
                (
                    name,
                    kind,
                    endpoint or old["endpoint_url"],
                    secret or old["secret_token"],
                    pub_base,
                    enabled,
                    now,
                    cid,
                ),
            )
        else:
            if not endpoint:
                raise ValueError("endpointUrl is required")
            cur = storage.conn.execute(
                """
                INSERT INTO remote_approval_channels(name, kind, endpoint_url, secret_token, public_base_url, enabled, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (name, kind, endpoint, secret, pub_base, enabled, now),
            )
            cid = int(cur.lastrowid)
        storage.conn.commit()
    return {"ok": True, "id": cid, "channels": list_channels(storage)}


def build_channel_payload(kind: str, *, title: str, summary: str, approve_url: str, actions: list[str], secret: str = "") -> dict[str, Any]:
    """Build redacted notification payload for Feishu, WeCom, Telegram, or generic Webhook."""
    clean_title = _redact_secrets(title)[:120]
    clean_summary = _redact_secrets(summary)[:600]
    if kind == "feishu":
        body: dict[str, Any] = {
            "msg_type": "interactive",
            "card": {
                "header": {"title": {"tag": "plain_text", "content": clean_title}, "template": "blue"},
                "elements": [
                    {"tag": "div", "text": {"tag": "lark_md", "content": f"{clean_summary}\n\nAllowed: `{', '.join(actions)}`"}},
                    {"tag": "action", "actions": [{"tag": "button", "text": {"tag": "plain_text", "content": "Open Approval Card"}, "type": "primary", "url": approve_url}]},
                ],
            },
        }
        return body
    if kind == "wecom":
        return {
            "msgtype": "markdown",
            "markdown": {
                "content": f"### {clean_title}\n{clean_summary}\n\n> Actions: `{', '.join(actions)}`\n> [Open Single-Use Approval Card]({approve_url})"
            },
        }
    if kind == "telegram":
        return {
            "chat_id": secret or "",
            "text": f"*{clean_title}*\n{clean_summary}\n\nActions: {', '.join(actions)}\n{approve_url}",
            "parse_mode": "Markdown",
        }
    return {
        "event": "allharness.remote_approval",
        "title": clean_title,
        "summary": clean_summary,
        "allowedActions": actions,
        "approvalUrl": approve_url,
    }


def _send_webhook(endpoint: str, payload: dict[str, Any], *, timeout: float = 5.0) -> dict[str, Any]:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=raw,
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "AllHarness-RemoteApproval/0.3"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"ok": 200 <= resp.status < 300, "status": int(resp.status)}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"ok": False, "error": _redact_secrets(str(exc))}


def create_request(
    board: Any,
    *,
    target_type: str,
    target_id: str,
    summary: str,
    allowed_actions: list[str] | None = None,
    ttl_sec: int = 900,
    push: bool = True,
) -> dict[str, Any]:
    ensure_schema(board.storage)
    actions = [a for a in (allowed_actions or ["approve_permission", "deny_permission"]) if a in ALLOWED_ACTIONS]
    if not actions:
        raise ValueError("No valid allowed_actions specified")
    ttl = max(60, min(86_400, int(ttl_sec or 900)))
    now = time.time()
    exp = now + ttl
    req_id = f"apr_{secrets.token_hex(8)}"
    raw_token = secrets.token_urlsafe(32)
    key = _signing_key(board.storage)
    t_hash = _token_hash(raw_token)
    t_mac = _token_mac(key, req_id, exp, raw_token)
    clean_summary = _redact_secrets(str(summary or f"{target_type} #{target_id}"))[:800]

    with board.storage._db_lock:
        board.storage.conn.execute(
            """
            INSERT INTO remote_approval_requests(
                id, target_type, target_id, summary, allowed_actions_json,
                token_hash, token_hmac, status, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
            """,
            (req_id, str(target_type), str(target_id), clean_summary, json.dumps(actions), t_hash, t_mac, exp, now),
        )
        channels = board.storage.conn.execute("SELECT * FROM remote_approval_channels WHERE enabled=1").fetchall()
        board.storage.conn.commit()

    gw = str(getattr(board, "gateway_url", "") or "http://127.0.0.1:8790").rstrip("/")
    first_pub = next((str(c["public_base_url"] or "").rstrip("/") for c in channels if str(c["public_base_url"] or "").strip()), "")
    base_url = first_pub or gw
    approve_url = f"{base_url}/_board/approve/{req_id}?t={raw_token}"

    deliveries: list[dict[str, Any]] = []
    if push:
        for ch in channels:
            payload = build_channel_payload(
                ch["kind"],
                title=f"AllHarness Approval · {target_type} #{target_id}",
                summary=clean_summary,
                approve_url=approve_url,
                actions=actions,
                secret=ch["secret_token"],
            )
            deliveries.append({"channelId": int(ch["id"]), "name": ch["name"], **_send_webhook(ch["endpoint_url"], payload)})

    return {
        "ok": True,
        "id": req_id,
        "targetType": str(target_type),
        "targetId": str(target_id),
        "allowedActions": actions,
        "expiresAt": exp,
        "approvalUrl": approve_url,
        "token": raw_token,
        "deliveries": deliveries,
    }


def list_requests(storage: Any, *, limit: int = 40) -> list[dict[str, Any]]:
    ensure_schema(storage)
    now = time.time()
    lim = max(1, min(200, int(limit or 40)))
    with storage._db_lock:
        storage.conn.execute(
            "UPDATE remote_approval_requests SET status='expired' WHERE status='pending' AND expires_at < ?",
            (now,),
        )
        rows = storage.conn.execute(
            "SELECT * FROM remote_approval_requests ORDER BY created_at DESC LIMIT ?",
            (lim,),
        ).fetchall()
        storage.conn.commit()
    out = []
    for r in rows:
        try:
            acts = json.loads(r["allowed_actions_json"] or "[]")
        except Exception:
            acts = []
        out.append({
            "id": r["id"],
            "targetType": r["target_type"],
            "targetId": r["target_id"],
            "summary": r["summary"],
            "allowedActions": acts,
            "status": r["status"],
            "expiresAt": r["expires_at"],
            "decidedAction": r["decided_action"],
            "decidedBy": r["decided_by"],
            "decidedNote": r["decided_note"],
            "decidedAt": r["decided_at"],
            "createdAt": r["created_at"],
        })
    return out


def revoke_request(storage: Any, request_id: str) -> dict[str, Any]:
    ensure_schema(storage)
    with storage._db_lock:
        cur = storage.conn.execute(
            "UPDATE remote_approval_requests SET status='revoked' WHERE id=? AND status='pending'",
            (str(request_id),),
        )
        storage.conn.commit()
    return {"ok": True, "id": str(request_id), "revoked": cur.rowcount > 0}


def _apply_decision_effect(board: Any, target_type: str, target_id: str, action: str, actor_label: str, note: str) -> dict[str, Any]:
    tid = int(target_id) if str(target_id).isdigit() else 0
    if action in ("accept_review", "reject_review") and tid > 0:
        from . import evidence_ledger
        stage = "accepted" if action == "accept_review" else "rework"
        return evidence_ledger.advance_workflow(
            board.storage,
            task_id=tid,
            stage=stage,
            actor=actor_label,
            note=note or f"Remote decision: {action}",
        )
    if action in ("approve_permission", "deny_permission") and tid > 0 and hasattr(board, "say"):
        board.say(tid, actor_label, f"[RemoteApproval] {action}" + (f": {note}" if note else ""))
        return {"ok": True, "recorded": True}
    if action in ("pause_run", "resume_run") and tid > 0 and hasattr(board, "say"):
        board.say(tid, actor_label, f"[RemoteApproval] {action}" + (f": {note}" if note else ""))
        return {"ok": True, "recorded": True}
    return {"ok": True, "recorded": True}


def decide(
    board: Any,
    request_id: str,
    raw_token: str,
    action: str,
    *,
    actor_label: str = "remote-approver",
    note: str = "",
) -> tuple[int, dict[str, Any]]:
    ensure_schema(board.storage)
    act = str(action or "").strip()
    if act not in ALLOWED_ACTIONS:
        return 400, {"ok": False, "error": f"Action '{act}' is not in the remote approval allowlist"}
    tok = str(raw_token or "").strip()
    if not tok:
        return 403, {"ok": False, "error": "Missing approval token"}

    now = time.time()
    key = _signing_key(board.storage)
    with board.storage._db_lock:
        row = board.storage.conn.execute("SELECT * FROM remote_approval_requests WHERE id=?", (str(request_id),)).fetchone()
        if not row:
            return 404, {"ok": False, "error": "Approval request not found"}
        expected_hash = row["token_hash"]
        expected_mac = row["token_hmac"]
        if not hmac.compare_digest(_token_hash(tok), expected_hash):
            return 403, {"ok": False, "error": "Invalid approval token"}
        if row["status"] != "pending":
            return 410, {"ok": False, "error": f"Approval request already {row['status']}"}
        if float(row["expires_at"]) < now:
            board.storage.conn.execute("UPDATE remote_approval_requests SET status='expired' WHERE id=?", (row["id"],))
            board.storage.conn.commit()
            return 410, {"ok": False, "error": "Approval request expired"}
        if not hmac.compare_digest(_token_mac(key, row["id"], float(row["expires_at"]), tok), expected_mac):
            return 403, {"ok": False, "error": "Invalid approval signature"}
        try:
            allowed = json.loads(row["allowed_actions_json"] or "[]")
        except Exception:
            allowed = []
        if act not in allowed:
            return 403, {"ok": False, "error": f"Action '{act}' not permitted for this request"}

        clean_note = _redact_secrets(str(note or "").strip())[:300]
        clean_actor = _redact_secrets(str(actor_label or "remote-approver").strip())[:60]
        cur = board.storage.conn.execute(
            """
            UPDATE remote_approval_requests
            SET status='decided', decided_action=?, decided_by=?, decided_note=?, decided_at=?
            WHERE id=? AND status='pending'
            """,
            (act, clean_actor, clean_note, now, row["id"]),
        )
        board.storage.conn.commit()
        if cur.rowcount == 0:
            return 410, {"ok": False, "error": "Approval request already consumed"}

    effect = _apply_decision_effect(board, row["target_type"], row["target_id"], act, clean_actor, clean_note)
    return 200, {
        "ok": True,
        "id": row["id"],
        "action": act,
        "status": "decided",
        "effect": effect,
    }


def render_approval_page(storage: Any, request_id: str, raw_token: str) -> tuple[int, dict[str, str], bytes]:
    """Render a minimal, zero-dependency mobile-friendly approval card."""
    ensure_schema(storage)
    with storage._db_lock:
        row = storage.conn.execute("SELECT * FROM remote_approval_requests WHERE id=?", (str(request_id),)).fetchone()
    if not row:
        body = b"<!doctype html><html><body><h2>Approval request not found</h2></body></html>"
        return 404, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}, body

    try:
        actions = json.loads(row["allowed_actions_json"] or "[]")
    except Exception:
        actions = []
    safe_summary = html.escape(str(row["summary"] or ""))
    safe_id = html.escape(str(row["id"]))
    safe_status = html.escape(str(row["status"]))
    safe_tok = json.dumps(str(raw_token or ""))
    buttons = "".join(
        f'<button type="button" data-act="{html.escape(a)}" style="padding:10px 14px;border-radius:10px;border:1px solid #334155;background:#0f172a;color:#f8fafc;font-weight:600;cursor:pointer">{html.escape(a.replace("_", " ").title())}</button>'
        for a in actions
    )
    page_html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AllHarness · Remote Approval</title></head>
<body style="margin:0;background:#0b141d;color:#e2e8f0;font:14px/1.5 system-ui,sans-serif;padding:20px">
<main style="max-width:520px;margin:24px auto;padding:20px;border:1px solid rgba(148,163,184,.25);border-radius:14px;background:#111c29">
  <h2 style="margin:0 0 8px">AllHarness Approval · {safe_id}</h2>
  <div style="font-size:12px;color:#94a3b8;margin-bottom:12px">Status: <b>{safe_status}</b></div>
  <pre style="white-space:pre-wrap;background:#0b141d;padding:12px;border-radius:10px;border:1px solid rgba(148,163,184,.2)">{safe_summary}</pre>
  <input id="note" placeholder="Optional note" style="width:100%;box-sizing:border-box;margin:10px 0;padding:8px 10px;border-radius:8px;border:1px solid #334155;background:#0b141d;color:#f8fafc">
  <div id="btns" style="display:flex;gap:8px;flex-wrap:wrap">{buttons}</div>
  <div id="msg" style="margin-top:12px;font-size:13px"></div>
</main>
<script>
(function(){{
  var tok={safe_tok};
  document.getElementById('btns').addEventListener('click',function(ev){{
    var b=ev.target.closest('[data-act]'); if(!b) return;
    fetch('/_board/api/remote-approval/decide',{{
      method:'POST',headers:{{'Content-Type':'application/json'}},
      body:JSON.stringify({{id:{json.dumps(str(row["id"]))},token:tok,action:b.getAttribute('data-act'),note:document.getElementById('note').value}})
    }}).then(function(r){{return r.json().then(function(d){{
      document.getElementById('msg').textContent=r.ok?('Recorded: '+d.action):('Error: '+(d.error||r.status));
    }});}});
  }});
}})();
</script></body></html>"""
    encoded = page_html.encode("utf-8")
    return 200, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "Content-Length": str(len(encoded))}, encoded


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    from .api import _json

    if not is_local or auth.get("role") != "operator":
        return _json(403, {"ok": False, "error": "Remote approval management requires local operator authority"})

    if route == "/_board/api/remote-approval" and method in ("GET", "HEAD"):
        return _json(200, {
            "ok": True,
            "channels": list_channels(board.storage),
            "requests": list_requests(board.storage),
            "allowedActions": sorted(ALLOWED_ACTIONS),
        })

    if method == "POST":
        try:
            payload = json.loads(body or b"{}")
        except Exception:
            return _json(400, {"ok": False, "error": "Invalid JSON body"})
        if route == "/_board/api/remote-approval/channels":
            try:
                return _json(200, save_channel(board.storage, payload))
            except ValueError as exc:
                return _json(400, {"ok": False, "error": str(exc)})
        if route == "/_board/api/remote-approval/create":
            try:
                res = create_request(
                    board,
                    target_type=str(payload.get("targetType") or "task"),
                    target_id=str(payload.get("targetId") or "0"),
                    summary=str(payload.get("summary") or ""),
                    allowed_actions=payload.get("allowedActions"),
                    ttl_sec=int(payload.get("ttlSec") or 900),
                    push=bool(payload.get("push", True)),
                )
                return _json(200, res)
            except ValueError as exc:
                return _json(400, {"ok": False, "error": str(exc)})
        if route == "/_board/api/remote-approval/revoke":
            return _json(200, revoke_request(board.storage, str(payload.get("id") or "")))

    return _json(404, {"ok": False, "error": "Unknown remote-approval endpoint"})
