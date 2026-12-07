"""Cleanroom open-source export pipeline for AllHarness (`core` or `full`).

Packages a clean, standalone, zero-dependency distribution tree from
`tools/agent_board`, strips runtime/build artifacts, runs `ast.parse` syntax
checks across all Python files, and enforces `project_policy.scan_host_coupling`.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any

from . import extensions, project_policy

_SKIP_NAMES = frozenset({
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    "allharness.egg-info",
    "var",
    "docs",
})
_INTERNAL_ONLY_FILES = frozenset({"DEVELOPMENT-SPEC.md"})
_LEGACY_BRAND_BLOAT = frozenset({
    "agentboard-brand-sheet.png",
    "agentboard-logo.png",
    "agentboard-icon.png",
})
_COPY_SUBDIRS = frozenset({"cockpit", "brand", "packaging"})
_ROOT_DOCS = (
    "LICENSE",
    "README.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "MCP.md",
    "INTEGRATIONS.md",
    "WORKTREES.md",
    "CAPABILITY-MATRIX.md",
    "COMPARISON.md",
    "DOGFOODING.md",
    "openapi.json",
)
_STANDALONE_GITIGNORE = """# Byte-compiled / caches
__pycache__/
*.py[cod]
*$py.class
.pytest_cache/
.mypy_cache/
.ruff_cache/

# Distribution / packaging
build/
dist/
*.egg-info/

# Virtual environments
.venv/
venv/
ENV/

# Local AllHarness runtime state & ephemeral tokens
.allharness/runtime.json
.allharness/gateway-token
var/
*.db
*.db-shm
*.db-wal

# OS metadata
.DS_Store
Thumbs.db
"""


def _detect_standalone_repo_root(src_root: Path) -> Path | None:
    """Return parent directory when `src_root` is `<oss-repo>/agent_board`."""
    parent_pyproj = src_root.parent / "pyproject.toml"
    if src_root.name == "agent_board" and parent_pyproj.is_file():
        try:
            text = parent_pyproj.read_text(encoding="utf-8")
            if 'packages = ["agent_board"]' in text:
                return src_root.parent
        except OSError:
            return None
    return None


def _copy_clean_tree(
    src_root: Path,
    stage_root: Path,
    *,
    profile: str,
    include_workflows: bool = True,
) -> dict[str, Any]:
    prof = "core" if str(profile or "").strip().lower() == "core" else "full"
    excluded_py = set(extensions.excluded_modules_for_core()) if prof == "core" else set()
    excluded_cockpit = set(extensions.excluded_cockpit_assets_for_core()) if prof == "core" else set()

    pkg_dir = stage_root / "agent_board"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    pkg_dir.mkdir(parents=True, exist_ok=True)

    copied = 0
    skipped = 0
    for item in sorted(src_root.iterdir()):
        name = item.name
        if name in _SKIP_NAMES or name.endswith(".pyc"):
            continue
        if item.is_file():
            if name in _INTERNAL_ONLY_FILES:
                continue
            if name in excluded_py:
                skipped += 1
                continue
            shutil.copy2(item, pkg_dir / name)
            copied += 1
        elif item.is_dir() and name == "cockpit":
            dst_cockpit = pkg_dir / "cockpit"
            dst_cockpit.mkdir(parents=True, exist_ok=True)
            for asset in sorted(item.iterdir()):
                if asset.is_file() and asset.name not in excluded_cockpit:
                    shutil.copy2(asset, dst_cockpit / asset.name)
                    copied += 1
                else:
                    skipped += 1
        elif item.is_dir() and name in _COPY_SUBDIRS:
            shutil.copytree(
                item,
                pkg_dir / name,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "dist", "build", *_LEGACY_BRAND_BLOAT),
            )
            copied += 1

    standalone_root = _detect_standalone_repo_root(src_root)
    pyproj_src = (
        standalone_root / "pyproject.toml"
        if standalone_root is not None and (standalone_root / "pyproject.toml").is_file()
        else src_root / "pyproject.toml"
    )
    if pyproj_src.is_file():
        raw_pyproj = pyproj_src.read_text(encoding="utf-8")
        pkg_pyproj = raw_pyproj.replace('name = "allharness-core"', 'name = "allharness"', 1)
        pkg_pyproj = pkg_pyproj.replace('package-dir = {agent_board = "agent_board"}', 'package-dir = {agent_board = "."}', 1)
        (pkg_dir / "pyproject.toml").write_text(pkg_pyproj, encoding="utf-8")

        stage_pyproj = pkg_pyproj
        if prof == "core":
            stage_pyproj = stage_pyproj.replace('name = "allharness"', 'name = "allharness-core"', 1)
        stage_pyproj = stage_pyproj.replace('package-dir = {agent_board = "."}', 'package-dir = {agent_board = "agent_board"}', 1)
        (stage_root / "pyproject.toml").write_text(stage_pyproj, encoding="utf-8")

    for doc_name in _ROOT_DOCS:
        doc_path = (
            standalone_root / doc_name
            if standalone_root is not None and (standalone_root / doc_name).is_file()
            else src_root / doc_name
        )
        if doc_path.is_file():
            shutil.copy2(doc_path, stage_root / doc_name)

    docs_src = (
        standalone_root / "docs"
        if standalone_root is not None and (standalone_root / "docs").is_dir()
        else src_root / "docs"
    )
    if docs_src.is_dir():
        shutil.copytree(
            docs_src,
            stage_root / "docs",
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "Thumbs.db"),
        )
        copied += 1

    gitignore_src = (
        standalone_root / ".gitignore"
        if standalone_root is not None and (standalone_root / ".gitignore").is_file()
        else None
    )
    if gitignore_src is not None:
        shutil.copy2(gitignore_src, stage_root / ".gitignore")
    else:
        (stage_root / ".gitignore").write_text(_STANDALONE_GITIGNORE, encoding="utf-8")

    exported_workflows: list[str] = []
    if include_workflows:
        gh_tpl_dir = src_root / "packaging" / "github"
        if gh_tpl_dir.is_dir():
            shutil.copytree(
                gh_tpl_dir,
                stage_root / ".github",
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
        wf_sources: dict[str, Path] = {}
        pkg_wf_dir = src_root / "packaging" / "workflows"
        if pkg_wf_dir.is_dir():
            for wf_file in sorted(pkg_wf_dir.iterdir()):
                if wf_file.is_file() and wf_file.suffix.lower() in (".yml", ".yaml"):
                    wf_sources[wf_file.name] = wf_file
        if standalone_root is not None:
            repo_wf_dir = standalone_root / ".github" / "workflows"
            if repo_wf_dir.is_dir():
                for wf_file in sorted(repo_wf_dir.iterdir()):
                    if wf_file.is_file() and wf_file.suffix.lower() in (".yml", ".yaml"):
                        wf_sources[wf_file.name] = wf_file
        if wf_sources:
            wf_dst = stage_root / ".github" / "workflows"
            wf_dst.mkdir(parents=True, exist_ok=True)
            for wf_name in sorted(wf_sources):
                shutil.copy2(wf_sources[wf_name], wf_dst / wf_name)
                exported_workflows.append(wf_name)
                copied += 1

    return {
        "profile": prof,
        "copied": copied,
        "skipped": skipped,
        "excludedPyCount": len(excluded_py),
        "excludedCockpitCount": len(excluded_cockpit),
        "workflows": exported_workflows,
        "pkgDir": pkg_dir,
    }


def _check_python_syntax(pkg_dir: Path) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    for py_file in sorted(pkg_dir.rglob("*.py")):
        try:
            src = py_file.read_text(encoding="utf-8")
            ast.parse(src, filename=str(py_file))
        except SyntaxError as exc:
            errors.append({
                "file": py_file.relative_to(pkg_dir).as_posix(),
                "line": exc.lineno or 0,
                "error": str(exc.msg),
            })
    return errors


def export_cleanroom_bundle(
    src_root: str | Path,
    out_dir: str | Path | None = None,
    *,
    profile: str = "full",
    dry_run: bool = True,
    strict_cleanroom: bool = True,
    include_workflows: bool = True,
) -> dict[str, Any]:
    """Export or dry-run validate a standalone cleanroom AllHarness package."""
    src = Path(src_root).resolve()
    if not src.is_dir():
        return {"ok": False, "error": f"source directory not found: {src}"}

    def _run_in(target_stage: Path) -> dict[str, Any]:
        stats = _copy_clean_tree(
            src,
            target_stage,
            profile=profile,
            include_workflows=bool(include_workflows),
        )
        pkg_dir = Path(stats["pkgDir"])
        syntax_errors = _check_python_syntax(pkg_dir)
        coupling = project_policy.scan_host_coupling(target_stage)
        ok = (len(syntax_errors) == 0) and (bool(coupling.get("ok")) or not strict_cleanroom)
        return {
            "ok": ok,
            "profile": stats["profile"],
            "dryRun": bool(dry_run),
            "outDir": "" if dry_run else str(target_stage),
            "copied": stats["copied"],
            "skipped": stats["skipped"],
            "workflows": stats["workflows"],
            "syntaxErrors": syntax_errors,
            "hostCoupling": coupling,
        }

    if dry_run or not out_dir:
        with tempfile.TemporaryDirectory(prefix="allharness-cleanroom-", ignore_cleanup_errors=True) as tmp:
            return _run_in(Path(tmp) / "bundle")

    dst = Path(out_dir).resolve()
    return _run_in(dst)
