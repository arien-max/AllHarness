"""Git-native cryptographic provenance anchoring and CI PR verification gate.

Bridges local tamper-evident SQLite verification ledgers (``evidence_ledger.py``)
with portable Git-native provenance stored in ``refs/notes/allharness``:
- ``build_attestation`` constructs a deterministic ``allharness.provenance.v1`` JSON
  payload with ``gateway_verified`` counts, workflow distinct-reviewer check, tree
  hash, and ``canonicalSha256``.
- ``anchor_attestation_to_git_notes`` optionally signs with OpenSSH (``ssh-keygen -Y sign``)
  and local HMAC, then attaches the attestation to a commit via ``git notes``.
- ``verify_git_provenance`` validates ``refs/notes/allharness`` across a commit or
  ``base..head`` range for zero-dependency CI PR gating (``allharness verify-pr``).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from typing import Any

from . import evidence_ledger

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DEFAULT_NOTES_REF = "refs/notes/allharness"
SCHEMA_VERSION = "allharness.provenance.v1"


def _git(repo_root: Path, args: list[str], *, timeout: int = 15) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        return int(proc.returncode), (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def _canonical_json(obj: dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sign_ssh(payload_text: str, key_path: Path, namespace: str = "allharness") -> str:
    if not key_path.is_file() or not shutil.which("ssh-keygen"):
        return ""
    with tempfile.TemporaryDirectory(prefix="ah-ssh-sign-", ignore_cleanup_errors=True) as tmp:
        msg_file = Path(tmp) / "attestation.json"
        msg_file.write_text(payload_text, encoding="utf-8")
        try:
            proc = subprocess.run(
                ["ssh-keygen", "-Y", "sign", "-f", str(key_path), "-n", namespace, str(msg_file)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                creationflags=_CREATE_NO_WINDOW,
            )
            sig_file = Path(str(msg_file) + ".sig")
            if proc.returncode == 0 and sig_file.is_file():
                return sig_file.read_text(encoding="utf-8", errors="replace").strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


def _verify_ssh(payload_text: str, sig_text: str, allowed_signers: Path, *, principal: str = "", namespace: str = "allharness") -> tuple[bool, str]:
    if not sig_text:
        return False, "missing sshSignature"
    if not allowed_signers.is_file():
        return False, f"allowed_signers file not found: {allowed_signers}"
    if not shutil.which("ssh-keygen"):
        return False, "ssh-keygen not found on PATH"
    signer_id = principal.strip()
    if not signer_id:
        try:
            for line in allowed_signers.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip()
                if s and not s.startswith("#"):
                    signer_id = s.split()[0]
                    break
        except OSError:
            pass
    if not signer_id:
        return False, "no principal found in allowed_signers"
    with tempfile.TemporaryDirectory(prefix="ah-ssh-vfy-", ignore_cleanup_errors=True) as tmp:
        sig_file = Path(tmp) / "attestation.json.sig"
        sig_file.write_text(sig_text + "\n", encoding="utf-8")
        try:
            proc = subprocess.run(
                ["ssh-keygen", "-Y", "verify", "-f", str(allowed_signers), "-I", signer_id, "-n", namespace, "-s", str(sig_file)],
                input=payload_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                creationflags=_CREATE_NO_WINDOW,
            )
            if proc.returncode == 0:
                return True, ""
            return False, (proc.stderr or proc.stdout or "ssh signature verify failed").strip()
        except (OSError, subprocess.SubprocessError) as exc:
            return False, str(exc)


def build_attestation(storage: Any, task_id: int, repo_root: str | Path, *, target_commit: str = "HEAD") -> dict[str, Any]:
    """Assemble a canonical provenance attestation for ``task_id`` at ``target_commit``."""
    root = Path(repo_root).resolve()
    task, _, _ = storage.get_task_full(int(task_id))
    if not task:
        return {"ok": False, "error": f"Task #{task_id} not found"}

    c_head, git_head, err_h = _git(root, ["rev-parse", str(target_commit or "HEAD")])
    if c_head != 0 or not git_head:
        return {"ok": False, "error": err_h or f"Cannot resolve commit {target_commit}"}
    _, tree_hash, _ = _git(root, ["rev-parse", f"{git_head}^{{tree}}"])

    verifs = evidence_ledger.list_verifications(storage, task_id=int(task_id))
    gw_pass = [v for v in verifs if v.get("provenance") == "gateway_verified" and v.get("passed")]
    gw_fail = [v for v in verifs if v.get("provenance") == "gateway_verified" and not v.get("passed")]
    self_rep = [v for v in verifs if v.get("provenance") != "gateway_verified"]
    wf = evidence_ledger.get_workflow(storage, int(task_id)) or {}
    chain = evidence_ledger.verify_chain(storage, task_id=int(task_id))

    author = str(wf.get("author") or task.get("agent") or "").strip()
    reviewer = str(wf.get("reviewer") or "").strip()
    distinct_reviewer = bool(reviewer and author and reviewer != author)

    core_payload = {
        "schema": SCHEMA_VERSION,
        "taskId": int(task_id),
        "title": str(task.get("title") or "")[:160],
        "project": str(task.get("project") or "default"),
        "scope": list(task.get("scope") or [])[:50],
        "gitHead": git_head,
        "treeHash": tree_hash,
        "createdAt": int(time.time()),
        "verifications": {
            "gatewayVerifiedPassed": len(gw_pass),
            "gatewayVerifiedFailed": len(gw_fail),
            "selfReported": len(self_rep),
            "records": [
                {
                    "id": v.get("id"),
                    "provenance": v.get("provenance"),
                    "passed": bool(v.get("passed")),
                    "exitCode": v.get("exitCode"),
                    "command": v.get("command"),
                    "gitHead": v.get("gitHead"),
                    "entryHash": v.get("entryHash"),
                }
                for v in verifs[:12]
            ],
        },
        "workflow": {
            "stage": str(wf.get("stage") or "implement"),
            "author": author,
            "reviewer": reviewer,
            "distinctReviewer": distinct_reviewer,
            "roundNo": int(wf.get("roundNo") or 1),
        },
        "ledgerVerification": {
            "valid": bool(chain.get("valid")),
            "scheme": str(chain.get("scheme") or ""),
            "head": str(chain.get("head") or ""),
            "checked": int(chain.get("checked") or 0),
        },
    }
    canonical_sha = hashlib.sha256(_canonical_json(core_payload).encode("utf-8")).hexdigest()
    attestation = dict(core_payload)
    attestation["canonicalSha256"] = canonical_sha
    return {"ok": True, "attestation": attestation, "coreCanonical": _canonical_json(core_payload)}


def anchor_attestation_to_git_notes(
    storage: Any,
    task_id: int,
    repo_root: str | Path,
    *,
    target_commit: str = "HEAD",
    notes_ref: str = DEFAULT_NOTES_REF,
    ssh_signing_key: str = "",
) -> dict[str, Any]:
    """Anchor task provenance into ``refs/notes/allharness`` (with optional SSH + HMAC signatures)."""
    root = Path(repo_root).resolve()
    built = build_attestation(storage, task_id, root, target_commit=target_commit)
    if not built.get("ok"):
        return built

    att = dict(built["attestation"])
    core_canonical = str(built["coreCanonical"])

    chain_key = ""
    try:
        chain_key = evidence_ledger._load_existing_chain_key(storage)
    except Exception:
        chain_key = ""
    if chain_key:
        att["localHmac"] = hmac.new(chain_key.encode("utf-8"), core_canonical.encode("utf-8"), hashlib.sha256).hexdigest()

    key_str = str(ssh_signing_key or os.environ.get("ALLHARNESS_SIGNING_KEY") or "").strip()
    if key_str:
        ssh_sig = _sign_ssh(core_canonical, Path(key_str).expanduser())
        if ssh_sig:
            att["sshSignature"] = ssh_sig

    note_body = json.dumps(att, ensure_ascii=False, indent=2)
    ref = str(notes_ref or DEFAULT_NOTES_REF).strip()
    commit = att["gitHead"]
    code, _, err = _git(root, ["notes", f"--ref={ref}", "add", "-f", "-m", note_body, commit], timeout=15)
    if code != 0:
        return {"ok": False, "error": err or "git notes add failed"}

    return {
        "ok": True,
        "notesRef": ref,
        "commit": commit,
        "canonicalSha256": att["canonicalSha256"],
        "sshSigned": bool(att.get("sshSignature")),
        "hmacSigned": bool(att.get("localHmac")),
        "attestation": att,
    }


def _commits_for_range(root: Path, commit_range: str) -> list[str]:
    rng = str(commit_range or "HEAD").strip()
    if ".." in rng:
        code, out, _ = _git(root, ["rev-list", rng], timeout=15)
        if code == 0 and out:
            return [ln.strip() for ln in out.splitlines() if ln.strip()][:50]
    code, sha, _ = _git(root, ["rev-parse", rng], timeout=10)
    return [sha] if code == 0 and sha else []


def verify_git_provenance(
    repo_root: str | Path,
    *,
    commit_range: str = "HEAD",
    notes_ref: str = DEFAULT_NOTES_REF,
    require_gateway_verified: bool = True,
    require_distinct_reviewer: bool = True,
    allowed_signers_file: str = "",
    principal: str = "",
) -> dict[str, Any]:
    """Verify Git-anchored AllHarness provenance notes for CI/PR gating."""
    root = Path(repo_root).resolve()
    ref = str(notes_ref or DEFAULT_NOTES_REF).strip()
    commits = _commits_for_range(root, commit_range)
    if not commits:
        return {"ok": False, "valid": False, "error": f"No commits resolved for {commit_range}", "violations": ["no_commits"]}

    violations: list[dict[str, Any]] = []
    verified_commits: list[dict[str, Any]] = []
    signers_path = Path(allowed_signers_file).expanduser() if str(allowed_signers_file or "").strip() else None

    for sha in commits:
        code, raw_note, _ = _git(root, ["notes", f"--ref={ref}", "show", sha], timeout=10)
        if code != 0 or not raw_note:
            violations.append({"commit": sha, "reason": "missing_provenance_note", "detail": f"No note in {ref}"})
            continue
        try:
            att = json.loads(raw_note)
        except json.JSONDecodeError as exc:
            violations.append({"commit": sha, "reason": "malformed_provenance_json", "detail": str(exc)})
            continue

        if att.get("schema") != SCHEMA_VERSION:
            violations.append({"commit": sha, "reason": "unsupported_schema", "detail": str(att.get("schema"))})
            continue

        recorded_sha = str(att.get("canonicalSha256") or "")
        core_fields = {
            k: att[k]
            for k in ("schema", "taskId", "title", "project", "scope", "gitHead", "treeHash", "createdAt", "verifications", "workflow", "ledgerVerification")
            if k in att
        }
        core_canonical = _canonical_json(core_fields)
        calc_sha = hashlib.sha256(core_canonical.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(recorded_sha, calc_sha):
            violations.append({"commit": sha, "reason": "canonical_sha_mismatch", "detail": "Attestation payload was tampered"})
            continue

        if str(att.get("gitHead") or "") != sha:
            violations.append({"commit": sha, "reason": "commit_mismatch", "detail": f"Note gitHead={att.get('gitHead')} != {sha}"})
            continue

        ver = att.get("verifications") or {}
        gw_passed = int(ver.get("gatewayVerifiedPassed") or 0)
        gw_failed = int(ver.get("gatewayVerifiedFailed") or 0)
        if require_gateway_verified and (gw_passed <= 0 or gw_failed > 0):
            violations.append({
                "commit": sha,
                "reason": "missing_gateway_verified_pass",
                "detail": f"gatewayVerifiedPassed={gw_passed}, gatewayVerifiedFailed={gw_failed}",
            })
            continue

        wf = att.get("workflow") or {}
        if require_distinct_reviewer and not bool(wf.get("distinctReviewer")):
            violations.append({
                "commit": sha,
                "reason": "missing_distinct_reviewer",
                "detail": f"author={wf.get('author')!r}, reviewer={wf.get('reviewer')!r}",
            })
            continue

        if signers_path is not None:
            ok_sig, sig_err = _verify_ssh(core_canonical, str(att.get("sshSignature") or ""), signers_path, principal=principal)
            if not ok_sig:
                violations.append({"commit": sha, "reason": "ssh_signature_invalid", "detail": sig_err})
                continue

        verified_commits.append({
            "commit": sha,
            "taskId": att.get("taskId"),
            "canonicalSha256": recorded_sha,
            "gatewayVerifiedPassed": gw_passed,
            "distinctReviewer": bool(wf.get("distinctReviewer")),
            "sshSigned": bool(att.get("sshSignature")),
        })

    valid = len(violations) == 0 and len(verified_commits) == len(commits)
    return {
        "ok": valid,
        "valid": valid,
        "notesRef": ref,
        "checkedCommits": len(commits),
        "verifiedCommits": verified_commits,
        "violations": violations,
    }
