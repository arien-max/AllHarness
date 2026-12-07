"""Pluggable execution sandbox backend for gateway-verified commands.

Default backend is ``local`` with sensitive host credential stripping
(``OPENAI_API_KEY``, ``ANTHROPIC_API_KEY``, ``ALLHARNESS_KEY``, etc.).
When ``docker``, ``podman``, ``bwrap`` (Bubblewrap), or ``wsl`` is installed
and requested, builds hardened container/namespace isolation arguments.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETECT_LOCK = threading.Lock()
_DETECT_CACHE: tuple[float, dict[str, Any]] | None = None
_DETECT_TTL_SEC = 30.0

_DEFAULT_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "SYSTEMROOT",
    "COMSPEC",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "PYTHONPATH",
    "PYTHONIOENCODING",
    "VIRTUAL_ENV",
    "NODE_ENV",
)

_SENSITIVE_ENV_PREFIXES: tuple[str, ...] = (
    "OPENAI_",
    "ANTHROPIC_",
    "GEMINI_API",
    "DEEPSEEK_",
    "ALLHARNESS_KEY",
    "ALLHARNESS_VIEW_KEY",
    "FLOWOPS_MAINT_KEY",
    "FLOWOPS_BOARD_VIEW_KEY",
    "AWS_SECRET",
    "AWS_SESSION_TOKEN",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "GITLAB_TOKEN",
)


def sanitize_subprocess_env(
    base_env: dict[str, str] | None = None,
    *,
    allowlist: tuple[str, ...] = _DEFAULT_ENV_ALLOWLIST,
    extra_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Strip host API keys and secrets while preserving runtime essentials."""
    src = dict(os.environ if base_env is None else base_env)
    allowed = {k.upper() for k in allowlist}
    clean: dict[str, str] = {}
    for k, v in src.items():
        ku = k.upper()
        if any(ku.startswith(pref) for pref in _SENSITIVE_ENV_PREFIXES):
            continue
        if ku in allowed:
            clean[k] = v
    if extra_env:
        for k, v in extra_env.items():
            clean[str(k)] = str(v)
    return clean


def _probe_cmd(cmd: list[str], timeout: float = 3.0) -> bool:
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def detect_backends(*, force: bool = False) -> dict[str, Any]:
    """Detect available execution sandbox backends with a 30s TTL cache."""
    global _DETECT_CACHE
    now = time.monotonic()
    with _DETECT_LOCK:
        if not force and _DETECT_CACHE is not None and (now - _DETECT_CACHE[0]) < _DETECT_TTL_SEC:
            return dict(_DETECT_CACHE[1])

    docker_bin = shutil.which("docker") or ""
    podman_bin = shutil.which("podman") or ""
    bwrap_bin = shutil.which("bwrap") or ""
    wsl_bin = shutil.which("wsl") or "" if os.name == "nt" else ""

    backends = {
        "local": {"available": True, "isolation": "env-sanitized-subprocess", "binary": ""},
        "docker": {"available": bool(docker_bin) and _probe_cmd([docker_bin, "version", "--format", "{{.Server.Version}}"]), "isolation": "container", "binary": docker_bin},
        "podman": {"available": bool(podman_bin) and _probe_cmd([podman_bin, "--version"]), "isolation": "rootless-container", "binary": podman_bin},
        "bwrap": {"available": bool(bwrap_bin), "isolation": "linux-namespace", "binary": bwrap_bin},
        "wsl": {"available": bool(wsl_bin), "isolation": "wsl2-vm", "binary": wsl_bin},
    }
    recommended = "docker" if backends["docker"]["available"] else (
        "podman" if backends["podman"]["available"] else (
            "bwrap" if backends["bwrap"]["available"] else "local"
        )
    )
    res = {"ok": True, "backends": backends, "recommended": recommended}
    with _DETECT_LOCK:
        _DETECT_CACHE = (now, res)
    return dict(res)


def build_sandbox_argv(
    argv: list[str],
    cwd: Path,
    *,
    backend: str = "local",
    network: str = "none",
    image: str = "python:3.11-slim",
    extra_ro_mounts: list[Path] | None = None,
) -> tuple[list[str], str]:
    """Build wrapped command argv for the requested sandbox backend."""
    kind = str(backend or "local").strip().lower()
    net = "bridge" if str(network or "none").strip().lower() == "bridge" else "none"
    work_dir = Path(cwd).resolve()

    if kind in ("docker", "podman"):
        cli = shutil.which(kind) or kind
        cmd = [
            cli,
            "run",
            "--rm",
            "--network",
            net,
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=256",
            "-v",
            f"{work_dir}:/workspace",
            "-w",
            "/workspace",
        ]
        for m in extra_ro_mounts or ():
            mp = Path(m).resolve()
            if mp.exists():
                cmd.extend(["-v", f"{mp}:{mp}:ro"])
        cmd.append(image)
        cmd.extend(argv)
        return cmd, kind

    if kind == "bwrap":
        cli = shutil.which("bwrap") or "bwrap"
        cmd = [
            cli,
            "--ro-bind",
            "/",
            "/",
            "--bind",
            str(work_dir),
            str(work_dir),
            "--die-with-parent",
        ]
        if net == "none":
            cmd.append("--unshare-net")
        cmd.extend(["--chdir", str(work_dir), *argv])
        return cmd, "bwrap"

    return list(argv), "local"


def execute_sandboxed(
    argv: list[str],
    cwd: Path | str,
    *,
    backend: str = "local",
    network: str = "none",
    timeout_sec: int = 120,
    extra_ro_mounts: list[Path] | None = None,
    image: str = "python:3.11-slim",
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Execute ``argv`` inside the requested sandbox backend with sanitized env."""
    work_dir = Path(cwd).expanduser().resolve()
    if not work_dir.is_dir():
        return {"ok": False, "error": f"cwd does not exist: {work_dir}", "exitCode": -1, "backend": backend}

    kind = str(backend or "local").strip().lower()
    if kind not in ("local", "docker", "podman", "bwrap"):
        return {"ok": False, "error": f"unsupported sandbox backend: {kind}", "exitCode": -1, "backend": kind}

    if kind != "local":
        avail = detect_backends()["backends"].get(kind, {}).get("available")
        if not avail:
            return {"ok": False, "error": f"sandbox backend '{kind}' is not available on this host", "exitCode": -1, "backend": kind}

    wrapped_argv, used_backend = build_sandbox_argv(
        argv,
        work_dir,
        backend=kind,
        network=network,
        image=image,
        extra_ro_mounts=extra_ro_mounts,
    )
    clean_env = sanitize_subprocess_env(extra_env=extra_env)

    t0 = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            wrapped_argv,
            cwd=str(work_dir),
            env=clean_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(5, min(600, int(timeout_sec or 120))),
            creationflags=_CREATE_NO_WINDOW,
        )
        exit_code = int(proc.returncode)
        combined = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = -1
        out_s = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else str(exc.stdout or "")
        err_s = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else str(exc.stderr or "")
        combined = f"[timeout after {timeout_sec}s]\n{out_s}\n{err_s}".strip()
    except OSError as exc:
        return {"ok": False, "error": f"failed to execute command: {exc}", "exitCode": -1, "backend": used_backend}

    duration_ms = int((time.monotonic() - t0) * 1000)
    return {
        "ok": True,
        "backend": used_backend,
        "network": network,
        "exitCode": exit_code,
        "passed": (exit_code == 0) and not timed_out,
        "timedOut": timed_out,
        "durationMs": duration_ms,
        "output": combined,
    }
