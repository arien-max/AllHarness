"""Host IDE, terminal, and clipboard launcher for Agent Board Gateway (stdlib-only)."""
from __future__ import annotations

import csv
import ctypes
import glob
import io
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

try:
    import psutil  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - optional runtime speedup
    psutil = None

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
        "macApps": ("/Applications/Antigravity.app", "~/Applications/Antigravity.app"),
        "linuxHints": ("/opt/antigravity/antigravity", "/usr/bin/antigravity", "~/.local/bin/antigravity"),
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
        "macApps": ("/Applications/Cursor.app", "~/Applications/Cursor.app"),
        "linuxHints": ("/opt/cursor/cursor", "/usr/bin/cursor", "~/.local/bin/cursor", "/snap/bin/cursor"),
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
        "macApps": ("/Applications/Windsurf.app", "~/Applications/Windsurf.app"),
        "linuxHints": ("/opt/windsurf/windsurf", "/usr/share/windsurf/windsurf", "~/.local/bin/windsurf"),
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
        "macApps": ("/Applications/Trae.app", "~/Applications/Trae.app"),
        "linuxHints": ("/opt/trae/trae", "~/.local/bin/trae"),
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
        "processes": ("idea64.exe", "idea.exe", "idea", "intellij idea"),
        "binaries": ("idea64", "idea"),
        "macApps": ("/Applications/IntelliJ IDEA.app", "~/Applications/IntelliJ IDEA.app", "~/Library/Application Support/JetBrains/Toolbox/apps/IDEA-U/*/*/IntelliJ IDEA.app"),
        "linuxHints": ("~/.local/share/JetBrains/Toolbox/apps/IDEA-U/*/*/bin/idea.sh", "/opt/idea*/bin/idea.sh", "/snap/intellij-idea-ultimate/current/bin/idea.sh"),
        "winHints": (
            r"D:\app\IntelliJ IDEA*\bin\idea64.exe",
            r"%ProgramFiles%\JetBrains\IntelliJ IDEA*\bin\idea64.exe",
            r"%LOCALAPPDATA%\Programs\IntelliJ IDEA*\bin\idea64.exe",
            r"%LOCALAPPDATA%\JetBrains\Toolbox\apps\IDEA-U\*\*\bin\idea64.exe",
            r"%LOCALAPPDATA%\JetBrains\Toolbox\apps\IDEA-C\*\*\bin\idea64.exe",
        ),
    },
    "codex": {
        "label": "Codex Desktop",
        "processes": ("codex.exe", "codex-windows-sandbox-service.exe", "codex"),
        "binaries": ("codex",),
        "macApps": ("/Applications/Codex.app", "~/Applications/Codex.app"),
        "winHints": (
            r"%LOCALAPPDATA%\Programs\Codex\Codex.exe",
            r"%ProgramFiles%\Codex\Codex.exe",
            r"D:\app\Codex\Codex.exe",
        ),
        "winAppxDirs": (
            r"%LOCALAPPDATA%\Packages\OpenAI.Codex_*",
            r"%APPDATA%\Codex",
        ),
        "winStartAppId": "com.openai.codex",
    },
    "devin": {
        "label": "Devin Desktop",
        "processes": ("devin.exe", "windsurf.exe", "devin"),
        "binaries": ("devin",),
        "macApps": ("/Applications/Devin.app", "~/Applications/Devin.app"),
        "winHints": (
            r"D:\app\Devin\Devin.exe",
            r"%LOCALAPPDATA%\Programs\Devin\Devin.exe",
            r"%ProgramFiles%\Devin\Devin.exe",
        ),
    },
}


def _detect_win_appx_launch_target(spec: dict[str, Any]) -> str:
    """Detect installed Store/MSIX desktop app and return its official shell:AppsFolder target."""
    if os.name != "nt":
        return ""
    app_id = str(spec.get("winStartAppId") or "").strip()
    if not app_id:
        return ""
    for pat in spec.get("winAppxDirs") or ():
        expanded = os.path.expanduser(os.path.expandvars(str(pat)))
        for cand in glob.glob(expanded):
            if os.path.isdir(cand):
                return f"shell:AppsFolder\\{app_id}"
    return ""


def running_process_names() -> set[str]:
    """Return lowercased executable names of currently running host processes."""
    try:
        if os.name == "nt":
            if psutil is not None:
                try:
                    names: set[str] = set()
                    for proc in psutil.process_iter(["name"]):
                        name = str((proc.info or {}).get("name") or "").strip().lower()
                        if name:
                            names.add(name)
                    return names
                except Exception:
                    pass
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
            names = set()
            for row in csv.reader(io.StringIO(res.stdout or "")):
                if row and row[0].strip():
                    names.add(row[0].strip().lower())
            return names
        res = subprocess.run(
            ["ps", "-eo", "comm=,args="],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
        )
        if res.returncode != 0:
            return set()
        names = set()
        for line in (res.stdout or "").splitlines():
            parts = line.strip().split(None, 1)
            if parts:
                names.add(Path(parts[0]).name.lower())
            if len(parts) > 1:
                arg0 = parts[1].strip().split()[0] if parts[1].strip() else ""
                if arg0:
                    names.add(Path(arg0).name.lower())
        return names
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
    if os.name == "nt":
        hints = spec.get("winHints") or ()
    elif sys.platform == "darwin":
        hints = spec.get("macApps") or ()
    else:
        hints = spec.get("linuxHints") or ()
    for hint in hints:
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
        appx_target = _detect_win_appx_launch_target(spec)
        if appx_target:
            return appx_target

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

        for cmd in (
            ("pbcopy",),
            ("wl-copy",),
            ("xclip", "-selection", "clipboard"),
            ("xsel", "--clipboard", "--input"),
            ("clip.exe",),
        ):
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
                    creationflags=_CREATE_NO_WINDOW,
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

    if os.name == "nt" and exe.startswith("shell:AppsFolder\\"):
        argv = ["explorer.exe", exe]
        cflags = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP
    elif os.name == "nt" and exe.lower().endswith((".cmd", ".bat")):
        argv = ["cmd.exe", "/c", exe, str(cwd)]
        cflags = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
    elif os.name == "nt":
        argv = [exe, str(cwd)]
        cflags = _DETACHED_PROCESS | _CREATE_NEW_PROCESS_GROUP
    elif sys.platform == "darwin" and exe.lower().endswith(".app"):
        argv = ["open", "-a", exe, str(cwd)]
        cflags = 0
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
        try:
            from . import tui_launch
            tui_launch.preflight_workspace_trust(str(spec.get("id") or ""), cwd)
        except Exception:
            pass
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
                f"Write-Host {_ps_quote('[AllHarness Gateway] ' + label + ' · 首次接入登录')} -ForegroundColor Cyan",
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
                f"Write-Host {_ps_quote('[AllHarness Gateway] ' + label + (f' ({model})' if model else ''))} -ForegroundColor Cyan",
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

    # POSIX (macOS / Linux) interactive terminal launcher
    label = str(spec.get("label") or spec.get("id") or "CLI")
    script_prefix = "launch-login-" if is_login else "launch-terminal-"
    ext = ".command" if sys.platform == "darwin" else ".sh"
    script_path = runs_dir / f"{script_prefix}{suffix}{ext}"
    cmd_line = shlex.join(argv)
    sh_lines = [
        "#!/usr/bin/env bash",
        f"cd {shlex.quote(str(cwd))} || exit 1",
        f"printf '%s\\n' {shlex.quote('[AllHarness] ' + label + (f' ({model})' if model else ''))}",
        f"printf 'CWD: %s\\n' {shlex.quote(str(cwd))}",
        f"printf 'CMD: %s\\n\\n' {shlex.quote(preview)}",
        cmd_line,
        'exec "${SHELL:-/bin/bash}" -i',
    ]
    script_path.write_text("\n".join(sh_lines) + "\n", encoding="utf-8")
    try:
        os.chmod(script_path, 0o700)
    except OSError:
        pass

    launch_argv: list[str] | None = None
    terminal_name = ""
    if sys.platform == "darwin":
        for app in ("iTerm", "Ghostty", "Warp", "WezTerm", "Terminal"):
            app_exists = (Path(f"/Applications/{app}.app").exists() or Path.home().joinpath(f"Applications/{app}.app").exists())
            if app_exists or app == "Terminal":
                launch_argv = ["open", "-a", app, str(script_path)]
                terminal_name = app
                break
    else:
        candidates: list[tuple[str, list[str]]] = []
        env_term = (os.environ.get("TERMINAL") or "").strip()
        if env_term:
            candidates.append((env_term, [env_term, "-e", str(script_path)]))
        candidates.extend([
            ("x-terminal-emulator", ["x-terminal-emulator", "-e", str(script_path)]),
            ("ptyxis", ["ptyxis", "--", str(script_path)]),
            ("kgx", ["kgx", "-e", str(script_path)]),
            ("gnome-terminal", ["gnome-terminal", "--", str(script_path)]),
            ("konsole", ["konsole", "-e", str(script_path)]),
            ("xfce4-terminal", ["xfce4-terminal", "-e", shlex.quote(str(script_path))]),
            ("kitty", ["kitty", str(script_path)]),
            ("alacritty", ["alacritty", "-e", str(script_path)]),
            ("wezterm", ["wezterm", "start", "--", str(script_path)]),
            ("foot", ["foot", str(script_path)]),
        ])
        for tname, targv in candidates:
            if shutil.which(tname):
                launch_argv = targv
                terminal_name = tname
                break

    if launch_argv:
        try:
            proc = subprocess.Popen(
                launch_argv,
                cwd=str(cwd),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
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
                    f"已自动拉起登录终端（{terminal_name}）"
                    if is_login
                    else f"已在独立终端 ({terminal_name}) 启动 CLI" + ("，并复制交接上下文到剪贴板" if copied else "")
                ),
            }
        except OSError as exc:
            return {"ok": False, "error": f"打开独立终端失败: {exc}"}

    return {
        "ok": False,
        "promptFile": prompt_file,
        "clipboardCopied": copied,
        "command": preview,
        "error": f"未检测到可用图形终端 ({sys.platform})，请在终端运行: {preview}",
    }
