"""Build a slim core distribution of AllHarness without optional extensions.

Usage:
    python tools/agent_board/packaging/build_core_wheel.py --out-dir dist-core
"""
from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def build_core_tree(src_root: Path, stage_root: Path) -> dict[str, object]:
    sys.path.insert(0, str(src_root.parent))
    from agent_board import extensions  # noqa: PLC0415

    excluded_py = set(extensions.excluded_modules_for_core())
    excluded_cockpit = set(extensions.excluded_cockpit_assets_for_core())

    pkg_dir = stage_root / "agent_board"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    pkg_dir.mkdir(parents=True, exist_ok=True)

    copied = 0
    skipped = 0
    for item in src_root.iterdir():
        name = item.name
        if name in ("__pycache__", "dist", "build", "allharness.egg-info", ".pytest_cache"):
            continue
        if item.is_file():
            if name in excluded_py:
                skipped += 1
                continue
            shutil.copy2(item, pkg_dir / name)
            copied += 1
        elif item.is_dir() and name == "cockpit":
            dst_cockpit = pkg_dir / "cockpit"
            dst_cockpit.mkdir(parents=True, exist_ok=True)
            for asset in item.iterdir():
                if asset.is_file() and asset.name not in excluded_cockpit:
                    shutil.copy2(asset, dst_cockpit / asset.name)
                    copied += 1
                else:
                    skipped += 1
        elif item.is_dir() and name in ("brand", "packaging"):
            shutil.copytree(item, pkg_dir / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            copied += 1

    # Write a standalone pyproject.toml at stage_root pointing to agent_board.
    pyproj = (src_root / "pyproject.toml").read_text(encoding="utf-8")
    pyproj = pyproj.replace('name = "allharness"', 'name = "allharness-core"', 1)
    pyproj = pyproj.replace('package-dir = {agent_board = "."}', 'package-dir = {agent_board = "agent_board"}', 1)
    (stage_root / "pyproject.toml").write_text(pyproj, encoding="utf-8")
    for doc_name in ("LICENSE", "README.md"):
        if (src_root / doc_name).exists():
            shutil.copy2(src_root / doc_name, stage_root / doc_name)

    return {"copied": copied, "skipped": skipped, "excludedPy": sorted(excluded_py), "excludedCockpit": sorted(excluded_cockpit)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build slim allharness-core stage & optional wheel")
    parser.add_argument("--out-dir", default="", help="Output directory for wheel/sdist (optional)")
    parser.add_argument("--wheel", action="store_true", help="Also invoke python -m build --wheel if available")
    args = parser.parse_args(argv)

    src_root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="allharness-core-") as tmp:
        stage_root = Path(tmp) / "src"
        stats = build_core_tree(src_root, stage_root)
        # Smoke-test importing agent_board in core profile from staged tree.
        env = {**dict(__import__("os").environ), "ALLHARNESS_PROFILE": "core", "PYTHONPATH": str(stage_root)}
        probe = subprocess.run(
            [sys.executable, "-c", "import agent_board.extensions as e, agent_board.server, agent_board.cli; print(e.describe())"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
            timeout=20,
        )
        if probe.returncode != 0:
            sys.stderr.write(probe.stderr or probe.stdout)
            return probe.returncode
        if args.wheel and args.out_dir:
            out_dir = Path(args.out_dir).resolve()
            out_dir.mkdir(parents=True, exist_ok=True)
            bld = subprocess.run(
                [sys.executable, "-m", "build", "--wheel", "--outdir", str(out_dir), str(stage_root)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW,
                timeout=120,
            )
            if bld.returncode != 0:
                sys.stderr.write(bld.stderr or bld.stdout)
                return bld.returncode
        print(f"allharness-core staged OK: copied={stats['copied']} skipped={stats['skipped']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
