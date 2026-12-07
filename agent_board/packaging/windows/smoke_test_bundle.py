#!/usr/bin/env python3
"""Isolated smoke tests for a staged AllHarness Windows bundle.

The tests deliberately hide host Python installations from PATH, exercise the
native launcher rather than the interpreter directly, and use a temporary
workspace/state directory so the repository and production data are untouched.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_STAGE = REPO_ROOT / "var" / "dist" / "allharness-windows" / "stage"
SIGNATURE_SUFFIXES = {".exe", ".dll", ".pyd"}
PSF_SUBJECT = "Python Software Foundation"
MICROSOFT_REDISTRIBUTABLES = {"vcruntime140.dll", "vcruntime140_1.dll"}


class SmokeError(RuntimeError):
    pass


def info(message: str) -> None:
    print(f"[smoke] {message}", flush=True)


def strip_host_python_env(env: dict[str, str] | None = None) -> tuple[dict[str, str], list[str]]:
    source = dict(os.environ if env is None else env)
    cleaned = dict(source)
    for key in list(cleaned):
        upper = key.upper()
        if upper.startswith("PYTHON") or upper in {"VIRTUAL_ENV", "__PYVENV_LAUNCHER__"}:
            cleaned.pop(key, None)
    cleaned.pop("ALLHARNESS_KEY", None)
    for legacy_key in ("FLOWOPS_MAINT_KEY", "FLOWOPS_BOARD_VIEW_KEY"):
        cleaned[legacy_key] = "abc123"

    path_key = next((key for key in cleaned if key.upper() == "PATH"), "PATH")
    entries = cleaned.get(path_key, "").split(os.pathsep) if cleaned.get(path_key) else []
    kept: list[str] = []
    removed: list[str] = []
    executable_dir = Path(sys.executable).resolve().parent
    for raw_entry in entries:
        entry = raw_entry.strip().strip('"')
        if not entry:
            continue
        lower = entry.lower()
        entry_path = Path(entry)
        has_python_exe = any((entry_path / name).exists() for name in ("python.exe", "python3.exe", "pythonw.exe"))
        looks_like_python = "python" in lower or "windowsapps" in lower
        try:
            is_host_python = entry_path.resolve() == executable_dir
        except OSError:
            is_host_python = False
        if has_python_exe or looks_like_python or is_host_python:
            removed.append(entry)
        else:
            kept.append(raw_entry)
    cleaned[path_key] = os.pathsep.join(kept)
    return cleaned, removed


def run_capture(argv: list[str], *, env: dict[str, str], timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def normalize_path_text(value: str) -> str:
    return os.path.normcase(os.path.normpath(value.strip().strip('"')))


def parse_json_output(proc: subprocess.CompletedProcess[str], label: str) -> Any:
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise SmokeError(f"{label} did not emit valid JSON: {exc}\n{proc.stdout[:800]}") from exc


class PipePump:
    def __init__(self, proc: subprocess.Popen[str]):
        self.queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self.threads: list[threading.Thread] = []
        for label, pipe in (("stdout", proc.stdout), ("stderr", proc.stderr)):
            if pipe is None:
                continue
            thread = threading.Thread(target=self._reader, args=(label, pipe), daemon=True)
            thread.start()
            self.threads.append(thread)

    def _reader(self, label: str, pipe: Any) -> None:
        try:
            for line in iter(pipe.readline, ""):
                self.queue.put((label, line))
        except Exception:
            pass

    def drain_available(self) -> list[tuple[str, str]]:
        lines: list[tuple[str, str]] = []
        while True:
            try:
                lines.append(self.queue.get_nowait())
            except queue.Empty:
                return lines

    def wait_for_url(self, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        seen: list[tuple[str, str]] = []
        pattern = re.compile(r"listening on (http://[^\s]+)/_board")
        while time.monotonic() < deadline:
            try:
                item = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            seen.append(item)
            match = pattern.search(item[1])
            if match:
                return match.group(1).rstrip("/")
        rendered = "".join(f"[{label}] {line}" for label, line in seen)
        raise SmokeError(f"server did not report a listening URL within {timeout:.1f}s\n{rendered}")

    def drain_after_close(self, timeout: float = 2.0) -> list[tuple[str, str]]:
        deadline = time.monotonic() + timeout
        lines: list[tuple[str, str]] = []
        while time.monotonic() < deadline:
            try:
                lines.append(self.queue.get(timeout=0.1))
            except queue.Empty:
                if all(not thread.is_alive() for thread in self.threads):
                    break
        lines.extend(self.drain_available())
        return lines


def send_ctrl_c_event(pid: int, scratch: Path) -> None:
    """Deliver Ctrl+C to the probe's dedicated console from a helper process.

    The smoke harness itself is often console-less under Devin/CI.  A short-lived
    helper attaches to the probe console and broadcasts CTRL_C_EVENT there, which
    is the same console-control path exercised by a real terminal user.  Keeping
    the sender outside the smoke process also avoids killing the test harness
    when the console broadcast is delivered.
    """
    if os.name != "nt":
        raise SmokeError("Ctrl+C console-event probing is Windows-only")
    helper = scratch / "send_console_ctrl.py"
    helper.write_text(
        "import ctypes, sys, time\n"
        "from ctypes import wintypes\n"
        "pid = int(sys.argv[1])\n"
        "k = ctypes.WinDLL('kernel32', use_last_error=True)\n"
        "k.AttachConsole.argtypes = [wintypes.DWORD]\n"
        "k.AttachConsole.restype = wintypes.BOOL\n"
        "k.GenerateConsoleCtrlEvent.argtypes = [wintypes.DWORD, wintypes.DWORD]\n"
        "k.GenerateConsoleCtrlEvent.restype = wintypes.BOOL\n"
        "k.FreeConsole()\n"
        "if not k.AttachConsole(pid):\n"
        "    print('attach-error', ctypes.get_last_error(), file=sys.stderr, flush=True)\n"
        "    raise SystemExit(2)\n"
        "k.SetConsoleCtrlHandler(None, True)\n"
        "if not k.GenerateConsoleCtrlEvent(0, 0):\n"
        "    print('generate-error', ctypes.get_last_error(), file=sys.stderr, flush=True)\n"
        "    raise SystemExit(3)\n"
        "print('sent', flush=True)\n"
        "time.sleep(0.5)\n",
        encoding="ascii",
    )
    proc = subprocess.run(
        [sys.executable, str(helper), str(pid)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if "sent" not in proc.stdout:
        raise SmokeError(
            "Ctrl+C helper did not confirm GenerateConsoleCtrlEvent "
            f"(rc={proc.returncode}, stdout={proc.stdout!r}, stderr={proc.stderr!r})"
        )


class ServerProbe:
    def __init__(self, launcher: Path, env: dict[str, str], root: Path, label: str):
        self.root = root
        self.workspace = root / f"workspace-{label} 空格"
        self.state_dir = root / f"state-{label} 空格"
        self.workspace.mkdir(parents=True, exist_ok=True)
        argv = [
            str(launcher),
            "serve",
            "--port", "0",
            "--workspace", str(self.workspace),
            "--state-dir", str(self.state_dir),
        ]
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
        startupinfo = None
        if hasattr(subprocess, "STARTUPINFO"):
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
            startupinfo.wShowWindow = 0  # SW_HIDE: the smoke probe does not need a visible console window.
        self.proc = subprocess.Popen(
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
            startupinfo=startupinfo,
        )
        self.pump = PipePump(self.proc)
        self.url = self.pump.wait_for_url(15.0)

    def request_board(self) -> tuple[int, bytes]:
        try:
            with urllib.request.urlopen(f"{self.url}/_board", timeout=5) as response:
                return int(response.status), response.read(4096)
        except urllib.error.HTTPError as exc:
            return int(exc.code), exc.read(4096)

    def stop_with_ctrl_c(self, timeout: float = 25.0) -> tuple[int, list[tuple[str, str]]]:
        send_ctrl_c_event(self.proc.pid, self.root)
        try:
            rc = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            self.proc.kill()
            self.proc.wait(timeout=5)
            raise SmokeError("server did not exit gracefully after Ctrl+C") from exc
        lines = self.pump.drain_after_close()
        return int(rc), lines

    def kill_launcher(self) -> int:
        self.proc.kill()
        rc = self.proc.wait(timeout=5)
        self.pump.drain_after_close()
        return int(rc)

    def ensure_not_running(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=5)


def powershell_json(script_path: Path, args: list[str], timeout: float = 60.0) -> Any:
    argv = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", str(script_path),
        *args,
    ]
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if proc.returncode != 0:
        raise SmokeError(f"PowerShell probe failed ({proc.returncode}): {proc.stderr.strip()}")
    text = proc.stdout.strip()
    if not text:
        return []
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SmokeError(f"PowerShell probe did not return JSON: {text[:800]}") from exc


def embedded_python_processes(stage: Path, scratch: Path) -> list[dict[str, Any]]:
    script = scratch / "query-python-processes.ps1"
    script.write_text(
        "$rows = @(Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" | "
        "Select-Object ProcessId,ExecutablePath,CommandLine)\n"
        "if ($rows.Count -eq 0) { '[]' } else { $rows | ConvertTo-Json -Compress -Depth 3 }\n",
        encoding="utf-8",
    )
    data = powershell_json(script, [])
    if isinstance(data, dict):
        data = [data]
    runtime_root = normalize_path_text(str(stage / "runtime"))
    matched = []
    for row in data or []:
        exe = normalize_path_text(str(row.get("ExecutablePath") or ""))
        cmdline = str(row.get("CommandLine") or "")
        if exe.startswith(runtime_root) or normalize_path_text(str(stage)) in normalize_path_text(cmdline):
            matched.append(row)
    return matched


def wait_for_no_new_embedded_process(
    stage: Path,
    scratch: Path,
    baseline_pids: set[int],
    timeout: float = 8.0,
) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout
    last: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        rows = embedded_python_processes(stage, scratch)
        last = [row for row in rows if int(row.get("ProcessId") or 0) not in baseline_pids]
        if not last:
            return []
        time.sleep(0.25)
    return last


def pe_machine_and_subsystem(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise SmokeError(f"{path.name} is not a PE executable (missing MZ)")
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_offset + 24 + 70 > len(data) or data[pe_offset:pe_offset + 4] != b"PE\x00\x00":
        raise SmokeError(f"{path.name} is not a PE executable (missing PE header)")
    machine = struct.unpack_from("<H", data, pe_offset + 4)[0]
    optional = pe_offset + 24
    magic = struct.unpack_from("<H", data, optional)[0]
    if magic not in (0x10B, 0x20B):
        raise SmokeError(f"{path.name} has unknown PE optional-header magic 0x{magic:x}")
    subsystem = struct.unpack_from("<H", data, optional + 68)[0]
    return machine, subsystem


def test_launcher_pe_surface(stage: Path) -> None:
    machine, subsystem = pe_machine_and_subsystem(stage / "allharness.exe")
    if machine != 0x8664 or subsystem != 3:
        raise SmokeError(f"allharness.exe PE mismatch: machine=0x{machine:x}, subsystem={subsystem}, expected x64 console(3)")
    machine, subsystem = pe_machine_and_subsystem(stage / "allharnessw.exe")
    if machine != 0x8664 or subsystem != 2:
        raise SmokeError(f"allharnessw.exe PE mismatch: machine=0x{machine:x}, subsystem={subsystem}, expected x64 windows(2)")
    machine, subsystem = pe_machine_and_subsystem(stage / "allharness-client.exe")
    if machine != 0x8664 or subsystem != 2:
        raise SmokeError(f"allharness-client.exe PE mismatch: machine=0x{machine:x}, subsystem={subsystem}, expected x64 windows(2)")
    loader = stage / "WebView2Loader.dll"
    license_file = stage / "WebView2Loader-LICENSE.txt"
    if not loader.is_file() or loader.stat().st_size < 100_000:
        raise SmokeError("WebView2Loader.dll is missing or implausibly small")
    if not license_file.is_file() or "Redistribution and use" not in license_file.read_text(encoding="utf-8", errors="replace"):
        raise SmokeError("WebView2Loader-LICENSE.txt is missing the required redistribution notice")
    info("ok PE surface -> console/gui/client x64 executables and WebView2 loader package files")


def expected_project_version() -> str:
    text = (REPO_ROOT / "tools" / "agent_board" / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r"(?m)^version\s*=\s*[\"']([^\"']+)[\"']", text)
    return match.group(1) if match else ""


def test_version_resources(stage: Path, scratch: Path) -> None:
    script = scratch / "read-version-info.ps1"
    script.write_text(
        "param([Parameter(Mandatory=$true)][string]$Root)\n"
        "$rows = @(foreach ($name in @('allharness.exe','allharnessw.exe','allharness-client.exe')) {\n"
        "  $vi = (Get-Item -LiteralPath (Join-Path $Root $name)).VersionInfo\n"
        "  [pscustomobject]@{ Name=$name; ProductName=$vi.ProductName; FileDescription=$vi.FileDescription; FileVersion=$vi.FileVersion; OriginalFilename=$vi.OriginalFilename }\n"
        "})\n"
        "$rows | ConvertTo-Json -Compress -Depth 3\n",
        encoding="utf-8",
    )
    data = powershell_json(script, [str(stage)])
    rows = [data] if isinstance(data, dict) else list(data or [])
    if len(rows) != 3:
        raise SmokeError(f"VersionInfo probe saw {len(rows)} launchers, expected 3")
    version = expected_project_version()
    failures = []
    for row in rows:
        name = str(row.get("Name") or "")
        if row.get("ProductName") != "AllHarness":
            failures.append(f"{name}: ProductName={row.get('ProductName')!r}")
        if "AllHarness" not in str(row.get("FileDescription") or ""):
            failures.append(f"{name}: FileDescription={row.get('FileDescription')!r}")
        if version and not str(row.get("FileVersion") or "").startswith(version):
            failures.append(f"{name}: FileVersion={row.get('FileVersion')!r}, expected prefix {version!r}")
        if row.get("OriginalFilename") != name:
            failures.append(f"{name}: OriginalFilename={row.get('OriginalFilename')!r}")
    if failures:
        raise SmokeError("launcher version-resource validation failed:\n" + "\n".join(failures))
    info(f"ok version resources -> ProductName=AllHarness, FileVersion={version}, per-exe OriginalFilename")


def test_version_and_harnesses(launcher: Path, env: dict[str, str], stage: Path) -> None:
    proc = run_capture([str(launcher), "version"], env=env)
    if proc.returncode != 0:
        raise SmokeError(f"version exited {proc.returncode}: {proc.stderr}")
    if "AllHarness" not in proc.stdout or "runtime: installed" not in proc.stdout:
        raise SmokeError(f"version output did not prove installed runtime mode:\n{proc.stdout}")
    install_line = next((line for line in proc.stdout.splitlines() if line.startswith("install-dir:")), "")
    if not install_line:
        raise SmokeError(f"version output lacked ALLHARNESS_INSTALL_DIR evidence:\n{proc.stdout}")
    reported = normalize_path_text(install_line.split(":", 1)[1])
    expected = normalize_path_text(str(stage))
    if reported != expected:
        raise SmokeError(f"install-dir mismatch: reported={reported!r} expected={expected!r}")
    info("ok version -> " + "; ".join(proc.stdout.strip().splitlines()))

    proc = run_capture([str(launcher), "harnesses"], env=env)
    if proc.returncode != 0:
        raise SmokeError(f"harnesses exited {proc.returncode}: {proc.stderr}")
    payload = parse_json_output(proc, "harnesses")
    if not isinstance(payload, dict) or not payload:
        raise SmokeError("harnesses JSON was empty or not an object")
    info(f"ok harnesses -> JSON object with {len(payload)} top-level keys")


def test_server_graceful(launcher: Path, env: dict[str, str], stage: Path, scratch: Path) -> None:
    probe: ServerProbe | None = None
    try:
        baseline = {int(row.get("ProcessId") or 0) for row in embedded_python_processes(stage, scratch)}
        probe = ServerProbe(launcher, env, scratch, "graceful")
        status, body = probe.request_board()
        if status != 200:
            raise SmokeError(f"GET /_board returned {status}, expected 200; body={body[:300]!r}")
        info(f"ok serve -> {probe.url}/_board returned HTTP 200")
        ctrl_started = time.monotonic()
        rc, lines = probe.stop_with_ctrl_c()
        ctrl_elapsed = time.monotonic() - ctrl_started
        if rc != 0:
            rendered = "".join(f"[{label}] {line}" for label, line in lines)
            raise SmokeError(f"graceful Ctrl+C exit returned {rc}, expected 0\n{rendered}")
        leaked = wait_for_no_new_embedded_process(stage, scratch, baseline)
        if leaked:
            raise SmokeError(f"embedded python process survived graceful shutdown: {leaked}")
        info(f"ok Ctrl+C graceful shutdown -> exit 0 in {ctrl_elapsed:.1f}s, no embedded python orphan")
    finally:
        if probe is not None:
            probe.ensure_not_running()


def test_job_object_cleanup(launcher: Path, env: dict[str, str], stage: Path, scratch: Path) -> None:
    probe: ServerProbe | None = None
    try:
        baseline = {int(row.get("ProcessId") or 0) for row in embedded_python_processes(stage, scratch)}
        probe = ServerProbe(launcher, env, scratch, "jobkill")
        status, _body = probe.request_board()
        if status != 200:
            raise SmokeError(f"job-cleanup probe server returned HTTP {status}")
        probe.kill_launcher()
        leaked = wait_for_no_new_embedded_process(stage, scratch, baseline)
        if leaked:
            raise SmokeError(f"embedded python process survived launcher kill; Job Object cleanup failed: {leaked}")
        info("ok Job Object cleanup -> killed launcher left no orphaned embedded python.exe")
    finally:
        if probe is not None:
            probe.ensure_not_running()


def client_shell_rows(stage: Path, scratch: Path) -> list[dict[str, Any]]:
    script = scratch / "probe-client-shell.ps1"
    ps_script = r'''param([Parameter(Mandatory=$true)][string]$ProcessPath)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient
$expected = [System.IO.Path]::GetFullPath($ProcessPath).ToLowerInvariant()
$rows = @()
$processes = @(Get-CimInstance Win32_Process -Filter "Name='allharness-client.exe'")
foreach ($proc in $processes) {
  $mainHandle = [IntPtr]::Zero
  $title = ''
  try {
    $gp = Get-Process -Id $proc.ProcessId -ErrorAction Stop
    $mainHandle = $gp.MainWindowHandle
    $title = [string]$gp.MainWindowTitle
  } catch {}
  $names = @()
  if ($mainHandle -ne [IntPtr]::Zero) {
    try {
      $root = [System.Windows.Automation.AutomationElement]::FromHandle($mainHandle)
      $all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
      for ($i = 0; $i -lt [Math]::Min($all.Count, 300); $i++) {
        $name = [string]$all.Item($i).Current.Name
        if ($name -and $name.Trim().Length -gt 0) { $names += $name.Trim() }
      }
    } catch {}
  }
  $rows += [pscustomobject]@{
    ProcessId = [int]$proc.ProcessId
    ExecutablePath = [string]$proc.ExecutablePath
    MainWindowHandle = [int64]$mainHandle
    Title = $title
    Text = ($names -join "`n")
  }
}
$webviewRows = @(Get-CimInstance Win32_Process -Filter "Name='msedgewebview2.exe'" | Where-Object {
  $_.CommandLine -match '--webview-exe-name=allharness-client\.exe'
} | Select-Object ProcessId,CommandLine)
[pscustomobject]@{
  Clients = @($rows)
  WebViews = @($webviewRows)
  RendererCount = @($webviewRows | Where-Object { $_.CommandLine -match '--type=renderer' }).Count
} | ConvertTo-Json -Compress -Depth 5
'''
    script.write_text(ps_script, encoding="utf-8")
    data = powershell_json(script, [str(stage / "allharness-client.exe")], timeout=30.0)
    if not isinstance(data, dict):
        return []
    clients = data.get("Clients") or []
    if isinstance(clients, dict):
        clients = [clients]
    webviews = data.get("WebViews") or []
    if isinstance(webviews, dict):
        webviews = [webviews]
    return [{"clients": clients, "webviews": webviews, "rendererCount": int(data.get("RendererCount") or 0)}]


def probe_client_shell_once(stage: Path, scratch: Path) -> dict[str, Any]:
    rows = client_shell_rows(stage, scratch)
    return rows[0] if rows else {"clients": [], "webviews": [], "rendererCount": 0}


def close_client_shell(process: subprocess.Popen[Any], stage: Path, scratch: Path) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        snapshot = probe_client_shell_once(stage, scratch)
        if not snapshot["clients"] and not snapshot["webviews"]:
            return
        time.sleep(0.25)


def test_client_shell(launcher: Path, env: dict[str, str], stage: Path, scratch: Path) -> None:
    client = stage / "allharness-client.exe"
    if not client.is_file():
        raise SmokeError(f"desktop client executable not found: {client}")
    existing = probe_client_shell_once(stage, scratch)
    if existing["clients"] or existing["webviews"]:
        raise SmokeError(
            "an allharness-client.exe/WebView2 instance is already running; close it before smoke validation: "
            f"clients={existing['clients']!r} webviews={len(existing['webviews'])}"
        )

    probe: ServerProbe | None = None
    client_proc: subprocess.Popen[str] | None = None
    try:
        probe = ServerProbe(launcher, env, scratch, "client")
        runtime_json = probe.state_dir / "runtime.json"
        if not runtime_json.is_file():
            raise SmokeError(f"server probe did not write runtime.json for client discovery: {runtime_json}")
        argv = [
            str(client),
            "--workspace", str(probe.workspace),
            "--state-dir", str(probe.state_dir),
            "--port", "0",
        ]
        client_proc = subprocess.Popen(
            argv,
            env=env,
            cwd=str(stage),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.monotonic() + 18
        last_text = ""
        last_snapshot: dict[str, Any] = {"clients": [], "webviews": [], "rendererCount": 0}
        unlocked = False
        while time.monotonic() < deadline:
            last_snapshot = probe_client_shell_once(stage, scratch)
            expected_client = normalize_path_text(str(client))
            stage_clients = [
                row for row in last_snapshot["clients"]
                if normalize_path_text(str(row.get("ExecutablePath") or "")) == expected_client
            ]
            for row in stage_clients:
                text = str(row.get("Text") or "")
                last_text = text
                if int(row.get("MainWindowHandle") or 0) and (
                    ("Control plane" in text and "Unlock console" in text)
                    or ("协作中枢已锁定" in text and "解锁控制台" in text)
                    or ("Create local access password" in text and "Create password" in text)
                    or ("创建本机访问密码" in text and "创建密码并进入" in text)
                ):
                    unlocked = True
                    break
            if unlocked:
                break
            if client_proc.poll() is not None:
                raise SmokeError(f"desktop client exited early with {client_proc.returncode}; last UI text: {last_text[:600]!r}")
            time.sleep(0.4)
        if not unlocked:
            raise SmokeError(
                "desktop client did not render the Cockpit unlock page in its native window; "
                f"snapshot={last_snapshot!r}; last UI text={last_text[:800]!r}"
            )
        if int(last_snapshot.get("rendererCount") or 0) < 1:
            raise SmokeError(f"desktop client window rendered UI but no WebView2 renderer process was found: {last_snapshot!r}")
        info("ok client shell -> native WebView2 window rendered first-run setup or unlock UI; no default-browser handoff")
    finally:
        if client_proc is not None:
            close_client_shell(client_proc, stage, scratch)
        if probe is not None:
            probe.kill_launcher()
            probe.ensure_not_running()


def verify_signatures(stage: Path, scratch: Path) -> tuple[int, int]:
    candidates = sorted(path for path in (stage / "runtime").rglob("*") if path.is_file() and path.suffix.lower() in SIGNATURE_SUFFIXES)
    if not candidates:
        raise SmokeError(f"no .exe/.dll/.pyd files found under {stage / 'runtime'}")

    script = scratch / "verify-authenticode.ps1"
    script.write_text(
        "param([Parameter(Mandatory=$true)][string]$Root)\n"
        "$files = Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object { '.exe','.dll','.pyd' -contains $_.Extension.ToLowerInvariant() }\n"
        "$rows = @(foreach ($f in $files) {\n"
        "  $s = Get-AuthenticodeSignature -FilePath $f.FullName\n"
        "  $subject = if ($s.SignerCertificate) { [string]$s.SignerCertificate.Subject } else { '' }\n"
        "  [pscustomobject]@{ Path = $f.FullName; Status = [string]$s.Status; Subject = $subject }\n"
        "})\n"
        "$rows | ConvertTo-Json -Compress -Depth 3\n",
        encoding="utf-8",
    )
    data = powershell_json(script, [str(stage / "runtime")], timeout=90.0)
    rows = [data] if isinstance(data, dict) else list(data or [])
    if len(rows) != len(candidates):
        raise SmokeError(f"signature probe saw {len(rows)} files, expected {len(candidates)}")

    failures: list[str] = []
    psf_count = 0
    microsoft_count = 0
    for row in rows:
        path = str(row.get("Path") or "")
        name = Path(path).name.lower()
        status = str(row.get("Status") or "")
        subject = str(row.get("Subject") or "")
        if status != "Valid":
            failures.append(f"{name}: status {status!r}")
            continue
        if PSF_SUBJECT in subject:
            psf_count += 1
        elif name in MICROSOFT_REDISTRIBUTABLES and "Microsoft" in subject:
            microsoft_count += 1
        else:
            failures.append(f"{name}: unexpected signer {subject!r}")
    if failures:
        raise SmokeError("Authenticode verification failed:\n" + "\n".join(failures))
    info(
        f"ok Authenticode -> {len(rows)} runtime binaries Valid "
        f"({psf_count} PSF-signed; {microsoft_count} Microsoft CRT redistributables)"
    )
    return len(rows), psf_count


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", type=Path, default=DEFAULT_STAGE, help="Staged AllHarness directory")
    parser.add_argument("--skip-signatures", action="store_true", help="Skip Authenticode validation (debug only)")
    parser.add_argument("--skip-client-shell", action="store_true", help="Skip the interactive WebView2 client-window validation (debug/headless only)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    stage = args.stage.expanduser().resolve()
    launcher = stage / "allharness.exe"
    if not stage.is_dir():
        raise SmokeError(f"stage directory does not exist: {stage}")
    if not launcher.is_file():
        raise SmokeError(f"console launcher not found: {launcher}")
    if not (stage / "runtime" / "python.exe").is_file():
        raise SmokeError(f"embedded runtime python.exe not found under {stage / 'runtime'}")
    if not (stage / "app" / "agent_board" / "cli.py").is_file():
        raise SmokeError(f"bundled agent_board CLI not found under {stage / 'app'}")

    env, removed = strip_host_python_env()
    info("legacy credential aliases intentionally contaminated with weak values for launcher isolation test")
    info(f"host Python PATH entries hidden for child processes: {len(removed)}")
    for entry in removed[:8]:
        info(f"  removed PATH entry: {entry}")

    scratch_root = Path(tempfile.mkdtemp(prefix="allharness-smoke-", dir=os.environ.get("TEMP") or None))
    try:
        test_launcher_pe_surface(stage)
        test_version_resources(stage, scratch_root)
        test_version_and_harnesses(launcher, env, stage)
        test_server_graceful(launcher, env, stage, scratch_root)
        if not args.skip_client_shell:
            test_client_shell(launcher, env, stage, scratch_root)
        test_job_object_cleanup(launcher, env, stage, scratch_root)
        if not args.skip_signatures:
            verify_signatures(stage, scratch_root)
    finally:
        shutil.rmtree(scratch_root, ignore_errors=True)

    info("PASS: staged bundle smoke tests completed")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SmokeError as exc:
        print(f"[smoke] ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
