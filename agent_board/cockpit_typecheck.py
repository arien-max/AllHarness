"""Zero-build frontend syntax & JSDoc/TypeScript check harness for AllHarness Cockpit.

1. Runs ``node --check`` on every ``cockpit/*.js`` file (when Node.js is available).
2. Runs ``tsc --noEmit -p tools/agent_board/cockpit/jsconfig.json`` when ``tsc``
   is installed (system PATH or local repo ``frontend/node_modules/.bin/tsc``).
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _find_tsc(repo_root: Path) -> str:
    for name in ("tsc.cmd", "tsc.exe", "tsc"):
        hit = shutil.which(name)
        if hit:
            return hit
    local_bin = repo_root / "frontend" / "node_modules" / ".bin"
    for name in ("tsc.cmd", "tsc"):
        cand = local_bin / name
        if cand.is_file():
            return str(cand)
    return ""


def run_checks() -> int:
    cockpit_dir = Path(__file__).resolve().parent / "cockpit"
    repo_root = Path(__file__).resolve().parents[2]
    js_files = sorted(cockpit_dir.glob("*.js"))
    if not js_files:
        print("No cockpit JS files found.")
        return 1

    node = shutil.which("node")
    if node:
        for js in js_files:
            proc = subprocess.run(
                [node, "--check", str(js)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
                timeout=15,
            )
            if proc.returncode != 0:
                sys.stderr.write(f"node --check failed on {js.name}:\n{proc.stderr or proc.stdout}\n")
                return proc.returncode
        print(f"node --check: {len(js_files)}/{len(js_files)} files OK")
    else:
        print("node --check: skipped (node not found)")

    tsc = _find_tsc(repo_root)
    jsconfig = cockpit_dir / "jsconfig.json"
    if tsc and jsconfig.is_file():
        cmd = [tsc, "--noEmit", "-p", str(jsconfig)]
        if os.name == "nt" and tsc.lower().endswith(".cmd"):
            cmd = ["cmd.exe", "/c", *cmd]
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
            timeout=45,
        )
        if proc.returncode != 0:
            sys.stderr.write(f"tsc --noEmit failed:\n{proc.stdout}\n{proc.stderr}\n")
            return proc.returncode
        print("tsc --noEmit (JSDoc check): OK")
    else:
        print("tsc --noEmit: skipped (tsc not installed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_checks())
