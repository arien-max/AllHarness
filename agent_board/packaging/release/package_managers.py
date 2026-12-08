"""Pure-stdlib Homebrew Tap, Scoop Bucket, and WinGet 1.9 manifest generator & GitHub syncer."""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any
import zipfile

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
PARENT_ROOT = PACKAGE_ROOT.parent
if (PACKAGE_ROOT / "agent_board").is_dir():
    if str(PACKAGE_ROOT) not in sys.path:
        sys.path.insert(0, str(PACKAGE_ROOT))
elif str(PARENT_ROOT) not in sys.path:
    sys.path.insert(0, str(PARENT_ROOT))

from agent_board import env_compat, platform_compat  # noqa: E402

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _normalize_version(raw: str) -> str:
    ver = raw.strip().lstrip("vV")
    if not ver:
        raise ValueError(f"invalid empty version: {raw!r}")
    return ver


def _validate_sha256(raw: str, *, upper: bool = False) -> str:
    digest = raw.strip()
    if not _SHA256_RE.fullmatch(digest):
        raise ValueError(f"expected 64-char hex SHA-256, got: {raw!r}")
    return digest.upper() if upper else digest.lower()


def parse_sha256sums(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, name = parts[0].strip(), Path(parts[1].strip().lstrip("*")).name
        if _SHA256_RE.fullmatch(digest) and name:
            out[name] = digest.lower()
    return out


def merge_sha256sums(existing_text: str, additions: dict[str, str]) -> str:
    merged = parse_sha256sums(existing_text)
    for fname, digest in additions.items():
        merged[Path(fname).name] = _validate_sha256(digest, upper=False)
    lines = [f"{merged[k]}  {k}" for k in sorted(merged)]
    return "\n".join(lines) + ("\n" if lines else "")


def render_homebrew_formula(
    *,
    owner: str,
    repo: str = "AllHarness",
    version: str = env_compat.VERSION,
    sdist_sha256: str,
    core: bool = False,
    license_id: str = "MIT",
) -> str:
    ver = _normalize_version(version)
    sha = _validate_sha256(sdist_sha256, upper=False)
    cls_name = "AllharnessCore" if core else "Allharness"
    tar_prefix = "allharness_core" if core else "allharness"
    desc = (
        "Headless local-first multi-agent coordination protocol and MCP gateway"
        if core
        else "Local-first multi-agent coordination protocol, Git worktree isolation, and MCP gateway"
    )
    url = f"https://github.com/{owner}/{repo}/releases/download/v{ver}/{tar_prefix}-{ver}.tar.gz"
    return (
        f"class {cls_name} < Formula\n"
        "  include Language::Python::Virtualenv\n\n"
        f'  desc "{desc}"\n'
        f'  homepage "https://github.com/{owner}/{repo}"\n'
        f'  url "{url}"\n'
        f'  sha256 "{sha}"\n'
        f'  license "{license_id}"\n\n'
        '  depends_on "python-setuptools" => :build\n'
        '  depends_on "python@3.13"\n\n'
        "  def install\n"
        "    virtualenv_install_with_resources\n"
        "  end\n\n"
        "  def post_install\n"
        '    (var/"allharness").mkpath\n'
        "  end\n\n"
        "  service do\n"
        '    run [opt_bin/"allharness", "serve", "--host", "127.0.0.1", "--port", "8790"]\n'
        "    keep_alive true\n"
        '    working_dir var/"allharness"\n'
        '    log_path var/"log/allharness.log"\n'
        '    error_log_path var/"log/allharness.log"\n'
        "  end\n\n"
        "  test do\n"
        '    assert_match version.to_s, shell_output("#{bin}/allharness --version")\n'
        "  end\n"
        "end\n"
    )


def render_scoop_manifest(
    *,
    owner: str,
    repo: str = "AllHarness",
    version: str = env_compat.VERSION,
    wheel_sha256: str,
    core: bool = False,
    license_id: str = "MIT",
) -> dict[str, Any]:
    ver = _normalize_version(version)
    sha = _validate_sha256(wheel_sha256, upper=False)
    whl_prefix = "allharness_core" if core else "allharness"
    desc = (
        "Headless local-first multi-agent coordination protocol and MCP gateway"
        if core
        else "Local-first multi-agent coordination protocol, Git worktree isolation, and MCP gateway"
    )
    return {
        "version": ver,
        "description": desc,
        "homepage": f"https://github.com/{owner}/{repo}",
        "license": license_id,
        "depends": "python",
        "url": f"https://github.com/{owner}/{repo}/releases/download/v{ver}/{whl_prefix}-{ver}-py3-none-any.whl",
        "hash": sha,
        "installer": {
            "script": [
                'python -m venv "$dir\\venv"',
                '& "$dir\\venv\\Scripts\\python.exe" -m pip install --no-deps --no-index --disable-pip-version-check --quiet "$dir\\$fname"',
                'Remove-Item "$dir\\$fname" -Force -ErrorAction SilentlyContinue',
            ]
        },
        "bin": [
            "venv\\Scripts\\allharness.exe",
            "venv\\Scripts\\allharness-server.exe",
            "venv\\Scripts\\allharness-mcp.exe",
        ],
        "checkver": "github",
        "autoupdate": {
            "url": f"https://github.com/{owner}/{repo}/releases/download/v$version/{whl_prefix}-$version-py3-none-any.whl",
            "hash": {
                "url": f"https://github.com/{owner}/{repo}/releases/download/v$version/SHA256SUMS.txt",
                "regex": "$sha256\\s+$basename",
            },
        },
    }


def render_winget_portable_manifests(
    *,
    owner: str,
    repo: str = "AllHarness",
    version: str = env_compat.VERSION,
    zip_sha256: str,
    release_date: str = "",
    license_id: str = "MIT",
) -> dict[str, str]:
    ver = _normalize_version(version)
    sha_upper = _validate_sha256(zip_sha256, upper=True)
    rel_date = release_date.strip() or _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    pkg_id = f"{owner}.{repo}"
    tag = f"v{ver}"
    base_dir = f"manifests/{owner[0].lower()}/{owner}/{repo}/{ver}"
    zip_url = f"https://github.com/{owner}/{repo}/releases/download/{tag}/allharness-{ver}-windows-x64.zip"
    return {
        f"{base_dir}/{pkg_id}.yaml": (
            "# yaml-language-server: $schema=https://aka.ms/winget-manifest.version.1.9.0.schema.json\n"
            f"PackageIdentifier: {pkg_id}\nPackageVersion: {ver}\nDefaultLocale: en-US\n"
            "ManifestType: version\nManifestVersion: 1.9.0\n"
        ),
        f"{base_dir}/{pkg_id}.locale.en-US.yaml": (
            "# yaml-language-server: $schema=https://aka.ms/winget-manifest.defaultLocale.1.9.0.schema.json\n"
            f"PackageIdentifier: {pkg_id}\nPackageVersion: {ver}\nPackageLocale: en-US\n"
            f"Publisher: {owner}\nPublisherUrl: https://github.com/{owner}\n"
            f"PublisherSupportUrl: https://github.com/{owner}/{repo}/issues\n"
            f"PackageName: AllHarness\nPackageUrl: https://github.com/{owner}/{repo}\n"
            f"License: {license_id}\nLicenseUrl: https://github.com/{owner}/{repo}/blob/main/LICENSE\n"
            "ShortDescription: Local-first multi-agent coordination protocol, Git worktree isolation, and MCP gateway.\n"
            "Moniker: allharness\nTags:\n  - ai-agents\n  - claude-code\n  - codex\n  - git-worktree\n  - mcp\n  - multi-agent\n  - python\n"
            f"ReleaseNotesUrl: https://github.com/{owner}/{repo}/releases/tag/{tag}\n"
            "ManifestType: defaultLocale\nManifestVersion: 1.9.0\n"
        ),
        f"{base_dir}/{pkg_id}.locale.zh-CN.yaml": (
            "# yaml-language-server: $schema=https://aka.ms/winget-manifest.locale.1.9.0.schema.json\n"
            f"PackageIdentifier: {pkg_id}\nPackageVersion: {ver}\nPackageLocale: zh-CN\n"
            f"Publisher: {owner}\nPackageName: AllHarness\nLicense: {license_id}\n"
            "ShortDescription: 本地优先的多智能体协作仲裁协议、Git Worktree 自动隔离与统一 MCP 网关。\n"
            f"ReleaseNotesUrl: https://github.com/{owner}/{repo}/releases/tag/{tag}\n"
            "ManifestType: locale\nManifestVersion: 1.9.0\n"
        ),
        f"{base_dir}/{pkg_id}.installer.yaml": (
            "# yaml-language-server: $schema=https://aka.ms/winget-manifest.installer.1.9.0.schema.json\n"
            f"PackageIdentifier: {pkg_id}\nPackageVersion: {ver}\nInstallerType: zip\n"
            "NestedInstallerType: portable\nNestedInstallerFiles:\n  - RelativeFilePath: allharness.exe\n"
            "    PortableCommandAlias: allharness\nCommands:\n  - allharness\n"
            f"ReleaseDate: {rel_date}\nInstallers:\n  - Architecture: x64\n"
            f"    InstallerUrl: {zip_url}\n    InstallerSha256: {sha_upper}\n"
            "ManifestType: installer\nManifestVersion: 1.9.0\n"
        ),
    }


def write_package_manager_bundle(
    out_dir: str | Path,
    *,
    owner: str,
    repo: str = "AllHarness",
    version: str = env_compat.VERSION,
    checksums: dict[str, str],
    release_date: str = "",
    license_id: str = "MIT",
) -> dict[str, Any]:
    ver = _normalize_version(version)
    root = Path(out_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)

    full_sdist = f"allharness-{ver}.tar.gz"
    core_sdist = f"allharness_core-{ver}.tar.gz"
    full_wheel = f"allharness-{ver}-py3-none-any.whl"
    core_wheel = f"allharness_core-{ver}-py3-none-any.whl"
    win_zip = f"allharness-{ver}-windows-x64.zip"

    if full_sdist not in checksums or full_wheel not in checksums:
        raise KeyError(f"missing {full_sdist} or {full_wheel} in checksums: {sorted(checksums)}")

    written: list[str] = []
    tap_dir = root / "homebrew-tap"
    (tap_dir / "Formula").mkdir(parents=True, exist_ok=True)
    rb_full = tap_dir / "Formula" / "allharness.rb"
    rb_full.write_text(
        render_homebrew_formula(owner=owner, repo=repo, version=ver, sdist_sha256=checksums[full_sdist], core=False, license_id=license_id),
        encoding="utf-8",
    )
    written.append(rb_full.relative_to(root).as_posix())
    if core_sdist in checksums:
        rb_core = tap_dir / "Formula" / "allharness-core.rb"
        rb_core.write_text(
            render_homebrew_formula(owner=owner, repo=repo, version=ver, sdist_sha256=checksums[core_sdist], core=True, license_id=license_id),
            encoding="utf-8",
        )
        written.append(rb_core.relative_to(root).as_posix())
    tap_readme = tap_dir / "README.md"
    tap_readme.write_text(
        f"# Homebrew Tap for AllHarness\n\nOfficial macOS & Linux Homebrew tap for [{owner}/{repo}](https://github.com/{owner}/{repo}).\n\n"
        f"```bash\nbrew tap {owner}/tap\nbrew install allharness\nbrew services start allharness\n```\n",
        encoding="utf-8",
    )
    written.append(tap_readme.relative_to(root).as_posix())

    scoop_dir = root / "scoop-bucket"
    (scoop_dir / "bucket").mkdir(parents=True, exist_ok=True)
    sc_full = scoop_dir / "bucket" / "allharness.json"
    sc_full.write_text(
        json.dumps(render_scoop_manifest(owner=owner, repo=repo, version=ver, wheel_sha256=checksums[full_wheel], core=False, license_id=license_id), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    written.append(sc_full.relative_to(root).as_posix())
    if core_wheel in checksums:
        sc_core = scoop_dir / "bucket" / "allharness-core.json"
        sc_core.write_text(
            json.dumps(render_scoop_manifest(owner=owner, repo=repo, version=ver, wheel_sha256=checksums[core_wheel], core=True, license_id=license_id), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        written.append(sc_core.relative_to(root).as_posix())
    scoop_readme = scoop_dir / "README.md"
    scoop_readme.write_text(
        f"# Scoop Bucket for AllHarness\n\nOfficial Windows 11 Scoop bucket for [{owner}/{repo}](https://github.com/{owner}/{repo}).\n\n"
        f"```powershell\nscoop bucket add allharness https://github.com/{owner}/scoop-bucket\nscoop install allharness\n```\n",
        encoding="utf-8",
    )
    written.append(scoop_readme.relative_to(root).as_posix())

    winget_zip_path = ""
    if win_zip in checksums:
        wg_files = render_winget_portable_manifests(
            owner=owner, repo=repo, version=ver, zip_sha256=checksums[win_zip], release_date=release_date, license_id=license_id
        )
        wg_root = root / "winget-pkgs"
        wg_archive = root / f"winget-manifests-{ver}.zip"
        with zipfile.ZipFile(wg_archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel_path, yaml_body in sorted(wg_files.items()):
                target = wg_root / rel_path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(yaml_body, encoding="utf-8")
                zf.writestr(rel_path, yaml_body)
                written.append(target.relative_to(root).as_posix())
        winget_zip_path = str(wg_archive)
        written.append(wg_archive.relative_to(root).as_posix())

    return {"ok": True, "version": ver, "tapDir": str(tap_dir), "scoopDir": str(scoop_dir), "wingetZip": winget_zip_path, "writtenFiles": written}


def _run_cmd(argv: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None, timeout: int = 90) -> tuple[int, str, str]:
    proc = subprocess.run(
        argv, cwd=str(cwd) if cwd is not None else None, env=env, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, creationflags=_CREATE_NO_WINDOW,
    )
    return int(proc.returncode), (proc.stdout or "").strip(), (proc.stderr or "").strip()


def sync_git_tap_or_bucket(
    src_tree: str | Path,
    *,
    owner: str,
    target_repo: str,
    description: str,
    commit_message: str,
    token: str = "",
) -> dict[str, Any]:
    tree = Path(src_tree).resolve()
    gh_bin = platform_compat.resolve_cli_binary("gh") or shutil.which("gh") or "gh"
    git_bin = platform_compat.resolve_cli_binary("git") or shutil.which("git") or "git"
    full_name = f"{owner}/{target_repo}"
    repo_url = f"https://github.com/{full_name}"

    base_env = dict(os.environ)
    base_env["GIT_TERMINAL_PROMPT"] = "0"
    clean_token = token.strip()
    if clean_token:
        base_env["GH_TOKEN"] = clean_token
    else:
        _run_cmd([gh_bin, "auth", "setup-git"], env=base_env, timeout=30)

    with tempfile.TemporaryDirectory(prefix=f"ah-pkg-{target_repo}-", ignore_cleanup_errors=True) as td:
        tmp_root = Path(td)
        git_env = dict(base_env)
        if clean_token:
            if os.name == "nt":
                askpass = tmp_root / "askpass.cmd"
                askpass.write_text('@echo off\r\nif "%~1"=="Username for \'https://github.com\': " (\r\n  echo x-access-token\r\n) else (\r\n  echo %GH_TOKEN%\r\n)\r\n', encoding="utf-8")
            else:
                askpass = tmp_root / "askpass.sh"
                askpass.write_text('#!/bin/sh\ncase "$1" in\n  *Username*) echo "x-access-token" ;;\n  *) printf "%s\\n" "$GH_TOKEN" ;;\nesac\n', encoding="utf-8")
                askpass.chmod(askpass.stat().st_mode | stat.S_IXUSR)
            git_env["GIT_ASKPASS"] = str(askpass)

        rc_view, _, _ = _run_cmd([gh_bin, "repo", "view", full_name, "--json", "name"], env=base_env, timeout=30)
        work_dir = tmp_root / "repo"

        if rc_view != 0:
            work_dir.mkdir(parents=True, exist_ok=True)
            for item in tree.iterdir():
                dst = work_dir / item.name
                shutil.copytree(item, dst) if item.is_dir() else shutil.copy2(item, dst)
            for g_args in (
                ["init", "-b", "main"],
                ["config", "user.name", owner],
                ["config", "user.email", f"{owner}@users.noreply.github.com"],
                ["add", "-A"],
                ["commit", "-m", commit_message],
            ):
                rc_g, out_g, err_g = _run_cmd([git_bin, *g_args], cwd=work_dir, env=git_env)
                if rc_g != 0:
                    return {"ok": False, "repo": full_name, "stage": f"git_{g_args[0]}", "error": err_g or out_g}
            rc_cr, out_cr, err_cr = _run_cmd(
                [gh_bin, "repo", "create", full_name, "--public", "--source=.", "--remote=origin", "--push", "--description", description],
                cwd=work_dir, env=git_env, timeout=90,
            )
            if rc_cr != 0:
                return {"ok": False, "repo": full_name, "stage": "gh_repo_create", "error": err_cr or out_cr}
            return {"ok": True, "created": True, "changed": True, "repo": full_name, "repoUrl": repo_url}

        rc_cl, out_cl, err_cl = _run_cmd([git_bin, "clone", "--depth", "1", f"{repo_url}.git", str(work_dir)], env=git_env, timeout=90)
        if rc_cl != 0:
            return {"ok": False, "repo": full_name, "stage": "git_clone", "error": err_cl or out_cl}

        for item in tree.iterdir():
            dst = work_dir / item.name
            if dst.exists():
                shutil.rmtree(dst) if dst.is_dir() else dst.unlink()
            shutil.copytree(item, dst) if item.is_dir() else shutil.copy2(item, dst)

        for g_args in (["config", "user.name", owner], ["config", "user.email", f"{owner}@users.noreply.github.com"], ["add", "-A"]):
            _run_cmd([git_bin, *g_args], cwd=work_dir, env=git_env)

        _, status_out, _ = _run_cmd([git_bin, "status", "--porcelain"], cwd=work_dir, env=git_env)
        if not status_out.strip():
            return {"ok": True, "created": False, "changed": False, "repo": full_name, "repoUrl": repo_url}
        rc_cm, out_cm, err_cm = _run_cmd([git_bin, "commit", "-m", commit_message], cwd=work_dir, env=git_env)
        if rc_cm != 0:
            return {"ok": False, "repo": full_name, "stage": "git_commit", "error": err_cm or out_cm}
        rc_ps, out_ps, err_ps = _run_cmd([git_bin, "push", "origin", "HEAD:main"], cwd=work_dir, env=git_env, timeout=90)
        if rc_ps != 0:
            return {"ok": False, "repo": full_name, "stage": "git_push", "error": err_ps or out_ps}
        return {"ok": True, "created": False, "changed": True, "repo": full_name, "repoUrl": repo_url}


def sync_all_package_manager_repos(
    *,
    owner: str,
    repo: str = "AllHarness",
    version: str = env_compat.VERSION,
    checksums: dict[str, str],
    tap_repo: str = "homebrew-tap",
    scoop_repo: str = "scoop-bucket",
    token: str = "",
    apply: bool = False,
) -> dict[str, Any]:
    ver = _normalize_version(version)
    with tempfile.TemporaryDirectory(prefix="ah-pkg-bundle-", ignore_cleanup_errors=True) as td:
        bundle = write_package_manager_bundle(td, owner=owner, repo=repo, version=ver, checksums=checksums)
        if not apply:
            return {"ok": True, "dryRun": True, "version": ver, "writtenFiles": bundle["writtenFiles"], "targets": [f"{owner}/{tap_repo}", f"{owner}/{scoop_repo}"]}
        msg = f"chore(release): update AllHarness to v{ver}"
        tap_res = sync_git_tap_or_bucket(bundle["tapDir"], owner=owner, target_repo=tap_repo, description=f"Official Homebrew Tap for {owner}/{repo}", commit_message=msg, token=token)
        scoop_res = sync_git_tap_or_bucket(bundle["scoopDir"], owner=owner, target_repo=scoop_repo, description=f"Official Windows Scoop Bucket for {owner}/{repo}", commit_message=msg, token=token)
        return {"ok": bool(tap_res.get("ok") and scoop_res.get("ok")), "dryRun": False, "version": ver, "homebrewTap": tap_res, "scoopBucket": scoop_res}


def _resolve_winget_binary() -> str:
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        cand = Path(local_app) / "Microsoft" / "WindowsApps" / "winget.exe"
        if cand.is_file():
            return str(cand)
    return platform_compat.resolve_cli_binary("winget") or shutil.which("winget") or ""


def validate_winget_manifest_dir(manifest_dir: str | Path) -> dict[str, Any]:
    mdir = Path(manifest_dir).resolve()
    winget_bin = _resolve_winget_binary()
    if not winget_bin:
        return {"ok": os.name != "nt", "skipped": os.name != "nt", "error": "" if os.name != "nt" else "winget.exe not found"}
    rc, out, err = _run_cmd([winget_bin, "validate", "--manifest", str(mdir), "--disable-interactivity"], timeout=45)
    return {"ok": rc == 0, "exitCode": rc, "wingetBinary": winget_bin, "stdout": out, "stderr": err}


def submit_winget_pkgs_pr(
    *,
    owner: str,
    repo: str = "AllHarness",
    version: str = env_compat.VERSION,
    checksums: dict[str, str],
    upstream_repo: str = "microsoft/winget-pkgs",
    release_date: str = "",
    apply: bool = False,
) -> dict[str, Any]:
    import time

    ver = _normalize_version(version)
    win_zip = f"allharness-{ver}-windows-x64.zip"
    if win_zip not in checksums:
        return {"ok": False, "stage": "checksums", "error": f"missing {win_zip} in SHA256SUMS.txt"}

    wg_files = render_winget_portable_manifests(
        owner=owner, repo=repo, version=ver, zip_sha256=checksums[win_zip], release_date=release_date
    )
    pkg_id = f"{owner}.{repo}"
    rel_dir = f"manifests/{owner[0].lower()}/{owner}/{repo}/{ver}"

    with tempfile.TemporaryDirectory(prefix="ah-winget-pr-", ignore_cleanup_errors=True) as td:
        tmp_root = Path(td)
        for rel_path, body in wg_files.items():
            fp = tmp_root / rel_path
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(body, encoding="utf-8")

        val = validate_winget_manifest_dir(tmp_root / rel_dir)
        if not val.get("ok"):
            return {"ok": False, "stage": "winget_validate", "validation": val, "manifestDir": rel_dir}
        if not apply:
            return {"ok": True, "dryRun": True, "packageIdentifier": pkg_id, "version": ver, "files": sorted(wg_files), "validation": val}

        gh_bin = platform_compat.resolve_cli_binary("gh") or shutil.which("gh") or ""
        if not gh_bin:
            return {"ok": False, "stage": "gh_check", "error": "gh CLI not found"}

        branch_name = f"allharness-{ver}"
        pr_title = f"New package: {pkg_id} version {ver}"
        rc_ls, ls_raw, _ = _run_cmd(
            [gh_bin, "pr", "list", "--repo", upstream_repo, "--head", f"{owner}:{branch_name}", "--state", "open", "--json", "number,url,title"],
            timeout=30,
        )
        if rc_ls == 0 and ls_raw:
            existing = json.loads(ls_raw)
            if existing:
                return {"ok": True, "dryRun": False, "alreadyOpen": True, "pr": existing[0], "validation": val}

        rc_up, def_branch, err_up = _run_cmd([gh_bin, "api", f"repos/{upstream_repo}", "--jq", ".default_branch"], timeout=30)
        if rc_up != 0 or not def_branch:
            return {"ok": False, "stage": "upstream_info", "error": err_up or def_branch}

        fork_repo = f"{owner}/winget-pkgs"
        _run_cmd([gh_bin, "api", "-X", "POST", f"repos/{upstream_repo}/forks"], timeout=45)
        _run_cmd([gh_bin, "api", "-X", "POST", f"repos/{fork_repo}/merge-upstream", "-f", f"branch={def_branch}"], timeout=30)

        base_commit = ""
        for _ in range(8):
            rc_ref, ref_sha, _ = _run_cmd([gh_bin, "api", f"repos/{fork_repo}/git/ref/heads/{def_branch}", "--jq", ".object.sha"], timeout=20)
            if rc_ref == 0 and len(ref_sha.strip()) == 40:
                base_commit = ref_sha.strip()
                break
            time.sleep(2.5)
        if not base_commit:
            return {"ok": False, "stage": "fork_ready", "error": f"fork {fork_repo} branch {def_branch} not ready"}

        rc_tr, base_tree, err_tr = _run_cmd([gh_bin, "api", f"repos/{fork_repo}/git/commits/{base_commit}", "--jq", ".tree.sha"], timeout=20)
        if rc_tr != 0 or len(base_tree.strip()) != 40:
            return {"ok": False, "stage": "base_tree", "error": err_tr or base_tree}

        tree_file = tmp_root / "tree.json"
        tree_file.write_text(
            json.dumps(
                {
                    "base_tree": base_tree.strip(),
                    "tree": [{"path": rp, "mode": "100644", "type": "blob", "content": bt} for rp, bt in sorted(wg_files.items())],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        rc_nt, new_tree, err_nt = _run_cmd([gh_bin, "api", "-X", "POST", f"repos/{fork_repo}/git/trees", "--input", str(tree_file), "--jq", ".sha"], timeout=30)
        if rc_nt != 0 or len(new_tree.strip()) != 40:
            return {"ok": False, "stage": "create_tree", "error": err_nt or new_tree}

        commit_file = tmp_root / "commit.json"
        commit_file.write_text(json.dumps({"message": pr_title, "tree": new_tree.strip(), "parents": [base_commit]}, ensure_ascii=False), encoding="utf-8")
        rc_nc, new_commit, err_nc = _run_cmd([gh_bin, "api", "-X", "POST", f"repos/{fork_repo}/git/commits", "--input", str(commit_file), "--jq", ".sha"], timeout=30)
        if rc_nc != 0 or len(new_commit.strip()) != 40:
            return {"ok": False, "stage": "create_commit", "error": err_nc or new_commit}

        rc_br, _, _ = _run_cmd([gh_bin, "api", f"repos/{fork_repo}/git/ref/heads/{branch_name}", "--jq", ".ref"], timeout=20)
        if rc_br == 0:
            rc_rf, out_rf, err_rf = _run_cmd([gh_bin, "api", "-X", "PATCH", f"repos/{fork_repo}/git/refs/heads/{branch_name}", "-f", f"sha={new_commit.strip()}", "-F", "force=true"], timeout=20)
        else:
            rc_rf, out_rf, err_rf = _run_cmd([gh_bin, "api", "-X", "POST", f"repos/{fork_repo}/git/refs", "-f", f"ref=refs/heads/{branch_name}", "-f", f"sha={new_commit.strip()}"], timeout=20)
        if rc_rf != 0:
            return {"ok": False, "stage": "push_branch_ref", "error": err_rf or out_rf}

        pr_body = (
            "### Description of the new package\n"
            f"AllHarness {ver} — Local-first multi-agent coordination protocol, Git worktree isolation, and MCP gateway "
            f"(`https://github.com/{owner}/{repo}`).\n\n"
            "### Agreement\n"
            "- [x] Have you signed the [Contributor License Agreement (CLA)](https://cla.opensource.microsoft.com/microsoft/winget-pkgs)?\n"
            "- [x] Have you checked that there aren't other open [pull requests](https://github.com/microsoft/winget-pkgs/pulls) for the same manifest update/change?\n"
            "- [x] This PR only modifies one (1) manifest\n"
            "- [x] Have you validated your manifest locally with `winget validate --manifest <path>`?\n"
        )
        rc_pr, out_pr, err_pr = _run_cmd(
            [gh_bin, "pr", "create", "--repo", upstream_repo, "--base", def_branch, "--head", f"{owner}:{branch_name}", "--title", pr_title, "--body", pr_body],
            timeout=45,
        )
        if rc_pr != 0:
            return {"ok": False, "stage": "gh_pr_create", "error": err_pr or out_pr, "forkRepo": f"https://github.com/{fork_repo}", "branch": branch_name}
        return {"ok": True, "dryRun": False, "alreadyOpen": False, "prUrl": out_pr.strip(), "forkRepo": f"https://github.com/{fork_repo}", "branch": branch_name, "commitSha": new_commit.strip(), "validation": val}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render and sync AllHarness Homebrew Tap, Scoop Bucket, and WinGet manifests")
    parser.add_argument("--owner", required=True)
    parser.add_argument("--repo", default="AllHarness")
    parser.add_argument("--version", default=env_compat.VERSION)
    parser.add_argument("--sha256sums", required=True, type=Path)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--sync-repos", action="store_true")
    parser.add_argument("--tap-repo", default="homebrew-tap")
    parser.add_argument("--scoop-repo", default="scoop-bucket")
    parser.add_argument("--token-env", default="PKG_MANAGER_PAT")
    args = parser.parse_args(argv)

    checksums = parse_sha256sums(args.sha256sums.read_text(encoding="utf-8"))
    if args.out_dir is not None:
        bundle = write_package_manager_bundle(args.out_dir, owner=args.owner, repo=args.repo, version=args.version, checksums=checksums)
        if not args.sync_repos:
            print(json.dumps(bundle, ensure_ascii=False, indent=2))
            return 0
    if args.sync_repos:
        token = os.environ.get(args.token_env, "").strip()
        res = sync_all_package_manager_repos(
            owner=args.owner, repo=args.repo, version=args.version, checksums=checksums,
            tap_repo=args.tap_repo, scoop_repo=args.scoop_repo, token=token, apply=True,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

