#!/usr/bin/env python3
"""Generate PR-ready WinGet 1.6 manifests for an AllHarness Windows release.

Pure standard library. The script fills the adjacent templates with a release
version, installer URL, SHA-256 digest, project URLs, and release date, then
writes the directory layout expected by microsoft/winget-pkgs:

    manifests/a/AllHarness/Gateway/<version>/
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import os
import re
import sys
from pathlib import Path

TEMPLATE_NAMES = (
    "AllHarness.Gateway.yaml",
    "AllHarness.Gateway.installer.yaml",
    "AllHarness.Gateway.locale.en-US.yaml",
    "AllHarness.Gateway.locale.zh-CN.yaml",
)
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PLACEHOLDER_RE = re.compile(r"\{\{[A-Z0-9_]+\}\}")


class ManifestError(RuntimeError):
    """A user-actionable manifest generation failure."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def normalize_version(raw: str) -> str:
    version = raw.strip()
    if version.startswith(("v", "V")):
        version = version[1:]
    if not VERSION_RE.fullmatch(version):
        raise ManifestError(
            f"version must look like 1.2.3 or 1.2.3-rc.1 after an optional leading v: {raw!r}"
        )
    return version


def normalize_sha256(raw: str) -> str:
    digest = raw.strip().upper()
    if not SHA256_RE.fullmatch(digest):
        raise ManifestError("SHA-256 must be exactly 64 hexadecimal characters")
    return digest


def valid_date(raw: str) -> str:
    try:
        return _dt.date.fromisoformat(raw).isoformat()
    except ValueError as exc:
        raise ManifestError(f"release date must be YYYY-MM-DD: {raw!r}") from exc


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""examples:
  python update_winget_manifest.py --version 0.2.0 --sha256 <64-hex> --github-repo your-org/AllHarness
  python update_winget_manifest.py --version v0.2.0 --installer-path AllHarness-Setup-0.2.0-x64.exe --github-repo your-org/AllHarness --output-dir C:\\src\\winget-pkgs
""",
    )
    parser.add_argument("--version", required=True, help="Release version or tag, for example 0.2.0 or v0.2.0")
    digest_group = parser.add_mutually_exclusive_group(required=True)
    digest_group.add_argument("--sha256", help="SHA-256 digest of AllHarness-Setup-<version>-x64.exe")
    digest_group.add_argument("--installer-path", type=Path, help="Compute the SHA-256 from this local installer file")
    parser.add_argument("--github-repo", default="", help="GitHub owner/repo; defaults to GITHUB_REPOSITORY when present")
    parser.add_argument("--project-url", default="", help="Canonical project URL; derived from --github-repo when omitted")
    parser.add_argument("--installer-url", default="", help="Override the release installer download URL")
    parser.add_argument("--license-url", default="", help="Override the license URL written to locale manifests")
    parser.add_argument("--privacy-url", default="", help="Override the privacy/code-signing policy URL")
    parser.add_argument("--release-url", default="", help="Override the release notes URL")
    parser.add_argument("--default-branch", default="main", help="Branch used for generated license/privacy links (default: main)")
    parser.add_argument("--release-date", default="", help="Release date YYYY-MM-DD (default: today, UTC)")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("winget-pkgs"),
        help="Root of a winget-pkgs checkout, or its manifests directory (default: ./winget-pkgs)",
    )
    parser.add_argument("--force", action="store_true", help="Overwrite an existing manifest directory for the same version")
    parser.add_argument("--dry-run", action="store_true", help="Render and validate but do not write files")
    return parser.parse_args(argv)


def manifest_root(output_dir: Path, version: str) -> Path:
    base = output_dir
    if base.name.lower() != "manifests":
        base = base / "manifests"
    return base / "a" / "AllHarness" / "Gateway" / version


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        version = normalize_version(args.version)
        if args.installer_path is not None:
            installer_path = args.installer_path.expanduser().resolve()
            if not installer_path.is_file():
                raise ManifestError(f"installer file does not exist: {installer_path}")
            digest = sha256_file(installer_path)
        else:
            digest = normalize_sha256(args.sha256 or "")

        repo = (args.github_repo or os.environ.get("GITHUB_REPOSITORY", "")).strip().strip("/")
        if repo and not REPO_RE.fullmatch(repo):
            raise ManifestError(f"--github-repo must be owner/repo, got: {repo!r}")
        project_url = (args.project_url or (f"https://github.com/{repo}" if repo else "")).rstrip("/")
        if not project_url:
            raise ManifestError("pass --github-repo or --project-url so generated manifests do not contain placeholders")

        installer_url = args.installer_url.strip()
        if not installer_url:
            if not repo and "github.com" not in project_url.lower():
                raise ManifestError("pass --installer-url when the installer is not attached to a GitHub repository release")
            installer_url = f"{project_url}/releases/download/v{version}/AllHarness-Setup-{version}-x64.exe"

        branch = args.default_branch.strip() or "main"
        license_url = args.license_url.strip() or f"{project_url}/blob/{branch}/LICENSE"
        privacy_url = args.privacy_url.strip() or f"{project_url}/blob/{branch}/packaging/release/CODE_SIGNING.md"
        release_url = args.release_url.strip() or f"{project_url}/releases/tag/v{version}"
        release_date = valid_date(args.release_date) if args.release_date else _dt.datetime.now(_dt.timezone.utc).date().isoformat()

        replacements = {
            "{{VERSION}}": version,
            "{{SHA256}}": digest,
            "{{INSTALLER_URL}}": installer_url,
            "{{PROJECT_URL}}": project_url,
            "{{LICENSE_URL}}": license_url,
            "{{PRIVACY_URL}}": privacy_url,
            "{{RELEASE_URL}}": release_url,
            "{{RELEASE_DATE}}": release_date,
        }

        template_dir = Path(__file__).resolve().parent
        rendered: dict[str, str] = {}
        for name in TEMPLATE_NAMES:
            template_path = template_dir / name
            if not template_path.is_file():
                raise ManifestError(f"missing WinGet template: {template_path}")
            text = template_path.read_text(encoding="utf-8")
            for token, value in replacements.items():
                text = text.replace(token, value)
            leftovers = sorted(set(PLACEHOLDER_RE.findall(text)))
            if leftovers:
                raise ManifestError(f"unresolved placeholders in {name}: {', '.join(leftovers)}")
            if f"PackageVersion: {version}" not in text:
                raise ManifestError(f"rendered {name} does not contain the requested PackageVersion")
            if "ManifestVersion: 1.6.0" not in text:
                raise ManifestError(f"rendered {name} is not a WinGet 1.6.0 manifest")
            rendered[name] = text

        target_dir = manifest_root(args.output_dir.expanduser(), version)
        if target_dir.exists() and any(target_dir.iterdir()) and not args.force and not args.dry_run:
            raise ManifestError(f"manifest directory already exists; pass --force to overwrite: {target_dir}")

        if args.dry_run:
            print(f"[winget] dry-run OK; would write {len(rendered)} files under {target_dir}")
            for name in TEMPLATE_NAMES:
                print(f"[winget]   {target_dir / name}")
            return 0

        target_dir.mkdir(parents=True, exist_ok=True)
        for name, text in rendered.items():
            (target_dir / name).write_bytes(text.replace("\r\n", "\n").encode("utf-8"))

        print(f"[winget] wrote {len(rendered)} manifests to {target_dir}")
        for name in TEMPLATE_NAMES:
            print(f"[winget]   {(target_dir / name).as_posix()}")
        print("[winget] next: copy this version directory into a microsoft/winget-pkgs branch, run winget validation, and open the PR")
        return 0
    except ManifestError as exc:
        print(f"[winget] ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
