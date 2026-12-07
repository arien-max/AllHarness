"""ACP Registry discovery, distribution resolution, and verified binary installation.

The registry is an optional capability source: when the network or CDN is down the
gateway keeps running with the last cached copy (or without registry entries).
Only Python stdlib is used so the standalone AllHarness package remains zero-dep.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform as _platform
import re
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

REGISTRY_URL = os.environ.get(
    "ACP_REGISTRY_URL",
    "https://cdn.agentclientprotocol.com/registry/v1/latest/registry.json",
)
CACHE_TTL_SEC = float(os.environ.get("ACP_REGISTRY_CACHE_TTL", str(6 * 3600)) or 6 * 3600)
FETCH_TIMEOUT_SEC = float(os.environ.get("ACP_REGISTRY_FETCH_TIMEOUT", "8") or 8)
USER_AGENT = "AllHarness-ACP-Registry/0.2"
_MEM_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]+")


class RegistryError(RuntimeError):
    pass


def _safe_name(value: str) -> str:
    return _SAFE_ID.sub("-", str(value or "").strip())[:120] or "agent"


def platform_key(system: str = "", machine: str = "") -> str:
    sys_name = str(system or _platform.system()).strip().lower()
    mach = str(machine or _platform.machine()).strip().lower()
    if mach in ("amd64", "x64", "x86-64"):
        mach = "x86_64"
    elif mach in ("arm64", "aarch64"):
        mach = "aarch64"
    if sys_name.startswith("win"):
        os_part = "windows"
    elif sys_name == "darwin":
        os_part = "darwin"
    elif sys_name == "linux":
        os_part = "linux"
    else:
        os_part = sys_name or "unknown"
    if mach not in ("x86_64", "aarch64"):
        mach = "x86_64" if "64" in mach else mach or "x86_64"
    libc = str((_platform.libc_ver() or ("", ""))[0]).lower() if os_part == "linux" else ""
    suffix = "-musl" if libc.startswith("musl") else ""
    return f"{os_part}-{mach}{suffix}"


def _agent_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows = data.get("agents") if isinstance(data, dict) else []
    if isinstance(rows, dict):
        return [dict(v, id=k) for k, v in rows.items() if isinstance(v, dict)]
    return [dict(x) for x in rows or [] if isinstance(x, dict) and x.get("id")]


def _read_cache(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) and isinstance(data.get("agents"), list) else None


def _write_cache(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp_name, path)
    finally:
        try:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        except OSError:
            pass


def _fetch_registry(url: str = REGISTRY_URL) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_SEC) as resp:
        raw = resp.read(2_000_000)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("agents"), list):
        raise RegistryError("ACP registry response is not a valid registry object")
    return data


def load_registry(
    cache_dir: str | Path,
    *,
    refresh: bool = False,
    ttl: float = CACHE_TTL_SEC,
    fetcher: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Load registry with memory + file cache; never hard-fail gateway discovery."""
    root = Path(cache_dir)
    cache_file = root / "registry.json"
    key = str(root.resolve()) if root.exists() else str(root)
    now = time.time()
    if not refresh and key in _MEM_CACHE and now - _MEM_CACHE[key][0] < min(ttl, 300):
        return dict(_MEM_CACHE[key][1])

    cached = _read_cache(cache_file)
    cache_age = now - cache_file.stat().st_mtime if cache_file.exists() else 10**12
    if cached is not None and not refresh and cache_age < ttl:
        out = {**cached, "_meta": {"source": "cache", "stale": False, "cachePath": str(cache_file)}}
        _MEM_CACHE[key] = (now, out)
        return dict(out)

    try:
        data = fetcher() if fetcher else _fetch_registry()
        _write_cache(cache_file, data)
        out = {**data, "_meta": {"source": "network", "stale": False, "cachePath": str(cache_file), "fetchedAt": now}}
    except Exception as exc:
        if cached is not None:
            out = {**cached, "_meta": {"source": "stale-cache", "stale": True, "cachePath": str(cache_file), "error": str(exc)[:300]}}
        else:
            out = {"version": "", "agents": [], "_meta": {"source": "unavailable", "stale": True, "error": str(exc)[:300]}}
    _MEM_CACHE[key] = (now, out)
    return dict(out)


def agents(data: dict[str, Any]) -> list[dict[str, Any]]:
    return _agent_rows(data)


def agent_by_id(data: dict[str, Any], registry_id: str) -> dict[str, Any] | None:
    wanted = str(registry_id or "").strip().lower()
    return next((a for a in _agent_rows(data) if str(a.get("id") or "").lower() == wanted), None)


def registry_summary(entry: dict[str, Any], distribution: dict[str, Any] | None = None) -> dict[str, Any]:
    dist = distribution or select_distribution(entry)
    return {
        "id": str(entry.get("id") or ""),
        "name": str(entry.get("name") or ""),
        "version": str(entry.get("version") or ""),
        "repository": str(entry.get("repository") or entry.get("website") or ""),
        "license": str(entry.get("license") or ""),
        "distributionType": str((dist or {}).get("type") or ""),
        "platform": str((dist or {}).get("platform") or ""),
        "integrity": "sha256" if (dist or {}).get("sha256") else "publisher-url-only",
    }


def select_distribution(entry: dict[str, Any], *, prefer: str = "auto") -> dict[str, Any] | None:
    """Select the best registry distribution for this host.

    npx/uvx are preferred for direct execution because they do not need a large
    binary install; binary remains necessary for entries such as antigravity-acp
    and cursor that do not publish package-runner distributions.
    """
    dist = entry.get("distribution") if isinstance(entry.get("distribution"), dict) else {}
    pkey = platform_key()
    binary = (dist.get("binary") or {}).get(pkey) if isinstance(dist.get("binary"), dict) else None
    rows: list[dict[str, Any]] = []
    if isinstance(binary, dict) and binary.get("archive") and binary.get("cmd"):
        rows.append({"type": "binary", "platform": pkey, **binary})
    for typ in ("npx", "uvx"):
        row = dist.get(typ)
        if isinstance(row, dict) and row.get("package"):
            rows.append({"type": typ, "platform": "any", **row})
    if not rows:
        return None
    if prefer in ("binary", "npx", "uvx"):
        return next((r for r in rows if r["type"] == prefer), None)
    # Runtime-launch preference: npx/uvx are zero-install; binary is used when
    # no package runner exists or when the caller explicitly asks for binary.
    for typ in ("npx", "uvx", "binary"):
        hit = next((r for r in rows if r["type"] == typ), None)
        if hit:
            return hit
    return rows[0]


def binary_cache_root(state_dir: str | Path) -> Path:
    return Path(state_dir) / "acp-registry" / "bin"


def _clean_cmd(cmd: str) -> str:
    text = str(cmd or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def cached_binary_path(entry: dict[str, Any], state_dir: str | Path, distribution: dict[str, Any] | None = None) -> Path:
    dist = distribution or select_distribution(entry, prefer="binary") or {}
    cmd = _clean_cmd(str(dist.get("cmd") or ""))
    parts = [p for p in cmd.split("/") if p not in ("", ".", "..")]
    rel = Path(*parts) if parts else Path(_safe_name(str(entry.get("id") or "agent")))
    return binary_cache_root(state_dir) / _safe_name(str(entry.get("id") or "agent")) / _safe_name(str(entry.get("version") or "unknown")) / str(dist.get("platform") or platform_key()) / rel


def launch_spec(entry: dict[str, Any], state_dir: str | Path, *, harness_id: str = "") -> dict[str, Any] | None:
    """Convert a registry entry to a HarnessRunner spec."""
    dist = select_distribution(entry)
    if not dist:
        return None
    rid = str(entry.get("id") or "")
    hid = str(harness_id or rid)
    typ = dist["type"]
    args = [str(x) for x in (dist.get("args") or [])]
    win_paths: list[str] = []
    if typ == "npx":
        binary, acp_args = "npx", ["--yes", str(dist["package"]), *args]
    elif typ == "uvx":
        binary, acp_args = "uvx", [str(dist["package"]), *args]
    else:
        exe_path = cached_binary_path(entry, state_dir, dist)
        binary = exe_path.name
        acp_args = args
        win_paths = [str(exe_path)]
    return {
        "id": hid,
        "label": str(entry.get("name") or rid),
        "binary": binary,
        "kind": "cli",
        "supportsExec": False,
        "supportsAcp": True,
        "acpArgs": acp_args,
        "acpEnv": {str(k): str(v) for k, v in (dist.get("env") or {}).items()} if isinstance(dist.get("env"), dict) else {},
        "defaultModel": "",
        "winPaths": win_paths,
        "description": str(entry.get("description") or f"ACP Registry agent {rid}"),
        "registryOnly": True,
        "acpRegistry": registry_summary(entry, dist),
    }


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download_once(url: str, target: Path, opener: urllib.request.OpenerDirector) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with opener.open(req, timeout=30) as resp, open(target, "wb") as out:
        while chunk := resp.read(1024 * 1024):
            out.write(chunk)


def _download(url: str, target: Path) -> None:
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        _download_once(url, target, direct)
        return
    except Exception as first_error:
        proxy = ""
        try:
            from . import cli_setup  # lazy import: registry must remain usable standalone
            proxy = cli_setup.detect_local_proxy()
        except Exception:
            proxy = ""
        if not proxy:
            raise first_error
        try:
            proxied = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
            _download_once(url, target, proxied)
        except Exception as proxy_error:
            raise RegistryError(f"direct download failed ({first_error}); proxy {proxy} failed ({proxy_error})") from proxy_error


def _safe_extract_zip(archive: Path, dest: Path) -> None:
    root = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        for member in zf.infolist():
            target = (dest / member.filename).resolve()
            if root != target and root not in target.parents:
                raise RegistryError(f"unsafe zip member: {member.filename}")
        zf.extractall(dest)


def _safe_extract_tar(archive: Path, dest: Path) -> None:
    root = dest.resolve()
    with tarfile.open(archive) as tf:
        for member in tf.getmembers():
            target = (dest / member.name).resolve()
            if root != target and root not in target.parents:
                raise RegistryError(f"unsafe tar member: {member.name}")
            if member.issym() or member.islnk():
                raise RegistryError(f"archive links are not accepted: {member.name}")
        tf.extractall(dest)


def ensure_binary_distribution(entry: dict[str, Any], state_dir: str | Path) -> dict[str, Any]:
    """Download, sha256-verify, safely extract, and return the executable path."""
    dist = select_distribution(entry, prefer="binary")
    if not dist:
        return {"ok": False, "error": "registry entry has no binary distribution for this platform"}
    expected = str(dist.get("sha256") or "").strip().lower()
    final_exe = cached_binary_path(entry, state_dir, dist)
    if final_exe.is_file():
        return {"ok": True, "path": str(final_exe), "cached": True, "sha256Verified": bool(expected)}
    payload_root = binary_cache_root(state_dir) / _safe_name(str(entry.get("id") or "agent")) / _safe_name(str(entry.get("version") or "unknown")) / str(dist.get("platform") or platform_key())
    payload_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="acp-dist-", dir=str(payload_root.parent)) as tmp_s:
        tmp = Path(tmp_s)
        archive = tmp / "archive.bin"
        try:
            _download(str(dist["archive"]), archive)
        except Exception as exc:
            return {"ok": False, "error": f"download failed: {exc}"}
        if expected:
            actual = sha256_file(archive)
            if actual.lower() != expected:
                return {"ok": False, "error": f"sha256 mismatch: expected {expected}, got {actual}"}
        extract_dir = tmp / "extract"
        extract_dir.mkdir()
        try:
            name = str(dist.get("archive") or "").lower()
            if name.endswith(".zip"):
                _safe_extract_zip(archive, extract_dir)
            elif name.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tbz2")):
                _safe_extract_tar(archive, extract_dir)
            else:
                raw = extract_dir / final_exe.name
                raw.write_bytes(archive.read_bytes())
            cmd_rel = Path(*[p for p in _clean_cmd(str(dist.get("cmd") or "")).split("/") if p])
            extracted = extract_dir / cmd_rel
            if not extracted.is_file():
                matches = [p for p in extract_dir.rglob(final_exe.name) if p.is_file()]
                extracted = matches[0] if matches else extracted
            if not extracted.is_file():
                return {"ok": False, "error": f"executable not found after extraction: {cmd_rel}"}
            for item in extract_dir.iterdir():
                target = payload_root / item.name
                if target.exists():
                    if target.is_dir():
                        import shutil
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                os.replace(item, target)
            try:
                os.chmod(final_exe, 0o755)
            except OSError:
                pass
        except Exception as exc:
            return {"ok": False, "error": f"extract/install failed: {exc}"}
    if not final_exe.is_file():
        return {"ok": False, "error": "installed payload did not contain configured command"}
    return {"ok": True, "path": str(final_exe), "cached": False, "sha256Verified": bool(expected)}


def install_hint(spec: dict[str, Any]) -> dict[str, Any]:
    reg = spec.get("acpRegistry") or {}
    typ = str(reg.get("distributionType") or "")
    docs = reg.get("repository") or "https://agentclientprotocol.com/get-started/registry"
    if typ in ("npx", "uvx"):
        return {"docs": docs, "download": "", "command": [], "canInstall": False,
                "message": "ACP Registry package-runner distribution; no separate install required"}
    if typ == "binary":
        return {"docs": docs, "download": "acp-registry", "command": ["acp-registry"], "canInstall": True,
                "message": "Download verified binary from ACP Registry"}
    return {"docs": docs, "download": "", "command": [], "canInstall": False}
