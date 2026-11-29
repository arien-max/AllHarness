"""Shared transport/auth boundary helpers for AgentMux and the maintenance gateway.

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
import hashlib
import hmac
import ipaddress
import os
from pathlib import Path
import re
import tempfile

FORWARDING_HEADERS = frozenset((
    "x-flowops-edge",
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
