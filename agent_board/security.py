"""Shared transport/auth boundary helpers for AllHarness and the maintenance gateway.

The gateway often sits behind frp on the same loopback interface. TCP peer alone
cannot prove that a request is direct local traffic: an unmarked tunnel can also
arrive from 127.0.0.1. Privileged routes therefore require all three signals:
loopback TCP peer, an exact loopback/localhost Host authority, and none of the
edge/forwarding headers. Public frp deployments must either mark every public
request with the configured edge headers or deny privileged routes at the edge;
unmarked shared-loopback traffic is intentionally not treated as privileged.
"""
from __future__ import annotations

import base64
import binascii
import errno
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import time

if __package__:
    from . import env_compat
else:
    import env_compat  # type: ignore[no-redef]

FORWARDING_HEADERS = frozenset((
    env_compat.EDGE_HEADER.lower(),
    env_compat.LEGACY_EDGE_HEADER.lower(),
    "forwarded",
    "x-forwarded-for",
    "x-real-ip",
    "x-forwarded-host",
    "x-forwarded-proto",
))

_IPV4_PART = re.compile(r"^[0-9]{1,3}$")


def _header_items(headers) -> list[tuple[str, str]]:
    if not headers:
        return []
    try:
        return [(str(k).lower(), str(v)) for k, v in headers.items()]
    except AttributeError:
        return []


def header_value(headers, name: str) -> str:
    wanted = name.lower()
    for key, value in _header_items(headers):
        if key == wanted:
            return value
    return ""


def has_forwarding_headers(headers) -> bool:
    return any(key in FORWARDING_HEADERS for key, _ in _header_items(headers))


def ascii_bytes(value) -> bytes | None:
    """Return strict ASCII bytes, or None for empty/malformed/non-ASCII input.

    compare_digest on str raises for non-ASCII values; authentication must fail
    closed instead. Deployment tokens are expected to be ASCII operational keys.
    """
    if value is None:
        return None
    try:
        raw = str(value).encode("ascii")
    except (UnicodeEncodeError, ValueError):
        return None
    return raw or None


def token_equal(supplied, expected) -> bool:
    """Constant-time byte comparison that is false for empty/non-ASCII input."""
    left = ascii_bytes(supplied)
    right = ascii_bytes(expected)
    return bool(left and right and hmac.compare_digest(left, right))


_PASSWORD_HASH_ALG = "pbkdf2-sha256"
_PASSWORD_HASH_ITERATIONS = 210_000


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode((text + padding).encode("ascii"))


def hash_access_password(value: str) -> str:
    """Hash a human console password for database storage.

    The gateway is stdlib-only, so PBKDF2-HMAC-SHA256 is used instead of an
    external password-hashing dependency. The encoded string carries algorithm,
    iteration count, salt, and digest; plaintext passwords are never persisted.
    """
    raw = ascii_bytes(value)
    if raw is None:
        raise ValueError("password must be non-empty printable ASCII")
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", raw, salt, _PASSWORD_HASH_ITERATIONS)
    return f"{_PASSWORD_HASH_ALG}${_PASSWORD_HASH_ITERATIONS}${_b64encode(salt)}${_b64encode(digest)}"


def verify_access_password(value: str, encoded: str) -> bool:
    """Constant-time verification for hash_access_password() records."""
    raw = ascii_bytes(value)
    if raw is None:
        return False
    try:
        alg, iterations_s, salt_s, digest_s = str(encoded or "").split("$", 3)
        if alg != _PASSWORD_HASH_ALG:
            return False
        iterations = int(iterations_s)
        if iterations < 1 or iterations > 1_000_000:
            return False
        salt = _b64decode(salt_s)
        expected = _b64decode(digest_s)
        if not salt or not expected:
            return False
        actual = hashlib.pbkdf2_hmac("sha256", raw, salt, iterations)
        return hmac.compare_digest(actual, expected)
    except (TypeError, ValueError, binascii.Error):
        return False


def write_private_text(path, contents: str, *, encoding: str = "utf-8") -> None:
    """Atomically replace a secret-bearing text file with private permissions.

    The temporary file is created in the destination directory so os.replace stays
    on one filesystem. POSIX permissions are set before publication; Windows relies
    on the containing user-profile/state ACL. If anything fails, only the temporary
    path owned by this call is removed, never a pre-existing destination.
    """
    target = Path(path)
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    tmp = Path(tmp_name)
    fd_open = True
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding=encoding, newline="") as handle:
            fd_open = False
            handle.write(str(contents))
        os.replace(tmp, target)
        tmp = None
    finally:
        if fd_open:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp is not None:
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass


def _creation_lock_stale(lock_path: Path) -> bool:
    try:
        raw = lock_path.read_bytes()[:120]
        pid = int(raw.split(None, 1)[0])
    except (OSError, ValueError, IndexError):
        try:
            return time.time() - lock_path.stat().st_mtime > 30.0
        except OSError:
            return False
    try:
        os.kill(pid, 0)
        return False
    except PermissionError:
        return False
    except OSError:
        return True


def create_private_text_once(path, contents: str, *, encoding: str = "utf-8") -> bool:
    """Atomically create a private text file only when it does not exist.

    Returns True when this call published the file and False when an existing
    target won the race. The payload is written and fsynced under a temporary
    name, then published with a hard-link no-clobber operation so concurrent
    readers never observe a zero-length or partially written credential file.
    """
    target = Path(path)
    if target.exists() or target.is_symlink():
        return False
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    tmp = Path(tmp_name)
    fd_open = True
    created = False
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding=encoding, newline="") as handle:
            fd_open = False
            handle.write(str(contents))
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, target)
            created = True
        except FileExistsError:
            created = False
        except OSError as exc:
            recoverable = {
                errno.EINVAL, errno.ENODEV, errno.ENOSYS, getattr(errno, "ENOTSUP", errno.ENOSYS), errno.EPERM, errno.EXDEV,
            }
            if exc.errno not in recoverable:
                raise ValueError(f"could not publish {target.name} atomically: {exc}") from exc
            lock_path = target.with_name(target.name + ".create-lock")
            deadline = time.monotonic() + 3.0
            lock_fd = None
            while lock_fd is None:
                try:
                    lock_fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    if target.exists() or target.is_symlink():
                        return False
                    if _creation_lock_stale(lock_path):
                        try:
                            lock_path.unlink()
                            continue
                        except FileNotFoundError:
                            continue
                    if time.monotonic() >= deadline:
                        raise ValueError(f"{target.name} creation lock did not clear: {lock_path}") from exc
                    time.sleep(0.01)
            try:
                os.write(lock_fd, f"{os.getpid()} {time.time()}\\n".encode("ascii"))
                if target.exists() or target.is_symlink():
                    return False
                os.replace(tmp, target)
                created = True
            finally:
                try:
                    os.close(lock_fd)
                except OSError:
                    pass
                try:
                    lock_path.unlink()
                except FileNotFoundError:
                    pass
        return created
    finally:
        if fd_open:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def printable_token(value, *, min_length: int = 32) -> str:
    """Return a printable ASCII machine token, or empty when malformed/weak."""
    raw = ascii_bytes(value)
    if raw is None:
        return ""
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return ""
    if len(text) < min_length or any(ord(ch) < 33 or ord(ch) > 126 for ch in text):
        return ""
    return text


def read_private_token(path, *, min_length: int = 32) -> str:
    """Read a small ASCII token file without following symlinks."""
    target = Path(path)
    try:
        if target.is_symlink() or not target.is_file() or target.stat().st_size > 4096:
            return ""
        raw = target.read_text(encoding="ascii").strip("\r\n")
    except (OSError, UnicodeDecodeError):
        return ""
    return printable_token(raw, min_length=min_length)


def load_or_create_private_token(path, initial: str = "", *, min_length: int = 32) -> tuple[str, bool]:
    """Load a persistent machine token, atomically creating it when absent.

    Returns (token, persisted). `initial` lets a process keep already-issued
    in-memory credentials valid when the first persistent file is created.
    """
    target = Path(path)
    existing = read_private_token(target, min_length=min_length)
    if existing:
        return existing, True
    token = printable_token(initial, min_length=min_length) or secrets.token_urlsafe(36)
    try:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError:
        return token, False
    try:
        if create_private_text_once(target, token + "\n", encoding="ascii"):
            return token, True
        existing = read_private_token(target, min_length=min_length)
        if existing:
            return existing, True
    except (OSError, ValueError):
        pass
    try:
        write_private_text(target, token + "\n", encoding="ascii")
        return token, True
    except (OSError, ValueError):
        return token, False


def write_private_token(path, token: str) -> bool:
    """Rotate a machine token atomically; False means persistence failed."""
    text = printable_token(token, min_length=32)
    if not text:
        return False
    try:
        write_private_text(path, text + "\n", encoding="ascii")
        return True
    except (OSError, ValueError):
        return False


def load_revocation_map(path, now: int) -> dict[str, int]:
    """Load unexpired session-revocation digests from a small JSON file."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    rows = data.get("revoked") if isinstance(data, dict) else {}
    if not isinstance(rows, dict):
        return {}
    out: dict[str, int] = {}
    for digest, exp in list(rows.items())[:8192]:
        try:
            exp_i = int(exp)
        except (TypeError, ValueError):
            continue
        text = str(digest)
        if exp_i > now and re.fullmatch(r"[0-9a-f]{64}", text):
            out[text] = exp_i
    return out


def write_revocation_map(path, revocations: dict[str, int]) -> bool:
    """Persist session-revocation digests atomically with private permissions."""
    now = int(time.time())
    rows: dict[str, int] = {}
    for digest, exp in list((revocations or {}).items())[:4096]:
        try:
            exp_i = int(exp)
        except (TypeError, ValueError):
            continue
        text = str(digest)
        if exp_i > now and re.fullmatch(r"[0-9a-f]{64}", text):
            rows[text] = exp_i
    payload = json.dumps({"version": 1, "revoked": rows}, separators=(",", ":")) + "\n"
    try:
        write_private_text(path, payload, encoding="utf-8")
        return True
    except (OSError, ValueError):
        return False


def _ip(value):
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return None
    mapped = getattr(addr, "ipv4_mapped", None)
    return mapped or addr


def is_loopback_ip(value) -> bool:
    addr = _ip(value)
    return bool(addr and addr.is_loopback)


def _valid_ipv4_literal(host: str) -> bool:
    parts = host.split(".")
    if len(parts) != 4 or not all(_IPV4_PART.match(part) for part in parts):
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def split_host_authority(value: str) -> tuple[str, str] | None:
    """Parse HTTP Host as (host, port); reject userinfo and malformed authority."""
    text = str(value or "").strip()
    if not text or any(ch.isspace() for ch in text) or "@" in text:
        return None
    host = ""
    port = ""
    if text.startswith("["):
        end = text.find("]")
        if end <= 1:
            return None
        host = text[1:end]
        rest = text[end + 1:]
        if rest:
            if not rest.startswith(":") or not rest[1:].isdigit():
                return None
            port = rest[1:]
    else:
        if text.count(":") > 1:
            return None  # bare IPv6 is not a valid HTTP Host authority
        if ":" in text:
            host, port = text.rsplit(":", 1)
            if not port.isdigit():
                return None
        else:
            host = text
    if not host:
        return None
    return host, port


def is_loopback_host(value: str) -> bool:
    """True only for exact localhost or a loopback IP literal, with optional port."""
    parsed = split_host_authority(value)
    if not parsed:
        return False
    host, _port = parsed
    try:
        host.encode("ascii")
    except UnicodeEncodeError:
        return False
    if host.lower() == "localhost":
        return True
    if _valid_ipv4_literal(host):
        return True
    if ":" in host:
        addr = _ip(host)
        return bool(addr and addr.version == 6 and addr.is_loopback)
    return False


def direct_local_reason(peer, headers) -> str:
    if not is_loopback_ip(peer):
        return "peer-not-loopback"
    if has_forwarding_headers(headers):
        return "forwarding-headers-present"
    if not is_loopback_host(header_value(headers, "Host")):
        return "host-not-loopback"
    return "ok"


def direct_local_authority(peer, headers) -> bool:
    """Whether a request is direct loopback traffic entitled to local authority."""
    return direct_local_reason(peer, headers) == "ok"


def issue_stream_ticket(
    secret: bytes | str,
    *,
    use: str = "events",
    role: str = "viewer",
    ttl_sec: float = 60.0,
    subject: str = "",
) -> dict[str, Any]:
    """Issue a short-lived, purpose-scoped, single-use stream/WS ticket with jti (T3 Code pattern)."""
    key = secret if isinstance(secret, (bytes, bytearray)) else str(secret or "").encode("utf-8")
    if not key:
        raise ValueError("ticket signing secret must be non-empty")
    now = int(time.time())
    exp = now + max(10, min(int(ttl_sec or 60), 600))
    jti = secrets.token_hex(12)
    payload = {
        "jti": jti,
        "use": str(use or "events")[:32],
        "role": "operator" if role == "operator" else "viewer",
        "sub": str(subject or "")[:80],
        "iat": now,
        "exp": exp,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")
    b64 = _b64encode(raw)
    sig = _b64encode(hmac.new(key, b64.encode("ascii"), hashlib.sha256).digest())
    return {"ticket": f"{b64}.{sig}", "jti": jti, "use": payload["use"], "role": payload["role"], "expiresAt": exp}


def verify_stream_ticket(
    secret: bytes | str,
    ticket: str,
    *,
    expected_use: str = "events",
    consume_jti_fn=None,
) -> dict[str, Any]:
    """Verify HMAC signature, expiry, purpose scope, and optional single-use jti replay guard."""
    key = secret if isinstance(secret, (bytes, bytearray)) else str(secret or "").encode("utf-8")
    raw_tok = str(ticket or "").strip()
    if not key or "." not in raw_tok:
        return {"ok": False, "code": "invalid_ticket"}
    b64, sig = raw_tok.split(".", 1)
    expected_sig = _b64encode(hmac.new(key, b64.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig.encode("ascii", errors="ignore"), expected_sig.encode("ascii")):
        return {"ok": False, "code": "invalid_signature"}
    try:
        payload = json.loads(_b64decode(b64).decode("utf-8"))
    except Exception:
        return {"ok": False, "code": "malformed_payload"}
    if not isinstance(payload, dict):
        return {"ok": False, "code": "malformed_payload"}
    now = time.time()
    exp = float(payload.get("exp") or 0)
    if exp < now:
        return {"ok": False, "code": "ticket_expired"}
    if expected_use and str(payload.get("use") or "") != str(expected_use):
        return {"ok": False, "code": "ticket_scope_mismatch"}
    jti = str(payload.get("jti") or "")
    if not jti:
        return {"ok": False, "code": "missing_jti"}
    if consume_jti_fn is not None and not consume_jti_fn(jti, str(payload.get("use") or ""), exp):
        return {"ok": False, "code": "ticket_replayed"}
    return {"ok": True, "claims": payload}
