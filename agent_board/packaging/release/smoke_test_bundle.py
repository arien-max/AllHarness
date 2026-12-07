#!/usr/bin/env python3
"""Smoke-test an AllHarness Windows stage bundle without installing it.

The test is intentionally small and stdlib-only: it validates the staged file
layout, then executes ``allharness.exe version --json`` through the real native
launcher and embedded Python runtime. It does not start the GUI tray process.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


class SmokeError(RuntimeError):
    """A user-actionable bundle smoke-test failure."""


def require_file(path: Path, label: str) -> None:
    if not path.is_file():
        raise SmokeError(f"missing {label}: {path}")
    if path.stat().st_size <= 0:
        raise SmokeError(f"empty {label}: {path}")


def same_path(left: str, right: Path) -> bool:
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(str(right)))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage-dir", type=Path, required=True, help="Path to the staged AllHarness directory")
    parser.add_argument("--expected-version", default="", help="Require this AllHarness version in the JSON payload")
    parser.add_argument("--timeout", type=float, default=20.0, help="Seconds to wait for the console launcher probe")
    parser.add_argument("--skip-run", action="store_true", help="Only validate layout; do not execute allharness.exe")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    stage = args.stage_dir.expanduser().resolve()
    if not stage.is_dir():
        raise SmokeError(f"stage directory does not exist: {stage}")

    console = stage / "allharness.exe"
    gui = stage / "allharnessw.exe"
    python_exe = stage / "runtime" / "python.exe"
    pythonw_exe = stage / "runtime" / "pythonw.exe"
    cli_py = stage / "app" / "agent_board" / "cli.py"
    pyproject = stage / "app" / "agent_board" / "pyproject.toml"

    for path, label in (
        (console, "console launcher"),
        (gui, "GUI launcher"),
        (python_exe, "embedded python.exe"),
        (pythonw_exe, "embedded pythonw.exe"),
        (cli_py, "agent_board CLI module"),
        (pyproject, "packaged pyproject.toml"),
    ):
        require_file(path, label)

    pth_files = sorted((stage / "runtime").glob("python3*._pth"))
    if not pth_files:
        raise SmokeError(f"no python3*._pth file found in {stage / 'runtime'}")
    pth_text = pth_files[0].read_text(encoding="ascii", errors="replace")
    if "..\\app" not in pth_text and "../app" not in pth_text:
        raise SmokeError(f"runtime ._pth does not expose the bundled app directory: {pth_files[0]}")
    if (stage / "app" / "agent_board" / "packaging").exists():
        raise SmokeError("packaging tooling must not be copied into the runtime application tree")

    payload: dict[str, object] = {}
    stdout = ""
    stderr = ""
    returncode: int | None = None
    if not args.skip_run:
        if os.name != "nt":
            raise SmokeError("the native launcher probe requires Windows; use --skip-run for layout-only checks")
        proc = subprocess.run(
            [str(console), "version", "--json"],
            cwd=str(stage),
            capture_output=True,
            text=True,
            timeout=args.timeout,
        )
        returncode = proc.returncode
        stdout = proc.stdout.strip()
        stderr = proc.stderr.strip()
        if proc.returncode != 0:
            raise SmokeError(
                f"console launcher exited {proc.returncode}\nstdout:\n{stdout}\nstderr:\n{stderr}"
            )
        try:
            parsed = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise SmokeError(f"launcher did not emit valid JSON: {exc}\nstdout:\n{stdout}") from exc
        if not isinstance(parsed, dict):
            raise SmokeError("launcher JSON payload is not an object")
        payload = parsed
        if payload.get("name") != "AllHarness":
            raise SmokeError(f"unexpected product name in launcher payload: {payload.get('name')!r}")
        if not payload.get("version"):
            raise SmokeError("launcher payload did not include a version")
        if args.expected_version and payload.get("version") != args.expected_version:
            raise SmokeError(
                f"version mismatch: expected {args.expected_version}, got {payload.get('version')}"
            )
        if payload.get("runtimeMode") != "installed":
            raise SmokeError(f"runtimeMode is not 'installed': {payload.get('runtimeMode')!r}")
        install_dir = str(payload.get("installDir") or "")
        if not install_dir or not same_path(install_dir, stage):
            raise SmokeError(f"installDir does not match stage directory: {install_dir!r} != {stage}")

    summary = {
        "ok": True,
        "stageDir": str(stage),
        "layoutOnly": bool(args.skip_run),
        "launcher": {
            "returncode": returncode,
            "payload": payload,
            "stderr": stderr,
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"[smoke] PASS: {stage}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SmokeError as exc:
        print(f"[smoke] ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
