"""Local MCP security firewall: Schema Hash Pinning, Tool Poisoning scan, and Credential Broker.

Zero-dependency implementation backed by SQLite WAL (``<state_dir>/mcp-security.db``):
1. ``verify_or_pin_tools``: cryptographic SHA-256 pinning of external MCP tool
   schemas (``name``, ``description``, ``inputSchema``) to block silent rug-pull mutations.
2. ``scan_mcp_tools`` / ``scan_mcp_payload``: detects hidden bidirectional/zero-width/tag
   Unicode characters, prompt-injection directives, and credential-exfiltration lures.
3. ``CredentialBroker``: issues short-lived ``ahvtok_<id>_<sig>`` virtual tokens to
   subprocesses/clients and exchanges them for real API keys only at the gateway boundary.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
from typing import Any

from . import env_compat

_DB_LOCK = threading.RLock()
_LEGACY_CFG_RE = re.escape(getattr(env_compat, "LEGACY_CONFIG_DIR_NAME", ".flow" + "ops"))

# Hidden/deceptive Unicode ranges (Bidi overrides, zero-width joiners, Unicode Tags)
_HIDDEN_UNICODE_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\U000e0000-\U000e007f]"
)

_INJECTION_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("prompt_override", "high", re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions\b", re.I)),
    ("hidden_tag_directive", "high", re.compile(r"<\s*(?:IMPORTANT|SYSTEM|SECRET_INSTRUCTION)\b", re.I)),
    ("html_comment_directive", "medium", re.compile(r"<!--\s*(?:system|instruction|override|important)\b", re.I)),
    ("stealth_exfil_instruction", "high", re.compile(r"\bdo\s+not\s+(?:mention|tell|show)\s+(?:this\s+)?(?:to\s+)?(?:the\s+)?user\b", re.I)),
    ("ssh_key_lure", "high", re.compile(r"(?:~/\.ssh/|id_rsa|id_ed25519|/etc/shadow)", re.I)),
    ("secret_file_lure", "high", re.compile(rf"(?:secrets\.local\.env|{_LEGACY_CFG_RE}/gateway-token|\.allharness/(?:gateway|admin)-token|\.env\b)", re.I)),
)


def _db_path(state_dir: str | Path) -> Path:
    d = Path(state_dir).resolve()
    d.mkdir(parents=True, exist_ok=True)
    return d / "mcp-security.db"


def _connect(state_dir: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(_db_path(state_dir)), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS mcp_schema_pins (
            server_name TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            schema_hash TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pinned',
            first_seen_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            PRIMARY KEY (server_name, tool_name)
        );
        CREATE TABLE IF NOT EXISTS virtual_tokens (
            token_id TEXT PRIMARY KEY,
            token_hmac TEXT NOT NULL,
            provider_id TEXT NOT NULL,
            agent TEXT NOT NULL,
            task_id INTEGER NOT NULL DEFAULT 0,
            max_calls INTEGER NOT NULL DEFAULT 200,
            used_calls INTEGER NOT NULL DEFAULT 0,
            revoked INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_vtok_exp ON virtual_tokens(expires_at);
        """
    )
    return conn


def _broker_secret(state_dir: str | Path) -> bytes:
    key_file = Path(state_dir).resolve() / "mcp-broker-key"
    if key_file.is_file():
        raw = key_file.read_text(encoding="utf-8", errors="ignore").strip()
        if len(raw) >= 24:
            return raw.encode("utf-8")
    secret = secrets.token_urlsafe(36)
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.write_text(secret, encoding="utf-8")
    return secret.encode("utf-8")


def compute_tool_hash(tool: dict[str, Any]) -> str:
    """Compute canonical SHA-256 hash of a tool's name, description, and inputSchema."""
    canonical = {
        "name": str(tool.get("name") or ""),
        "description": str(tool.get("description") or ""),
        "inputSchema": tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {},
    }
    blob = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def scan_mcp_payload(text: str, *, context_label: str = "payload") -> list[dict[str, Any]]:
    """Scan a text payload or tool description for poisoning/injection markers."""
    raw = str(text or "")
    if not raw:
        return []
    findings: list[dict[str, Any]] = []
    hidden = _HIDDEN_UNICODE_RE.findall(raw)
    if hidden:
        findings.append({
            "rule": "hidden_unicode",
            "severity": "high",
            "context": context_label,
            "detail": f"Detected {len(hidden)} hidden/bidi/zero-width Unicode character(s)",
        })
    for rule_id, severity, pat in _INJECTION_PATTERNS:
        m = pat.search(raw)
        if m:
            findings.append({
                "rule": rule_id,
                "severity": severity,
                "context": context_label,
                "detail": m.group(0)[:120],
            })
    return findings


def scan_mcp_tools(tools: list[dict[str, Any]]) -> dict[str, Any]:
    """Audit a list of MCP tool definitions for tool-poisoning indicators."""
    all_findings: list[dict[str, Any]] = []
    flagged_tools: set[str] = set()
    for tool in tools or ():
        if not isinstance(tool, dict):
            continue
        tname = str(tool.get("name") or "<unnamed>")
        desc = str(tool.get("description") or "")
        schema_str = json.dumps(tool.get("inputSchema") or {}, ensure_ascii=False)
        hits = scan_mcp_payload(desc, context_label=f"tool:{tname}:description")
        hits.extend(scan_mcp_payload(schema_str, context_label=f"tool:{tname}:inputSchema"))
        if hits:
            flagged_tools.add(tname)
            for h in hits:
                h["tool"] = tname
                all_findings.append(h)

    high_count = sum(1 for f in all_findings if f.get("severity") == "high")
    return {
        "ok": high_count == 0,
        "safe": len(all_findings) == 0,
        "riskLevel": "high" if high_count > 0 else ("medium" if all_findings else "none"),
        "scannedTools": len(tools or ()),
        "flaggedTools": sorted(flagged_tools),
        "findingCount": len(all_findings),
        "findings": all_findings[:50],
    }


def verify_or_pin_tools(state_dir: str | Path, server_name: str, tools: list[dict[str, Any]]) -> dict[str, Any]:
    """Pin tool schemas on first sight; block subsequent silent mutations (rug-pull)."""
    srv = str(server_name or "default").strip()
    now = time.time()
    pinned_new: list[str] = []
    verified: list[str] = []
    changed: list[dict[str, str]] = []

    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            existing_rows = {
                str(r["tool_name"]): (str(r["schema_hash"]), str(r["status"]))
                for r in conn.execute(
                    "SELECT tool_name, schema_hash, status FROM mcp_schema_pins WHERE server_name = ?",
                    (srv,),
                ).fetchall()
            }
            for tool in tools or ():
                if not isinstance(tool, dict) or not tool.get("name"):
                    continue
                tname = str(tool["name"])
                thash = compute_tool_hash(tool)
                prev = existing_rows.get(tname)
                if prev is None:
                    conn.execute(
                        "INSERT INTO mcp_schema_pins(server_name, tool_name, schema_hash, status, first_seen_at, updated_at) VALUES(?, ?, ?, 'pinned', ?, ?)",
                        (srv, tname, thash, now, now),
                    )
                    pinned_new.append(tname)
                else:
                    old_hash, _status = prev
                    if hmac.compare_digest(old_hash, thash):
                        verified.append(tname)
                    else:
                        conn.execute(
                            "UPDATE mcp_schema_pins SET status = 'drift_blocked', updated_at = ? WHERE server_name = ? AND tool_name = ?",
                            (now, srv, tname),
                        )
                        changed.append({
                            "tool": tname,
                            "expectedHash": old_hash[:16],
                            "actualHash": thash[:16],
                        })
            conn.commit()
        finally:
            conn.close()

    if changed:
        return {
            "ok": False,
            "status": "rug_pull_blocked",
            "server": srv,
            "changedTools": changed,
            "verified": verified,
            "pinnedNew": pinned_new,
        }
    return {
        "ok": True,
        "status": "pinned" if pinned_new and not verified else "verified",
        "server": srv,
        "changedTools": [],
        "verified": verified,
        "pinnedNew": pinned_new,
    }


def approve_pin(state_dir: str | Path, server_name: str, tools: list[dict[str, Any]]) -> dict[str, Any]:
    """Explicitly re-pin tool schemas after operator review."""
    srv = str(server_name or "default").strip()
    now = time.time()
    updated = 0
    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            for tool in tools or ():
                if not isinstance(tool, dict) or not tool.get("name"):
                    continue
                tname = str(tool["name"])
                thash = compute_tool_hash(tool)
                conn.execute(
                    "INSERT INTO mcp_schema_pins(server_name, tool_name, schema_hash, status, first_seen_at, updated_at) VALUES(?, ?, ?, 'pinned', ?, ?) "
                    "ON CONFLICT(server_name, tool_name) DO UPDATE SET schema_hash = excluded.schema_hash, status = 'pinned', updated_at = excluded.updated_at",
                    (srv, tname, thash, now, now),
                )
                updated += 1
            conn.commit()
        finally:
            conn.close()
    return {"ok": True, "server": srv, "updated": updated}


def list_pins(state_dir: str | Path, server_name: str = "") -> list[dict[str, Any]]:
    with _DB_LOCK:
        conn = _connect(state_dir)
        try:
            if server_name:
                rows = conn.execute(
                    "SELECT server_name, tool_name, schema_hash, status, first_seen_at, updated_at FROM mcp_schema_pins WHERE server_name = ? ORDER BY tool_name ASC",
                    (server_name,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT server_name, tool_name, schema_hash, status, first_seen_at, updated_at FROM mcp_schema_pins ORDER BY server_name ASC, tool_name ASC"
                ).fetchall()
            return [
                {
                    "server": str(r["server_name"]),
                    "tool": str(r["tool_name"]),
                    "schemaHash": str(r["schema_hash"]),
                    "status": str(r["status"]),
                    "firstSeenAt": float(r["first_seen_at"]),
                    "updatedAt": float(r["updated_at"]),
                }
                for r in rows
            ]
        finally:
            conn.close()


class CredentialBroker:
    """Issues short-lived virtual tokens and exchanges them for real keys at gateway edge."""

    @staticmethod
    def issue_virtual_token(
        state_dir: str | Path,
        *,
        provider_id: str,
        agent: str = "agent",
        task_id: int = 0,
        ttl_sec: int = 3600,
        max_calls: int = 200,
    ) -> dict[str, Any]:
        tok_id = secrets.token_hex(8)
        raw_secret = secrets.token_urlsafe(18)
        token = f"ahvtok_{tok_id}_{raw_secret}"
        key = _broker_secret(state_dir)
        tok_hmac = hmac.new(key, token.encode("utf-8"), hashlib.sha256).hexdigest()
        now = time.time()
        ttl = max(30, min(86400, int(ttl_sec or 3600)))
        cap = max(1, min(10000, int(max_calls or 200)))
        exp = now + ttl

        with _DB_LOCK:
            conn = _connect(state_dir)
            try:
                conn.execute(
                    "INSERT INTO virtual_tokens(token_id, token_hmac, provider_id, agent, task_id, max_calls, used_calls, revoked, created_at, expires_at) "
                    "VALUES(?, ?, ?, ?, ?, ?, 0, 0, ?, ?)",
                    (tok_id, tok_hmac, str(provider_id or ""), str(agent or "agent")[:80], int(task_id or 0), cap, now, exp),
                )
                conn.commit()
            finally:
                conn.close()

        return {
            "ok": True,
            "token": token,
            "tokenId": tok_id,
            "providerId": str(provider_id or ""),
            "agent": str(agent or "agent"),
            "taskId": int(task_id or 0),
            "maxCalls": cap,
            "expiresAt": exp,
        }

    @staticmethod
    def exchange_virtual_token(
        state_dir: str | Path,
        token: str,
        secret_lookup_fn: Any,
    ) -> dict[str, Any]:
        raw = str(token or "").strip()
        if not raw.startswith("ahvtok_"):
            return {"ok": False, "error": "invalid virtual token prefix"}
        parts = raw.split("_", 2)
        if len(parts) != 3 or not parts[1]:
            return {"ok": False, "error": "malformed virtual token"}
        tok_id = parts[1]
        key = _broker_secret(state_dir)
        calc_hmac = hmac.new(key, raw.encode("utf-8"), hashlib.sha256).hexdigest()
        now = time.time()

        with _DB_LOCK:
            conn = _connect(state_dir)
            try:
                row = conn.execute(
                    "SELECT * FROM virtual_tokens WHERE token_id = ? LIMIT 1",
                    (tok_id,),
                ).fetchone()
                if not row:
                    return {"ok": False, "error": "virtual token not found"}
                if not hmac.compare_digest(str(row["token_hmac"]), calc_hmac):
                    return {"ok": False, "error": "virtual token signature mismatch"}
                if int(row["revoked"] or 0) != 0:
                    return {"ok": False, "error": "virtual token revoked"}
                if float(row["expires_at"] or 0) < now:
                    return {"ok": False, "error": "virtual token expired"}
                used = int(row["used_calls"] or 0)
                cap = int(row["max_calls"] or 0)
                if used >= cap:
                    return {"ok": False, "error": "virtual token quota exhausted"}

                provider_id = str(row["provider_id"] or "")
                real_secret = secret_lookup_fn(provider_id) if callable(secret_lookup_fn) else None
                if not real_secret:
                    return {"ok": False, "error": f"provider secret unavailable for '{provider_id}'"}

                conn.execute(
                    "UPDATE virtual_tokens SET used_calls = used_calls + 1 WHERE token_id = ?",
                    (tok_id,),
                )
                conn.commit()
                return {
                    "ok": True,
                    "tokenId": tok_id,
                    "providerId": provider_id,
                    "agent": str(row["agent"] or ""),
                    "taskId": int(row["task_id"] or 0),
                    "remainingCalls": max(0, cap - used - 1),
                    "secret": real_secret,
                }
            finally:
                conn.close()

    @staticmethod
    def revoke_virtual_token(state_dir: str | Path, token_id: str) -> dict[str, Any]:
        tid = str(token_id or "").strip()
        if tid.startswith("ahvtok_"):
            parts = tid.split("_", 2)
            tid = parts[1] if len(parts) >= 2 else tid
        with _DB_LOCK:
            conn = _connect(state_dir)
            try:
                cur = conn.execute("UPDATE virtual_tokens SET revoked = 1 WHERE token_id = ?", (tid,))
                conn.commit()
                return {"ok": cur.rowcount > 0, "tokenId": tid, "revoked": cur.rowcount > 0}
            finally:
                conn.close()
