"""Standalone pairing, per-instance credentials, and runtime discovery for AllHarness."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import env_compat, security

BRAND_NAME = "AllHarness"
VERSION = env_compat.VERSION
STATE_HOME_NAME = ".allharness"
LEGACY_STATE_HOME_NAMES = (".scopebaton", ".agentmux")
DEFAULT_STANDALONE_URL = env_compat.DEFAULT_STANDALONE_URL
DEFAULT_HOST_URL = env_compat.LEGACY_HOST_URL
MAX_TOKEN_BYTES = 8192
_PRINTABLE_ASCII = re.compile(r"^[!-~]+$")


def _home_dir() -> Path:
    return Path.home()


def default_state_dir(workspace: Path | str) -> Path:
    """Return private per-workspace state directory outside the git checkout."""
    resolved = Path(workspace).expanduser().resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8", "replace")).hexdigest()[:12]
    home = _home_dir()
    preferred = home / STATE_HOME_NAME / "state" / digest
    if preferred.exists():
        return preferred
    for legacy_name in LEGACY_STATE_HOME_NAMES:
        legacy = home / legacy_name / "state" / digest
        if legacy.exists():
            return legacy
    return preferred


def host_state_dir(workspace: Path | str) -> Path:
    """Private state for the repository host gateway's operator credential.

    This intentionally differs from default_state_dir(): a standalone AllHarness
    instance and the repository maintenance gateway must never share board.db or
    machine credentials merely because they coordinate the same workspace.
    """
    base = default_state_dir(workspace)
    return base.with_name(base.name + "-host")


def instances_registry_path() -> Path:
    return _home_dir() / STATE_HOME_NAME / "instances.json"


def is_pid_alive(pid) -> bool:
    """Cross-platform same-user process liveness check (stdlib only)."""
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0:
        return False
    if pid_int == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            process_query_limited = 0x1000
            still_active = 259
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(process_query_limited, False, pid_int)
            if not handle:
                return False
            try:
                code = wintypes.DWORD()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == still_active
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid_int, 0)
        return True
    except OSError:
        return False
    except Exception:
        return True


def _ensure_private_dir(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing symlink directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "posix":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def read_private_token(path: Path | str) -> str:
    """Read an ASCII printable token file; refuse symlinks and oversized files."""
    target = Path(path)
    try:
        if target.is_symlink() or not target.is_file():
            return ""
        raw = target.read_bytes()
    except OSError:
        return ""
    if not raw or len(raw) > MAX_TOKEN_BYTES:
        return ""
    try:
        token = raw.decode("ascii").strip("\r\n")
    except UnicodeDecodeError:
        return ""
    if not token or not _PRINTABLE_ASCII.fullmatch(token):
        return ""
    return token


def _valid_loopback_gateway(url: str) -> str:
    text = str(url or "").strip().rstrip("/")
    if not text:
        return ""
    try:
        parsed = urlsplit(text)
    except ValueError:
        return ""
    if parsed.scheme.lower() != "http" or parsed.username or parsed.password or parsed.path not in ("", "/"):
        return ""
    if not parsed.netloc or not security.is_loopback_host(parsed.netloc):
        return ""
    host = parsed.hostname or ""
    if host.lower() == "localhost":
        authority = f"127.0.0.1:{parsed.port}" if parsed.port else "127.0.0.1"
    else:
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            return ""
        if not addr.is_loopback:
            return ""
        base = f"[{addr}]" if addr.version == 6 else str(addr)
        authority = f"{base}:{parsed.port}" if parsed.port else base
    return f"http://{authority}"


def _read_json_file(path: Path) -> dict:
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _norm_ws(path: Path | str) -> str:
    try:
        resolved = str(Path(path).expanduser().resolve())
    except OSError:
        resolved = str(path)
    return os.path.normcase(resolved).rstrip("\\/")


def write_runtime_descriptor(
    state_dir: Path,
    *,
    gateway_url: str,
    host: str,
    port: int,
    workspace: Path,
    pid: int | None = None,
) -> Path:
    """Persist runtime.json in state_dir and register in ~/.allharness/instances.json."""
    state_dir = Path(state_dir).resolve()
    workspace_res = Path(workspace).expanduser().resolve()
    proc_pid = int(pid or os.getpid())
    payload = {
        "brand": BRAND_NAME,
        "version": VERSION,
        "gateway": str(gateway_url).rstrip("/"),
        "host": str(host),
        "port": int(port),
        "pid": proc_pid,
        "workspace": str(workspace_res),
        "stateDir": str(state_dir),
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    runtime_path = state_dir / "runtime.json"
    security.write_private_text(runtime_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

    reg_path = instances_registry_path()
    try:
        _ensure_private_dir(reg_path.parent)
        reg = _read_json_file(reg_path)
        items = reg.get("instances") if isinstance(reg.get("instances"), dict) else {}
        cleaned: dict[str, dict] = {}
        for key, entry in items.items():
            if not isinstance(entry, dict):
                continue
            if is_pid_alive(entry.get("pid")):
                cleaned[str(key)] = entry
        cleaned[_norm_ws(workspace_res)] = payload
        security.write_private_text(
            reg_path,
            json.dumps({"version": 1, "instances": cleaned}, ensure_ascii=False, indent=2) + "\n",
        )
    except Exception:
        pass
    return runtime_path


def remove_runtime_descriptor(
    state_dir: Path,
    *,
    workspace: Path | None = None,
    pid: int | None = None,
) -> None:
    """Clean up runtime.json and registry entry for this process on shutdown."""
    proc_pid = int(pid or os.getpid())
    runtime_path = Path(state_dir) / "runtime.json"
    current = _read_json_file(runtime_path)
    if current and int(current.get("pid") or 0) == proc_pid:
        try:
            runtime_path.unlink(missing_ok=True)
        except OSError:
            pass
    reg_path = instances_registry_path()
    reg = _read_json_file(reg_path)
    items = reg.get("instances") if isinstance(reg.get("instances"), dict) else {}
    if items:
        ws_key = _norm_ws(workspace) if workspace else ""
        changed = False
        kept: dict[str, dict] = {}
        for key, entry in items.items():
            if not isinstance(entry, dict):
                changed = True
                continue
            entry_pid = int(entry.get("pid") or 0)
            if (ws_key and key == ws_key and entry_pid == proc_pid) or not is_pid_alive(entry_pid):
                changed = True
                continue
            kept[str(key)] = entry
        if changed:
            try:
                security.write_private_text(
                    reg_path,
                    json.dumps({"version": 1, "instances": kept}, ensure_ascii=False, indent=2) + "\n",
                )
            except Exception:
                pass


def prepare_standalone_console_setup(state_dir: Path, board) -> tuple[Path | None, bool]:
    """Prepare first-run console authentication for a standalone instance.

    Existing installs keep their database-backed password. A legacy plaintext
    `console-password` bootstrap file is migrated once for compatibility, but a
    fresh install no longer receives a machine-generated password: the first
    local browser session must create one explicitly.
    """
    state_dir = Path(state_dir)
    existing = board.storage.get_auth_record() if hasattr(board, "storage") else {}
    if isinstance(existing, dict):
        operator_hash = str(existing.get("operatorHash") or "")
        source = str(existing.get("source") or "")
        if operator_hash.startswith("pbkdf2-sha256$"):
            pwd_path = state_dir / "console-password"
            return (pwd_path if pwd_path.is_file() and not pwd_path.is_symlink() else None), False
        if source == "standalone-setup-pending" and not operator_hash:
            return None, False

    pwd_path = state_dir / "console-password"
    password = ""
    if pwd_path.exists() or pwd_path.is_symlink():
        password = read_private_token(pwd_path)

    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    if password:
        record = {
            "version": 1,
            "operatorHash": security.hash_access_password(password),
            "viewerHash": "",
            "createdAt": now,
            "updatedAt": now,
            "source": "standalone-bootstrap",
        }
        board.storage.save_auth_record(record)
        return pwd_path, False

    record = {
        "version": 1,
        "operatorHash": "",
        "viewerHash": "",
        "createdAt": now,
        "updatedAt": now,
        "source": "standalone-setup-pending",
    }
    board.storage.save_auth_record(record)
    return None, False


def bootstrap_standalone_console_password(state_dir: Path, board) -> tuple[Path | None, bool]:
    """Compatibility wrapper retained for older callers/tests."""
    return prepare_standalone_console_setup(state_dir, board)


def _discover_project_token_file(start_dir: Path) -> dict:
    cur = start_dir.resolve()
    if cur.is_file():
        cur = cur.parent
    while True:
        for folder in (env_compat.CONFIG_DIR_NAME, ".scopebaton", env_compat.LEGACY_CONFIG_DIR_NAME):
            candidate = cur / folder / "gateway-token"
            data = _read_json_file(candidate)
            project = str(data.get("project") or "").strip()
            token = str(data.get("token") or "").strip()
            gateway = _valid_loopback_gateway(str(data.get("gateway") or ""))
            if project and token and gateway:
                return {
                    "mode": "project",
                    "gateway": gateway,
                    "token": "",
                    "project": project,
                    "projectToken": token,
                    "projectTokenFile": str(candidate),
                    "workspace": str(cur),
                    "stateDir": "",
                    "pid": 0,
                }
        parent = cur.parent
        if parent == cur:
            return {}
        cur = parent


def _match_standalone_instance(start_dir: Path) -> dict:
    start_norm = _norm_ws(start_dir)
    reg = _read_json_file(instances_registry_path())
    items = reg.get("instances") if isinstance(reg.get("instances"), dict) else {}
    best_match: tuple[int, dict] | None = None
    for key, entry in items.items():
        if not isinstance(entry, dict):
            continue
        ws_norm = _norm_ws(entry.get("workspace") or key)
        if not ws_norm:
            continue
        if start_norm == ws_norm or start_norm.startswith(ws_norm + os.sep):
            if not is_pid_alive(entry.get("pid")):
                continue
            gateway = _valid_loopback_gateway(str(entry.get("gateway") or ""))
            state_dir = Path(str(entry.get("stateDir") or ""))
            token = read_private_token(state_dir / "admin-token") if state_dir else ""
            if gateway and token:
                score = len(ws_norm)
                if best_match is None or score > best_match[0]:
                    best_match = (score, {
                        "mode": "standalone-paired",
                        "gateway": gateway,
                        "token": token,
                        "project": "",
                        "projectToken": "",
                        "stateDir": str(state_dir),
                        "workspace": str(entry.get("workspace") or ""),
                        "pid": int(entry.get("pid") or 0),
                    })
    if best_match is not None:
        return best_match[1]

    # Fallback: walk ancestors and probe deterministic default_state_dir(ancestor)/runtime.json
    cur = start_dir.resolve()
    while True:
        sdir = default_state_dir(cur)
        rt = _read_json_file(sdir / "runtime.json")
        if rt and is_pid_alive(rt.get("pid")):
            gateway = _valid_loopback_gateway(str(rt.get("gateway") or ""))
            token = read_private_token(sdir / "admin-token")
            if gateway and token:
                return {
                    "mode": "standalone-paired",
                    "gateway": gateway,
                    "token": token,
                    "project": "",
                    "projectToken": "",
                    "stateDir": str(sdir),
                    "workspace": str(rt.get("workspace") or cur),
                    "pid": int(rt.get("pid") or 0),
                }
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return {}


def _discover_host_token(start_dir: Path) -> dict:
    cur = start_dir.resolve()
    while True:
        state_dir = host_state_dir(cur)
        token = read_private_token(state_dir / "admin-token")
        if token:
            return {
                "mode": "host",
                "gateway": DEFAULT_HOST_URL,
                "token": token,
                "project": "",
                "projectToken": "",
                "stateDir": str(state_dir),
                "workspace": str(cur),
                "pid": 0,
            }
        parent = cur.parent
        if parent == cur:
            return {}
        cur = parent


def discover_local_runtime(start_dir: str | Path = "", *, state_dir: str | Path = "") -> dict:
    """Auto-discover local AllHarness runtime & credentials (fail-closed)."""
    if state_dir:
        sdir = Path(state_dir).expanduser().resolve()
        token = read_private_token(sdir / "admin-token")
        if not token:
            return {}
        rt = _read_json_file(sdir / "runtime.json")
        gateway = _valid_loopback_gateway(str(rt.get("gateway") or "")) or DEFAULT_STANDALONE_URL
        return {
            "mode": "state-dir",
            "gateway": gateway,
            "token": token,
            "project": "",
            "projectToken": "",
            "stateDir": str(sdir),
            "workspace": str(rt.get("workspace") or ""),
            "pid": int(rt.get("pid") or 0),
        }

    env_url = env_compat.env_str("ALLHARNESS_URL", "SCOPEBATON_URL", "FLOWOPS_MAINT_URL", default="")
    env_key = env_compat.env_str("ALLHARNESS_KEY", "SCOPEBATON_KEY", "FLOWOPS_MAINT_KEY", default="")
    if env_key:
        gateway = _valid_loopback_gateway(env_url) or DEFAULT_HOST_URL
        return {
            "mode": "env",
            "gateway": gateway,
            "token": env_key.strip(),
            "project": "",
            "projectToken": "",
            "stateDir": "",
            "workspace": "",
            "pid": 0,
        }

    base_dir = Path(start_dir or os.getcwd()).expanduser().resolve()
    if base_dir.is_file():
        base_dir = base_dir.parent

    proj = _discover_project_token_file(base_dir)
    if proj:
        return proj

    paired = _match_standalone_instance(base_dir)
    if paired:
        return paired

    host = _discover_host_token(base_dir)
    if host:
        return host

    return {}


_JTI_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS used_ticket_jtis (
    jti TEXT PRIMARY KEY,
    purpose TEXT NOT NULL DEFAULT '',
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_used_jti_exp ON used_ticket_jtis(expires_at);
"""


def consume_ticket_jti(storage: Any, jti: str, purpose: str, expires_at: float) -> bool:
    """Atomically record a single-use ticket jti; returns False if already consumed (replayed)."""
    if storage is None or not hasattr(storage, "conn") or not jti:
        return False
    now = time.time()
    with storage._db_lock:
        for stmt in _JTI_SCHEMA_SQL.split(";"):
            s = stmt.strip()
            if s:
                storage.conn.execute(s)
        with storage.conn:
            storage.conn.execute("DELETE FROM used_ticket_jtis WHERE expires_at < ?", (now,))
            cur = storage.conn.execute(
                "INSERT OR IGNORE INTO used_ticket_jtis(jti, purpose, expires_at) VALUES (?, ?, ?)",
                (str(jti), str(purpose or "")[:32], float(expires_at or (now + 60.0))),
            )
            return int(cur.rowcount or 0) > 0


def dispatch_ticket_route(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    if route == "/_board/api/pairing/stream-ticket" and method == "POST":
        if not auth or auth.get("role") not in ("operator", "viewer"):
            err = json.dumps({"ok": False, "error": "authenticated session required"}).encode("utf-8")
            return (
                403,
                {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err))},
                err,
            )
        from . import api, security
        data = json.loads(body or b"{}") if body else {}
        use = str(data.get("use") or "events")[:32]
        ttl = max(10.0, min(float(data.get("ttlSec") or 60.0), 300.0))
        role = "operator" if (is_local and auth.get("role") == "operator") else "viewer"
        secret = api._session_key(board)
        issued = security.issue_stream_ticket(secret, use=use, role=role, ttl_sec=ttl, subject=str(auth.get("actor") or ""))
        out = json.dumps({"ok": True, **issued}, ensure_ascii=False).encode("utf-8")
        return (
            200,
            {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(out))},
            out,
        )
    return None
