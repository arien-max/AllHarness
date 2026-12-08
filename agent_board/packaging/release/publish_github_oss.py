"""Cleanroom GitHub repository & release publisher for AllHarness.

Supports:
1. Read-only account & existing repository discovery via `gh` CLI (never reads
   or logs raw authentication tokens).
2. Cleanroom standalone export (`export_cleanroom_bundle`), URL canonicalization
   to `https://github.com/<owner>/<repo>`, PEP 517 `sdist` + `wheel` building,
   and `twine check` verification.
3. Optional archival/hiding (`--visibility private`) of superseded legacy repos
   and automated creation of the flagship public repository, `v0.4.0` tag,
   GitHub Topics, and `v0.4.0` GitHub Release with wheel/sdist assets attached.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
PARENT_ROOT = PACKAGE_ROOT.parent
if (PACKAGE_ROOT / "agent_board").is_dir():
    if str(PACKAGE_ROOT) not in sys.path:
        sys.path.insert(0, str(PACKAGE_ROOT))
elif str(PARENT_ROOT) not in sys.path:
    sys.path.insert(0, str(PARENT_ROOT))

from agent_board import cleanroom_export, env_compat, platform_compat, project_policy  # noqa: E402

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_DEFAULT_TOPICS = (
    "mcp",
    "ai-agents",
    "claude-code",
    "codex",
    "multi-agent",
    "git-worktree",
    "developer-tools",
    "python",
)
_REPO_DESCRIPTION = (
    "Local-first coordination protocol for multi-agent coding "
    "(Claude Code, Codex, OpenCode, Gemini, Cursor, Zed) — zero-dep Python 3.11+ stdlib"
)


def _run_cmd(argv: list[str], *, cwd: Path | None = None, timeout: int = 60) -> tuple[int, str, str]:
    proc = subprocess.run(
        argv,
        cwd=str(cwd) if cwd is not None else None,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_CREATE_NO_WINDOW,
    )
    return int(proc.returncode), (proc.stdout or "").strip(), (proc.stderr or "").strip()


def probe_github_account() -> dict[str, Any]:
    """Read-only probe of the authenticated GitHub user, orgs, and candidate repos."""
    gh_bin = platform_compat.resolve_cli_binary("gh") or shutil.which("gh") or ""
    if not gh_bin:
        return {"ok": False, "error": "gh CLI not found"}

    rc_u, user_raw, err_u = _run_cmd([gh_bin, "api", "user", "--jq", ".login"])
    if rc_u != 0 or not user_raw.strip():
        return {"ok": False, "error": f"gh not authenticated: {err_u or user_raw}"}
    login = user_raw.strip().splitlines()[0].strip()

    rc_o, orgs_raw, _ = _run_cmd([gh_bin, "api", "user/orgs", "--jq", ".[].login"])
    orgs = [ln.strip() for ln in orgs_raw.splitlines() if ln.strip()] if rc_o == 0 else []

    repos: list[dict[str, Any]] = []
    for owner in [login, *orgs]:
        rc_r, r_raw, _ = _run_cmd([
            gh_bin,
            "repo",
            "list",
            owner,
            "--limit",
            "50",
            "--json",
            "name,nameWithOwner,visibility,description,url,isArchived,updatedAt",
        ])
        if rc_r == 0 and r_raw:
            try:
                parsed = json.loads(r_raw)
                if isinstance(parsed, list):
                    repos.extend(parsed)
            except json.JSONDecodeError:
                pass

    keywords = ("allharness", "scopebaton", "agent-board", "agent_board", "agentboard", "harness")
    related = [
        r for r in repos
        if any(
            kw in str(r.get("name") or "").lower() or kw in str(r.get("description") or "").lower()
            for kw in keywords
        )
    ]
    return {
        "ok": True,
        "ghBinary": gh_bin,
        "login": login,
        "orgs": orgs,
        "totalRepos": len(repos),
        "relatedRepos": related,
        "allRepoNames": [str(r.get("nameWithOwner") or "") for r in repos],
    }


def _rewrite_repo_urls(stage_dir: Path, owner: str, repo: str) -> list[str]:
    target_url = f"https://github.com/{owner}/{repo}"
    target_org_url = f"https://github.com/{owner}"
    rel_candidates = (
        "README.md",
        "pyproject.toml",
        ".github/ISSUE_TEMPLATE/config.yml",
        "agent_board/README.md",
        "agent_board/pyproject.toml",
        "agent_board/packaging/github/ISSUE_TEMPLATE/config.yml",
        "agent_board/packaging/release/RELEASE-v0.4.0.md",
        "agent_board/packaging/release/LAUNCH-POSTS-v0.4.0.md",
        "agent_board/packaging/release/CODE_SIGNING.md",
    )
    touched: list[str] = []
    for rel in rel_candidates:
        fp = stage_dir / rel
        if not fp.is_file():
            continue
        orig = fp.read_text(encoding="utf-8")
        updated = orig.replace("https://github.com/allharness/allharness", target_url)
        updated = updated.replace("https://github.com/orgs/allharness", target_org_url)
        updated = updated.replace("https://github.com/allharness/scoop-bucket", f"https://github.com/{owner}/scoop-bucket")
        updated = updated.replace("https://github.com/allharness/homebrew-tap", f"https://github.com/{owner}/homebrew-tap")
        updated = updated.replace("brew tap allharness/tap", f"brew tap {owner}/tap")
        if updated != orig:
            fp.write_text(updated, encoding="utf-8")
            touched.append(rel)
    return touched


def build_and_verify_distributions(stage_dir: Path, dist_dir: Path, *, core_stage_dir: Path | None = None) -> dict[str, Any]:
    import hashlib

    dist_dir.mkdir(parents=True, exist_ok=True)
    stages = [stage_dir]
    if core_stage_dir is not None:
        stages.append(core_stage_dir)

    for s_dir in stages:
        for hook in ("build_sdist", "build_wheel"):
            rc, out, err = _run_cmd(
                [sys.executable, "-c", f"import setuptools.build_meta as bm, sys; print(bm.{hook}(sys.argv[1]))", str(dist_dir)],
                cwd=s_dir,
                timeout=60,
            )
            if rc != 0:
                return {"ok": False, "error": f"{hook} ({s_dir.name}) failed: {err or out}"}
        for junk in ("build", "allharness.egg-info", "allharness_core.egg-info", "agent_board/allharness.egg-info"):
            jp = s_dir / junk
            if jp.is_dir():
                shutil.rmtree(jp, ignore_errors=True)
        for egg in s_dir.glob("*.egg-info"):
            if egg.is_dir():
                shutil.rmtree(egg, ignore_errors=True)

    built = sorted(p for p in dist_dir.iterdir() if p.is_file() and p.name != "SHA256SUMS.txt")
    rc_tw, out_tw, err_tw = _run_cmd(
        [sys.executable, "-m", "twine", "check", *[str(p) for p in built]],
        cwd=stage_dir,
        timeout=30,
    )
    if rc_tw != 0:
        return {"ok": False, "error": f"twine check failed: {err_tw or out_tw}", "files": [p.name for p in built]}

    checksum_lines = [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}" for p in built]
    sums_path = dist_dir / "SHA256SUMS.txt"
    sums_path.write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")
    all_assets = [*built, sums_path]
    return {
        "ok": True,
        "files": [str(p) for p in all_assets],
        "fileNames": [p.name for p in all_assets],
        "packageCount": len(built),
        "twineOutput": out_tw,
    }


def sync_existing_flagship_repo(
    src_root: str | Path,
    *,
    owner: str,
    repo: str = "AllHarness",
    commit_message: str = "fix(ci): support standalone repo layout in cockpit_selftest.py",
) -> dict[str, Any]:
    """Export fresh cleanroom tree and push incremental update to an existing flagship GitHub repo."""
    src = Path(src_root).resolve()
    gh_bin = platform_compat.resolve_cli_binary("gh") or shutil.which("gh") or "gh"
    git_bin = platform_compat.resolve_cli_binary("git") or shutil.which("git") or "git"
    full_name = f"{owner}/{repo}"

    _run_cmd([gh_bin, "auth", "setup-git"], timeout=30)
    with tempfile.TemporaryDirectory(prefix="allharness-sync-", ignore_cleanup_errors=True) as td:
        tmp_root = Path(td)
        stage_dir = tmp_root / "stage"
        clone_dir = tmp_root / "clone"

        exp = cleanroom_export.export_cleanroom_bundle(
            src,
            out_dir=stage_dir,
            profile="full",
            dry_run=False,
            strict_cleanroom=True,
            include_workflows=True,
        )
        if not exp.get("ok"):
            return {"ok": False, "stage": "cleanroom_export", "detail": exp}
        _rewrite_repo_urls(stage_dir, owner, repo)
        scan = project_policy.scan_host_coupling(stage_dir)
        if not scan.get("ok"):
            return {"ok": False, "stage": "post_rewrite_scan", "detail": scan}

        rc_cl, out_cl, err_cl = _run_cmd([gh_bin, "repo", "clone", full_name, str(clone_dir)], timeout=90)
        if rc_cl != 0:
            return {"ok": False, "stage": "gh_repo_clone", "error": err_cl or out_cl}

        for item in list(clone_dir.iterdir()):
            if item.name == ".git":
                continue
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
        for item in stage_dir.iterdir():
            dst = clone_dir / item.name
            if item.is_dir():
                shutil.copytree(item, dst)
            else:
                shutil.copy2(item, dst)

        for g_args in (
            ["config", "user.name", owner],
            ["config", "user.email", f"{owner}@users.noreply.github.com"],
            ["add", "-A"],
        ):
            _run_cmd([git_bin, *g_args], cwd=clone_dir)

        _, status_out, _ = _run_cmd([git_bin, "status", "--porcelain"], cwd=clone_dir)
        if not status_out.strip():
            return {"ok": True, "changed": False, "repoUrl": f"https://github.com/{full_name}"}

        rc_cm, out_cm, err_cm = _run_cmd([git_bin, "commit", "-m", commit_message], cwd=clone_dir)
        if rc_cm != 0:
            return {"ok": False, "stage": "git_commit", "error": err_cm or out_cm}
        rc_ps, out_ps, err_ps = _run_cmd([git_bin, "push", "origin", "main"], cwd=clone_dir, timeout=90)
        if rc_ps != 0:
            return {"ok": False, "stage": "git_push", "error": err_ps or out_ps}
        return {"ok": True, "changed": True, "repoUrl": f"https://github.com/{full_name}", "commitOutput": out_cm}


def check_repo_ci_runs(owner: str, repo: str = "AllHarness", limit: int = 3) -> dict[str, Any]:
    """Non-blocking JSON query of recent GitHub Actions runs and per-job conclusions."""
    gh_bin = platform_compat.resolve_cli_binary("gh") or shutil.which("gh") or ""
    if not gh_bin:
        return {"ok": False, "error": "gh CLI not found"}
    full_name = f"{owner}/{repo}"
    rc, raw, err = _run_cmd(
        [gh_bin, "run", "list", "--repo", full_name, "--limit", str(limit), "--json", "databaseId,workflowName,status,conclusion,headSha,url"],
        timeout=20,
    )
    if rc != 0:
        return {"ok": False, "error": err or raw}
    runs = json.loads(raw or "[]")
    if runs and runs[0].get("databaseId"):
        rid = str(runs[0]["databaseId"])
        rc_j, j_raw, _ = _run_cmd(
            [gh_bin, "run", "view", rid, "--repo", full_name, "--json", "status,conclusion,jobs"],
            timeout=20,
        )
        if rc_j == 0 and j_raw:
            j_data = json.loads(j_raw)
            runs[0]["jobs"] = [
                {"name": j.get("name"), "status": j.get("status"), "conclusion": j.get("conclusion")}
                for j in (j_data.get("jobs") or [])
            ]
    return {"ok": True, "repo": full_name, "runs": runs}


def publish_flagship_release(
    src_root: str | Path,
    *,
    owner: str,
    repo: str = "allharness",
    hide_repos: list[str] | None = None,
    archive_existing_same_name: bool = True,
    version: str = env_compat.VERSION,
    apply: bool = False,
) -> dict[str, Any]:
    """Export, verify, build PyPI artifacts, hide legacy repos, and publish flagship repo + GitHub Release."""
    src = Path(src_root).resolve()
    gh_bin = platform_compat.resolve_cli_binary("gh") or shutil.which("gh") or "gh"
    git_bin = platform_compat.resolve_cli_binary("git") or shutil.which("git") or "git"
    full_name = f"{owner}/{repo}"
    tag = f"v{version.lstrip('v')}"

    with tempfile.TemporaryDirectory(prefix="allharness-publish-", ignore_cleanup_errors=True) as td:
        import time

        tmp_root = Path(td)
        stage_dir = tmp_root / repo
        core_stage_dir = tmp_root / f"{repo}-core"
        dist_dir = tmp_root / "dist"

        exp = cleanroom_export.export_cleanroom_bundle(
            src,
            out_dir=stage_dir,
            profile="full",
            dry_run=False,
            strict_cleanroom=True,
            include_workflows=True,
        )
        if not exp.get("ok"):
            return {"ok": False, "stage": "cleanroom_export", "detail": exp}

        exp_core = cleanroom_export.export_cleanroom_bundle(
            src,
            out_dir=core_stage_dir,
            profile="core",
            dry_run=False,
            strict_cleanroom=True,
            include_workflows=True,
        )
        if not exp_core.get("ok"):
            return {"ok": False, "stage": "cleanroom_export_core", "detail": exp_core}

        rewritten = _rewrite_repo_urls(stage_dir, owner, repo)
        _rewrite_repo_urls(core_stage_dir, owner, repo)
        scan = project_policy.scan_host_coupling(stage_dir)
        if not scan.get("ok"):
            return {"ok": False, "stage": "post_rewrite_scan", "detail": scan}

        dist_res = build_and_verify_distributions(stage_dir, dist_dir, core_stage_dir=core_stage_dir)
        if not dist_res.get("ok"):
            return {"ok": False, "stage": "build_distributions", "detail": dist_res}

        if not apply:
            return {
                "ok": True,
                "dryRun": True,
                "targetRepo": full_name,
                "tag": tag,
                "rewrittenUrlFiles": rewritten,
                "distributions": dist_res["fileNames"],
                "copiedFiles": exp.get("copied", 0),
                "hideReposPlanned": list(hide_repos or []),
            }

        # Ensure git uses gh's authenticated HTTPS credential helper non-interactively
        _run_cmd([gh_bin, "auth", "setup-git"], timeout=30)

        hidden_actions: list[dict[str, Any]] = []
        # 1) Hide any explicitly specified old repos (never delete — switch to private)
        for old_repo in (hide_repos or []):
            old_clean = old_repo.strip()
            if not old_clean or old_clean.lower() == full_name.lower():
                continue
            rc_h, out_h, err_h = _run_cmd([
                gh_bin,
                "repo",
                "edit",
                old_clean,
                "--visibility",
                "private",
                "--accept-visibility-change-consequences",
            ])
            hidden_actions.append({
                "repo": old_clean,
                "action": "set_private",
                "ok": rc_h == 0,
                "detail": out_h or err_h,
            })

        # 2) Check if target `{owner}/{repo}` already exists; if so, rename to `{repo}-legacy` and set private
        rc_chk, chk_out, _ = _run_cmd([gh_bin, "repo", "view", full_name, "--json", "nameWithOwner,visibility"])
        if rc_chk == 0 and archive_existing_same_name:
            legacy_name = f"{repo}-legacy"
            rc_chk_leg, _, _ = _run_cmd([gh_bin, "repo", "view", f"{owner}/{legacy_name}", "--json", "name"])
            if rc_chk_leg == 0:
                legacy_name = f"{repo}-legacy-{int(time.time())}"
            rc_rn, out_rn, err_rn = _run_cmd([gh_bin, "repo", "rename", legacy_name, "--repo", full_name, "--yes"])
            if rc_rn != 0:
                return {"ok": False, "stage": "rename_existing_legacy", "error": err_rn or out_rn}
            legacy_full = f"{owner}/{legacy_name}"
            rc_pv, out_pv, err_pv = _run_cmd([
                gh_bin,
                "repo",
                "edit",
                legacy_full,
                "--visibility",
                "private",
                "--accept-visibility-change-consequences",
            ])
            hidden_actions.append({
                "repo": full_name,
                "renamedTo": legacy_full,
                "action": "renamed_and_set_private",
                "ok": rc_pv == 0,
                "detail": out_pv or err_pv,
            })
            time.sleep(2.5)

        # 3) Initialize spotless 1-commit main branch & v0.4.0 tag in stage_dir
        for g_args in (
            ["init", "-b", "main"],
            ["config", "user.name", owner],
            ["config", "user.email", f"{owner}@users.noreply.github.com"],
            ["add", "."],
            ["commit", "-m", f"feat: initial public release of AllHarness {tag}"],
            ["tag", "-a", tag, "-m", f"AllHarness {tag}"],
        ):
            rc_g, out_g, err_g = _run_cmd([git_bin, *g_args], cwd=stage_dir)
            if rc_g != 0:
                return {"ok": False, "stage": f"git_{g_args[0]}", "error": err_g or out_g}

        # 4) Create brand-new flagship public repository and push main + tag
        rc_cr, out_cr, err_cr = _run_cmd(
            [
                gh_bin,
                "repo",
                "create",
                full_name,
                "--public",
                "--source=.",
                "--remote=origin",
                "--push",
                "--description",
                _REPO_DESCRIPTION,
            ],
            cwd=stage_dir,
            timeout=120,
        )
        if rc_cr != 0:
            return {"ok": False, "stage": "gh_repo_create", "error": err_cr or out_cr, "hiddenActions": hidden_actions}

        rc_pt, out_pt, err_pt = _run_cmd([git_bin, "push", "origin", tag], cwd=stage_dir, timeout=60)
        if rc_pt != 0:
            return {"ok": False, "stage": "git_push_tag", "error": err_pt or out_pt, "repoUrl": f"https://github.com/{full_name}"}

        # 5) Configure GitHub Topics
        topic_args = [gh_bin, "repo", "edit", full_name]
        for tp in _DEFAULT_TOPICS:
            topic_args.extend(["--add-topic", tp])
        _run_cmd(topic_args, cwd=stage_dir, timeout=30)

        # 6) Publish GitHub Release v0.4.0 with bilingual release notes + sdist & wheel assets
        notes_file = stage_dir / "agent_board" / "packaging" / "release" / f"RELEASE-{tag}.md"
        if not notes_file.is_file():
            notes_file = stage_dir / "CHANGELOG.md"
        rel_cmd = [
            gh_bin,
            "release",
            "create",
            tag,
            *dist_res["files"],
            "--repo",
            full_name,
            "--title",
            f"AllHarness {tag} — Local-First Multi-Agent Coordination Protocol (Zero-Dep Python 3.11+)",
            "--notes-file",
            str(notes_file),
        ]
        rc_rel, out_rel, err_rel = _run_cmd(rel_cmd, cwd=stage_dir, timeout=90)
        if rc_rel != 0:
            return {
                "ok": False,
                "stage": "gh_release_create",
                "error": err_rel or out_rel,
                "repoUrl": f"https://github.com/{full_name}",
            }

        return {
            "ok": True,
            "dryRun": False,
            "repoUrl": f"https://github.com/{full_name}",
            "releaseUrl": out_rel.strip() or f"https://github.com/{full_name}/releases/tag/{tag}",
            "tag": tag,
            "distributions": dist_res["fileNames"],
            "topics": list(_DEFAULT_TOPICS),
            "hiddenActions": hidden_actions,
            "rewrittenUrlFiles": rewritten,
        }


def get_release_assets(owner: str, repo: str = "AllHarness", version: str = env_compat.VERSION) -> dict[str, Any]:
    """Read live GitHub Release asset metadata and SHA256SUMS.txt via `gh` CLI."""
    from agent_board.packaging.release import package_managers

    gh_bin = platform_compat.resolve_cli_binary("gh") or shutil.which("gh") or ""
    if not gh_bin:
        return {"ok": False, "error": "gh CLI not found"}
    ver = version.strip().lstrip("vV")
    tag = f"v{ver}"
    full_name = f"{owner}/{repo}"
    rc_v, raw_v, err_v = _run_cmd([gh_bin, "release", "view", tag, "--repo", full_name, "--json", "tagName,url,assets"], timeout=30)
    if rc_v != 0:
        return {"ok": False, "error": err_v or raw_v}
    rel_info = json.loads(raw_v or "{}")
    with tempfile.TemporaryDirectory(prefix="ah-rel-sums-", ignore_cleanup_errors=True) as td:
        rc_d, out_d, err_d = _run_cmd(
            [gh_bin, "release", "download", tag, "--repo", full_name, "-p", "SHA256SUMS.txt", "-D", td, "--clobber"],
            timeout=30,
        )
        if rc_d != 0:
            return {"ok": False, "error": err_d or out_d}
        sums_text = (Path(td) / "SHA256SUMS.txt").read_text(encoding="utf-8")
    return {
        "ok": True,
        "tag": tag,
        "url": rel_info.get("url", ""),
        "assets": rel_info.get("assets", []),
        "checksums": package_managers.parse_sha256sums(sums_text),
    }


def publish_package_manager_repos(
    *,
    owner: str,
    repo: str = "AllHarness",
    version: str = env_compat.VERSION,
    apply: bool = False,
) -> dict[str, Any]:
    """Fetch live SHA256SUMS.txt from GitHub Release and create/sync homebrew-tap & scoop-bucket."""
    from agent_board.packaging.release import package_managers

    rel = get_release_assets(owner, repo=repo, version=version)
    if not rel.get("ok"):
        return rel
    return package_managers.sync_all_package_manager_repos(
        owner=owner,
        repo=repo,
        version=version,
        checksums=rel["checksums"],
        apply=apply,
    )


def trigger_release_workflow(
    *,
    owner: str,
    repo: str = "AllHarness",
    workflow: str = "release-pypi.yml",
    ref: str = "main",
    target: str = "skip",
    release_tag: str = "",
) -> dict[str, Any]:
    """Dispatch `release-pypi.yml` non-interactively via `gh workflow run`."""
    gh_bin = platform_compat.resolve_cli_binary("gh") or shutil.which("gh") or ""
    if not gh_bin:
        return {"ok": False, "error": "gh CLI not found"}
    full_name = f"{owner}/{repo}"
    cmd = [gh_bin, "workflow", "run", workflow, "--repo", full_name, "--ref", ref, "-f", f"target={target}"]
    if release_tag.strip():
        cmd.extend(["-f", f"release_tag={release_tag.strip()}"])
    rc, out, err = _run_cmd(cmd, timeout=30)
    return {"ok": rc == 0, "repo": full_name, "workflow": workflow, "ref": ref, "detail": out or err}


def submit_winget_pr(
    *,
    owner: str,
    repo: str = "AllHarness",
    version: str = env_compat.VERSION,
    apply: bool = False,
) -> dict[str, Any]:
    from agent_board.packaging.release import package_managers

    rel = get_release_assets(owner, repo=repo, version=version)
    if not rel.get("ok"):
        return rel
    return package_managers.submit_winget_pkgs_pr(
        owner=owner,
        repo=repo,
        version=version,
        checksums=rel["checksums"],
        apply=apply,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe or publish AllHarness cleanroom flagship GitHub repository")
    parser.add_argument("--probe", action="store_true", help="Read-only probe of gh authenticated account and repos")
    parser.add_argument("--check-ci", action="store_true", help="Read-only JSON query of recent GitHub Actions runs")
    parser.add_argument("--sync", action="store_true", help="Export cleanroom bundle and push incremental sync commit")
    parser.add_argument("--sync-pkg-managers", action="store_true", help="Create/update homebrew-tap & scoop-bucket from live Release")
    parser.add_argument("--submit-winget-pr", action="store_true", help="Validate & submit WinGet 1.9 PR to microsoft/winget-pkgs")
    parser.add_argument("--trigger-release-wf", action="store_true", help="Dispatch release-pypi.yml workflow on GitHub")
    parser.add_argument("--release-tag", default=f"v{env_compat.VERSION}", help="Target release tag for --trigger-release-wf")
    parser.add_argument("--commit-message", default="chore(oss): sync cleanroom bundle", help="Commit message for --sync")
    parser.add_argument("--owner", default="", help="Target GitHub user or organization")
    parser.add_argument("--repo", default="AllHarness", help="Target repository name (default: AllHarness)")
    parser.add_argument("--hide-repo", action="append", default=[], help="Superseded repo (owner/name) to switch to private")
    parser.add_argument("--apply", action="store_true", help="Execute live GitHub mutations (default is dry-run)")
    args = parser.parse_args(argv)

    if args.probe:
        res = probe_github_account()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    owner = args.owner.strip()
    if not owner:
        probe = probe_github_account()
        if not probe.get("ok"):
            print(json.dumps(probe, ensure_ascii=False, indent=2))
            return 1
        orgs = [str(o) for o in (probe.get("orgs") or [])]
        owner = next((o for o in orgs if o.lower() == "allharness"), str(probe["login"]))

    if args.check_ci:
        res = check_repo_ci_runs(owner, repo=args.repo)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.sync:
        res = sync_existing_flagship_repo(PACKAGE_ROOT, owner=owner, repo=args.repo, commit_message=args.commit_message)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.sync_pkg_managers:
        res = publish_package_manager_repos(owner=owner, repo=args.repo, apply=args.apply)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.submit_winget_pr:
        res = submit_winget_pr(owner=owner, repo=args.repo, apply=args.apply)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.trigger_release_wf:
        res = trigger_release_workflow(owner=owner, repo=args.repo, release_tag=args.release_tag)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    res = publish_flagship_release(
        PACKAGE_ROOT,
        owner=owner,
        repo=args.repo,
        hide_repos=args.hide_repo,
        apply=args.apply,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
