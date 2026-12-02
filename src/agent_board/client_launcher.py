"""Host IDE, terminal, and clipboard launcher for Agent Board Gateway (stdlib-only)."""
from __future__ import annotations

import csv
import ctypes
import glob
import io
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import cli_setup
from .cli_chat_driver import interactive_permission_args

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010) if os.name == "nt" else 0
_DETACHED_PROCESS = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) if os.name == "nt" else 0
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) if os.name == "nt" else 0

IDE_SPECS: dict[str, dict[str, Any]] = {
    "antigravity": {
        "label": "Antigravity",
        "processes": ("antigravity.exe", "antigravity"),
        "binaries": ("antigravity",),
        "winHints": (
            r"%LOCALAPPDATA%\Programs\antigravity\Antigravity.exe",
            r"%ProgramFiles%\Antigravity\Antigravity.exe",
            r"D:\app\Antigravity\Antigravity.exe",
        ),
    },
    "cursor": {
        "label": "Cursor",
        "processes": ("cursor.exe", "cursor"),
        "binaries": ("cursor",),
        "winHints": (
            r"%LOCALAPPDATA%\Programs\cursor\Cursor.exe",
            r"%LOCALAPPDATA%\Programs\Cursor\Cursor.exe",
            r"%ProgramFiles%\Cursor\Cursor.exe",
            r"D:\app\Cursor\Cursor.exe",
        ),
    },
    "windsurf": {
        "label": "Windsurf",
        "processes": ("windsurf.exe", "windsurf"),
        "binaries": ("windsurf",),
        "winHints": (
            r"%LOCALAPPDATA%\Programs\Windsurf\Windsurf.exe",
            r"%ProgramFiles%\Windsurf\Windsurf.exe",
            r"D:\app\Windsurf\Windsurf.exe",
        ),
    },
    "trae": {
        "label": "Trae",
        "processes": ("trae.exe", "trae"),
        "binaries": ("trae",),
        "winHints": (
            r"%LOCALAPPDATA%\Programs\Trae\Trae.exe",
            r"%ProgramFiles%\Trae\Trae.exe",
            r"D:\app\Trae\Trae.exe",
        ),
    },
    "workbuddy": {
        "label": "WorkBuddy",
        "processes": ("workbuddy.exe", "workbuddyai.exe", "workbuddy"),
        "binaries": ("workbuddy",),
        "winHints": (
            r"D:\app\WorkBuddy\WorkBuddy.exe",
            r"D:\workAI\WorkBuddyAI\WorkBuddyAI.exe",
            r"%LOCALAPPDATA%\Programs\WorkBuddy\WorkBuddy.exe",
            r"%ProgramFiles%\WorkBuddy\WorkBuddy.exe",
        ),
    },
    "codebuddy": {
        "label": "CodeBuddy",
        "processes": ("codebuddy.exe", "codebuddy"),
        "binaries": ("codebuddy",),
        "winHints": (
            r"D:\app\CodeBuddy\CodeBuddy.exe",
            r"%LOCALAPPDATA%\Programs\CodeBuddy\CodeBuddy.exe",
            r"%ProgramFiles%\CodeBuddy\CodeBuddy.exe",
        ),
    },
    "idea": {
        "label": "IntelliJ IDEA",
        "processes": ("idea64.exe", "idea.exe", "idea"),
        "binaries": ("idea64", "idea"),
        "winHints": (
            r"D:\app\IntelliJ IDEA*\bin\idea64.exe",
            r"%ProgramFiles%\JetBrains\IntelliJ IDEA*\bin\idea64.exe",
            r"%LOCALAPPDATA%\Programs\IntelliJ IDEA*\bin\idea64.exe",
            r"%LOCALAPPDATA%\JetBrains\Toolbox\apps\IDEA-U\*\*\bin\idea64.exe",
            r"%LOCALAPPDATA%\JetBrains\Toolbox\apps\IDEA-C\*\*\bin\idea64.exe",
        ),
    },
}


def running_process_names() -> set[str]:
    """Return lowercased executable names of currently running host processes."""
    try:
        if os.name == "nt":
            res = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode != 0:
                return set()
            names: set[str] = set()
            for row in csv.reader(io.StringIO(res.stdout or "")):
                if row and row[0].strip():
                    names.add(row[0].strip().lower())
            return names
        res = subprocess.run(
            ["ps", "-eo", "comm="],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
        )
        if res.returncode != 0:
            return set()
        return {Path(line.strip()).name.lower() for line in (res.stdout or "").splitlines() if line.strip()}
    except Exception:
        return set()


def resolve_ide_executable(harness_id: str, configured_path: str = "") -> str:
    """Resolve an IDE executable path from explicit config, hints, PATH, or App Paths."""
    hid = str(harness_id or "").strip().lower()
    if configured_path:
        valid = cli_setup.valid_executable(configured_path.strip())
        if valid:
            return valid

    spec = IDE_SPECS.get(hid) or {}
    for hint in spec.get("winHints") or ():
        expanded = os.path.expanduser(os.path.expandvars(str(hint)))
        if "*" in expanded or "?" in expanded:
            for cand in sorted(glob.glob(expanded), reverse=True):
                valid = cli_setup.valid_executable(cand)
                if valid:
                    return valid
        else:
            valid = cli_setup.valid_executable(expanded)
            if valid:
                return valid

    for binary in spec.get("binaries") or ():
        resolved = cli_setup.resolve_cli(binary)
        if resolved:
            return resolved

    if os.name == "nt":
        for proc_name in spec.get("processes") or ():
            stem = Path(proc_name).stem
            reg_path = cli_setup._registered_path(stem)
            if reg_path:
                return reg_path

    return ""


def detect_ide_status(
    harness_id: str,
    configured_path: str = "",
    running_procs: set[str] | None = None,
) -> dict[str, Any]:
    """Detect whether an IDE is currently running and resolve its executable."""
    hid = str(harness_id or "").strip().lower()
    spec = IDE_SPECS.get(hid) or {}
    procs = running_procs if running_procs is not None else running_process_names()
    matched = ""
    for pname in spec.get("processes") or ():
        if pname.lower() in procs:
            matched = pname
            break
    exe = resolve_ide_executable(hid, configured_path=configured_path)
    return {
        "running": bool(matched),
        "matchedProcess": matched,
        "executable": exe,
    }


def copy_to_host_clipboard(text: str) -> bool:
    """Copy UTF-8 text to the local host clipboard without raising."""
    if not text:
        return False
    try:
        if os.name == "nt":
            CF_UNICODETEXT = 13
            GMEM_MOVEABLE = 0x0002

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32

            kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
            kernel32.GlobalAlloc.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalUnlock.restype = ctypes.c_int
            kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
            kernel32.GlobalFree.restype = ctypes.c_void_p

            user32.OpenClipboard.argtypes = [ctypes.c_void_p]
            user32.OpenClipboard.restype = ctypes.c_int
            user32.EmptyClipboard.argtypes = []
            user32.EmptyClipboard.restype = ctypes.c_int
            user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
            user32.SetClipboardData.restype = ctypes.c_void_p
            user32.CloseClipboard.argtypes = []
            user32.CloseClipboard.restype = ctypes.c_int

            data = text.encode("utf-16-le") + b"\x00\x00"
            hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not hmem:
                return False
            ptr = kernel32.GlobalLock(hmem)
            if not ptr:
                kernel32.GlobalFree(hmem)
                return False
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                kernel32.GlobalUnlock(hmem)

            if not user32.OpenClipboard(None):
                kernel32.GlobalFree(hmem)
                return False
            try:
                user32.EmptyClipboard()
                if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
                    kernel32.GlobalFree(hmem)
                    return False
            finally:
                user32.CloseClipboard()
            return True

        for cmd in (("pbcopy",), ("wl-copy",), ("xclip", "-selection", "clipboard")):
            exe = shutil.which(cmd[0])
            if exe:
                proc = subprocess.run(
                    [exe, *cmd[1:]],
                    input=text,
                    text=True,
                    encoding="utf-8",
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                )
                if proc.returncode == 0:
                    return True
    except Exception:
        return False
    return False


def launch_ide(
    harness_id: str,
    cwd: str,
    *,
    prompt: str = "",
    configured_path: str = "",
    label: str = "",
    copy_clipboard: bool = True,
    force_open: bool = False,
) -> dict[str, Any]:
    """Copy handoff prompt to clipboard and launch the target IDE if not already open."""
    hid = str(harness_id or "").strip().lower()
    display_label = label or (IDE_SPECS.get(hid) or {}).get("label") or harness_id
    copied = copy_to_host_clipboard(prompt) if (copy_clipboard and prompt) else False
    status = detect_ide_status(hid, configured_path=configured_path)
    exe = status.get("executable") or ""

    if status.get("running") and not force_open:
        return {
            "ok": True,
            "action": "already_running",
            "running": True,
            "launched": False,
            "executable": exe,
            "matchedProcess": status.get("matchedProcess") or "",
            "cwd": cwd,
            "clipboardCopied": copied,
            "message": f"{display_label} 已在运行，已复制交接上下文与需求语句到剪贴板，请直接切换窗口粘贴使用",
        }

    if not exe:
        return {
            "ok": True,
            "action": "not_found",
            "running": bool(status.get("running")),
            "launched": False,
            "executable": "",
            "matchedProcess": status.get("matchedProcess") or "",
            "cwd": cwd,
            "clipboardCopied": copied,
            "message": f"未在本机找到 {display_label} 可执行文件，已复制交接上下文与需求语句到剪贴板；可在 Harness 中心指定路径",
        }

    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        argv = ["cmd.exe", "/c", exe, str(cwd)]
        cflags = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
    elif os.name == "nt":
        argv = [exe, str(cwd)]
        cflags = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP
    else:
        argv = [exe, str(cwd)]
        cflags = 0

    try:
        popen_kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = cflags
        else:
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(argv, **popen_kwargs)
        return {
            "ok": True,
            "action": "launched",
            "running": bool(status.get("running")),
            "launched": True,
            "pid": proc.pid,
            "executable": exe,
            "matchedProcess": status.get("matchedProcess") or "",
            "cwd": cwd,
            "clipboardCopied": copied,
            "message": f"已启动 {display_label} 并打开工作区，交接上下文与需求语句已复制到剪贴板",
        }
    except OSError as exc:
        return {
            "ok": False,
            "action": "launch_failed",
            "running": bool(status.get("running")),
            "launched": False,
            "executable": exe,
            "cwd": cwd,
            "clipboardCopied": copied,
            "error": f"启动 {display_label} 失败: {exc}",
        }


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _interactive_cli_argv(
    spec: dict[str, Any],
    model: str = "",
    permission_mode: str = "default",
) -> list[str]:
    resolved = str(spec.get("resolvedPath") or spec.get("binary") or spec.get("id") or "").strip()
    hid = str(spec.get("id") or "").strip().lower()
    args: list[str] = []
    if hid == "codex":
        if model:
            args.extend(["-m", model])
    elif hid == "devin":
        if model:
            args.extend(["--model", model])
    elif hid in ("claude-code", "codebuddy"):
        if model:
            args.extend(["--model", model])
    elif hid == "opencode":
        pass
    elif hid == "gemini-cli":
        if model:
            args.extend(["-m", model])
    elif hid == "agy":
        if model:
            args.extend(["--model", model])
    elif hid == "aider":
        if model:
            args.extend(["--model", model])
    args.extend(interactive_permission_args(hid, permission_mode, resuming=False))
    return [resolved, *args]


def open_cli_terminal(
    spec: dict[str, Any],
    cwd: str,
    runs_dir: Path,
    *,
    prompt: str = "",
    model: str = "",
    permission_mode: str = "default",
    run_id: int | None = None,
    argv_override: list[str] | None = None,
    mode: str = "chat",
) -> dict[str, Any]:
    """Open a visible host terminal running the interactive CLI (chat handoff or login)."""
    is_login = str(mode or "").strip().lower() == "login"
    resolved = str(spec.get("resolvedPath") or spec.get("binary") or "").strip()
    if not resolved and not argv_override:
        return {"ok": False, "error": f"{spec.get('label') or spec.get('id')} 可执行文件未找到"}

    runs_dir = Path(runs_dir)
    runs_dir.mkdir(parents=True, exist_ok=True)
    suffix = str(run_id) if run_id is not None else str(int(time.time()))
    prompt_file = ""
    copied = False
    if not is_login:
        pf_path = runs_dir / f"terminal-prompt-{suffix}.md"
        prompt_text = str(prompt or "")
        pf_path.write_text(prompt_text, encoding="utf-8")
        prompt_file = str(pf_path)
        copied = copy_to_host_clipboard(prompt_text) if prompt_text else False

    argv = list(argv_override) if argv_override else _interactive_cli_argv(
        spec,
        model=model,
        permission_mode=permission_mode,
    )
    exe = argv[0]
    cli_args = argv[1:]
    preview = " ".join(f'"{a}"' if " " in a else a for a in argv)

    if os.name == "nt":
        script_prefix = "launch-login-" if is_login else "launch-terminal-"
        script_path = runs_dir / f"{script_prefix}{suffix}.ps1"
        args_expr = " ".join(_ps_quote(a) for a in cli_args)
        invoke_line = f"& {_ps_quote(exe)}" + (f" {args_expr}" if args_expr else "")
        label = str(spec.get("label") or spec.get("id") or "CLI")
        if is_login:
            ps_lines = [
                f"Set-Location -LiteralPath {_ps_quote(str(cwd))}",
                f"Write-Host {_ps_quote('[FlowOps Gateway] ' + label + ' · 首次接入登录')} -ForegroundColor Cyan",
                f"Write-Host {_ps_quote('工作目录: ' + str(cwd))} -ForegroundColor DarkGray",
                f"Write-Host {_ps_quote('登录命令: ' + preview)} -ForegroundColor DarkGray",
                f"Write-Host {_ps_quote('请在当前终端完成账号登录 / 设备码授权，完成后可返回网关点击「重新探测本机 CLI」或刷新模型。')} -ForegroundColor Green",
                "Write-Host ''",
                invoke_line,
            ]
        else:
            clip_msg = (
                "交接上下文与需求语句已复制到剪贴板，可直接 Ctrl+V 粘贴；如未登录请先按提示完成登录。"
                if copied
                else "请从下方提示文件复制交接上下文与需求语句；如未登录请先按提示完成登录。"
            )
            ps_lines = [
                f"Set-Location -LiteralPath {_ps_quote(str(cwd))}",
                f"Write-Host {_ps_quote('[FlowOps Gateway] ' + label + (f' ({model})' if model else ''))} -ForegroundColor Cyan",
                f"Write-Host {_ps_quote('工作目录: ' + str(cwd))} -ForegroundColor DarkGray",
                f"Write-Host {_ps_quote('启动命令: ' + preview)} -ForegroundColor DarkGray",
                f"Write-Host {_ps_quote('交接文件: ' + prompt_file)} -ForegroundColor DarkGray",
                f"Write-Host {_ps_quote(clip_msg)} -ForegroundColor Green",
                "Write-Host ''",
                invoke_line,
            ]
        # PowerShell 5.1 requires UTF-8 BOM to parse non-ASCII literals reliably.
        script_path.write_text("\n".join(ps_lines) + "\n", encoding="utf-8-sig")

        ps_exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
        wt_exe = shutil.which("wt")
        if wt_exe:
            launch_argv = [
                wt_exe, "-d", str(cwd), ps_exe, "-NoExit", "-ExecutionPolicy", "Bypass", "-File", str(script_path)
            ]
            terminal_name = "wt"
            cflags = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP
        else:
            launch_argv = [
                ps_exe, "-NoExit", "-ExecutionPolicy", "Bypass", "-File", str(script_path)
            ]
            terminal_name = Path(ps_exe).name
            cflags = _CREATE_NEW_CONSOLE

        try:
            proc = subprocess.Popen(
                launch_argv,
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=cflags,
            )
            return {
                "ok": True,
                "launched": True,
                "pid": proc.pid,
                "terminal": terminal_name,
                "scriptPath": str(script_path),
                "promptFile": prompt_file,
                "clipboardCopied": copied,
                "command": preview,
                "message": (
                    f"已自动拉起登录终端（{preview}），请在弹出的终端中完成登录授权"
                    if is_login
                    else "已在独立终端启动 CLI" + ("，并复制交接上下文与需求语句到剪贴板" if copied else "")
                ),
            }
        except OSError as exc:
            return {"ok": False, "error": f"打开独立终端失败: {exc}"}

    return {
        "ok": False,
        "promptFile": prompt_file,
        "clipboardCopied": copied,
        "command": preview,
        "error": f"当前平台 ({sys.platform}) 暂不支持自动弹窗终端，请在终端运行: {preview}",
    }
