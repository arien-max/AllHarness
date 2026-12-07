"""Controlled Research Sandbox & Artifact Blackboard for autonomous experiments.

Replaces lossy 2600-char string truncation with filesystem-backed artifact
pointers (artifact://<session>/<id>) and gives both API and CLI experts safe,
reproducible, AST-guarded Python experiment execution.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .research_guardrails import (
    OOSVault,
    compute_deflated_sharpe_ratio,
    compute_evidence_hash,
    evaluate_quant_metrics,
    scan_quant_code,
)
from .research_store import ResearchStore
from .session_discovery import _redact_secrets

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_METRICS_MARKER_RE = re.compile(r"__RESEARCH_METRICS__\s*(\{[\s\S]*?\})\s*__END_METRICS__")
_MAX_STDOUT_BYTES = 256 * 1024
_HARD_STREAM_KILL_BYTES = 2 * 1024 * 1024
_DEFAULT_SANDBOX_TIMEOUT_SEC = 45


def _safe_id(value: str, prefix: str = "id") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._-")
    return cleaned[:64] or f"{prefix}_{uuid.uuid4().hex[:8]}"


class ArtifactBlackboard:
    """Filesystem + SQLite pointer registry for large research outputs, tables, and charts."""

    def __init__(self, store: ResearchStore, base_dir: Path) -> None:
        self.store = store
        self.base_dir = Path(base_dir).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _session_dir(self, session_id: str) -> Path:
        d = self.base_dir / _safe_id(session_id, "sess")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def put_text(
        self,
        *,
        session_id: str,
        kind: str,
        content: str,
        title: str = "",
        summary: str = "",
        node_id: str = "",
        experiment_id: str = "",
        ext: str = ".txt",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        aid = f"art_{uuid.uuid4().hex[:10]}"
        safe_ext = ext if ext.startswith(".") and len(ext) <= 8 else ".txt"
        body = _redact_secrets(str(content or ""))
        raw = body.encode("utf-8")
        sha = hashlib.sha256(raw).hexdigest()
        sess_dir = self._session_dir(session_id)
        file_path = sess_dir / f"{aid}{safe_ext}"
        file_path.write_bytes(raw)
        rel_path = str(file_path.relative_to(self.base_dir)).replace("\\", "/")
        auto_summary = summary.strip() if summary else body.strip().replace("\n", " ")[:240]
        return self.store.save_artifact({
            "id": aid,
            "sessionId": session_id,
            "nodeId": node_id,
            "experimentId": experiment_id,
            "kind": kind,
            "uri": f"artifact://{session_id}/{aid}",
            "relPath": rel_path,
            "title": title or f"{kind} ({aid})",
            "summary": auto_summary[:800],
            "sha256": sha,
            "sizeBytes": len(raw),
            "meta": meta or {},
        })

    def put_json(
        self,
        *,
        session_id: str,
        kind: str,
        payload: Any,
        title: str = "",
        summary: str = "",
        node_id: str = "",
        experiment_id: str = "",
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        return self.put_text(
            session_id=session_id,
            kind=kind,
            content=text,
            title=title,
            summary=summary,
            node_id=node_id,
            experiment_id=experiment_id,
            ext=".json",
            meta=meta,
        )

    def read_slice(
        self,
        artifact_id_or_uri: str,
        *,
        section: str = "",
        start_line: int = 1,
        end_line: int = 200,
        max_chars: int = 12000,
    ) -> dict[str, Any]:
        rec = self.store.get_artifact(artifact_id_or_uri)
        if not rec:
            raise ValueError(f"产物不存在: {artifact_id_or_uri}")
        rel = str(rec.get("relPath") or "")
        if not rel or ".." in rel.split("/"):
            raise ValueError("产物路径无效")
        full_path = (self.base_dir / rel).resolve()
        try:
            full_path.relative_to(self.base_dir)
        except ValueError as exc:
            raise ValueError("产物路径越界") from exc
        if not full_path.is_file():
            raise ValueError("产物文件已缺失")

        raw_bytes = full_path.read_bytes()
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        integrity_ok = (not rec.get("sha256")) or (actual_sha == rec.get("sha256"))

        # Binary images return metadata + path reference (for VLM inspection)
        if full_path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".svg"):
            return {
                "artifact": rec,
                "integrityOk": integrity_ok,
                "isBinary": full_path.suffix.lower() != ".svg",
                "filePath": str(full_path),
                "content": raw_bytes.decode("utf-8", errors="replace")[:max_chars] if full_path.suffix.lower() == ".svg" else "",
            }

        text = raw_bytes.decode("utf-8", errors="replace")
        if section and full_path.suffix.lower() == ".json":
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict) and section in parsed:
                    sliced = json.dumps(parsed[section], ensure_ascii=False, indent=2)
                    return {
                        "artifact": rec,
                        "integrityOk": integrity_ok,
                        "section": section,
                        "truncated": len(sliced) > max_chars,
                        "content": sliced[:max_chars],
                    }
            except Exception:
                pass

        lines = text.splitlines()
        total_lines = len(lines)
        if total_lines == 0 or int(start_line) > total_lines:
            return {
                "artifact": rec,
                "integrityOk": integrity_ok,
                "totalLines": total_lines,
                "startLine": max(1, int(start_line)),
                "endLine": total_lines,
                "truncated": False,
                "eof": True,
                "content": "",
            }
        s_idx = max(1, int(start_line))
        e_idx = max(s_idx, min(total_lines, int(end_line)))
        chunk = "\n".join(f"{i}: {lines[i - 1]}" for i in range(s_idx, e_idx + 1))
        truncated = len(chunk) > max_chars or e_idx < total_lines
        return {
            "artifact": rec,
            "integrityOk": integrity_ok,
            "totalLines": total_lines,
            "startLine": s_idx,
            "endLine": e_idx,
            "truncated": truncated,
            "eof": e_idx >= total_lines,
            "content": chunk[:max_chars],
        }

    def format_pointer_cards(self, session_id: str, node_id: str = "", limit: int = 12) -> str:
        items = self.store.list_artifacts(session_id, node_id=node_id, limit=limit)
        if not items:
            return ""
        lines = ["[共享产物黑板 · 按需拉取，禁止盲猜]"]
        for art in items:
            lines.append(
                f"- {art['uri']} ({art['kind']}, {art['sizeBytes']}B): {art['title']} — {art['summary'][:180]}"
            )
        return "\n".join(lines)


class ResearchSandbox:
    """Isolated Python execution sandbox + API expert tool proxy with scientific guardrails."""

    def __init__(self, store: ResearchStore, blackboard: ArtifactBlackboard, workspace_root: Path, *, board_dir: Path | str | None = None) -> None:
        self.store = store
        self.blackboard = blackboard
        self.workspace_root = Path(workspace_root).resolve()
        self.board_dir = Path(board_dir).resolve() if board_dir else None
        self.exec_semaphore = threading.Semaphore(3)

    def _tmp_root(self) -> Path:
        d = self.blackboard.base_dir / "_tmp"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _sanitized_env(
        self,
        session: dict[str, Any],
        *,
        is_oos: bool = False,
        extra_env: dict[str, str] | None = None,
    ) -> dict[str, str]:
        keep_keys = ("PATH", "PATHEXT", "SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE", "PYTHONPATH", "LANG", "LC_ALL")
        env = {k: os.environ[k] for k in keep_keys if k in os.environ}
        # Strip proxies & force UTF-8
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["NO_PROXY"] = "*"
        ds = session.get("datasetSpec") or {}
        oos_lock = session.get("oosLock") or {}
        env["ALLHARNESS_RESEARCH_SANDBOX"] = "1"
        env["ALLHARNESS_SESSION_ID"] = str(session.get("id") or "")
        env["ALLHARNESS_IS_END"] = str(oos_lock.get("isEnd") or ds.get("isEnd") or "")
        env["ALLHARNESS_VAL_END"] = str(oos_lock.get("valEnd") or ds.get("valEnd") or "")
        env["ALLHARNESS_OOS_LOCKED"] = "0" if is_oos else "1"
        if is_oos:
            env["ALLHARNESS_OOS_START"] = str(oos_lock.get("oosStart") or "")
            env["ALLHARNESS_OOS_END"] = str(oos_lock.get("oosEnd") or "")
        if extra_env:
            for k, v in extra_env.items():
                if not any(s in k.upper() for s in ("KEY", "TOKEN", "SECRET", "PASS")):
                    env[str(k)] = str(v)
        return env

    @staticmethod
    def _extract_metrics_from_stdout(stdout: str) -> dict[str, Any]:
        m = _METRICS_MARKER_RE.search(stdout or "")
        if m:
            try:
                parsed = json.loads(m.group(1))
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
        # Fallback: check last JSON object line
        for line in reversed((stdout or "").splitlines()):
            s = line.strip()
            if s.startswith("{") and s.endswith("}"):
                try:
                    parsed = json.loads(s)
                    if isinstance(parsed, dict):
                        return parsed
                except Exception:
                    continue
        return {}

    def _run_bounded_subprocess(
        self,
        cmd: list[str],
        *,
        cwd: str,
        env: dict[str, str],
        timeout_sec: int,
        cancel_event: threading.Event | None = None,
    ) -> tuple[int, str, str, str]:
        """Run subprocess with streaming bounded capture, cancel polling, and runaway kill."""
        from . import platform_compat

        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=platform_compat.popen_creationflags(windowless=True),
            start_new_session=(os.name != "nt"),
        )
        out_buf = bytearray()
        err_buf = bytearray()
        overflow = {"killed": False}

        def _drain(pipe: Any, buf: bytearray) -> None:
            total = 0
            try:
                while True:
                    chunk = pipe.read(8192)
                    if not chunk:
                        break
                    total += len(chunk)
                    if len(buf) < _MAX_STDOUT_BYTES:
                        keep = _MAX_STDOUT_BYTES - len(buf)
                        buf.extend(chunk[:keep])
                    if total > _HARD_STREAM_KILL_BYTES:
                        overflow["killed"] = True
                        platform_compat.kill_process_tree(proc.pid)
                        break
            except Exception:
                pass

        t_out = threading.Thread(target=_drain, args=(proc.stdout, out_buf), daemon=True)
        t_err = threading.Thread(target=_drain, args=(proc.stderr, err_buf), daemon=True)
        t_out.start()
        t_err.start()

        deadline = time.monotonic() + float(timeout_sec)
        exec_error = ""
        while proc.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                exec_error = "实验已被人工暂停或取消"
                platform_compat.kill_process_tree(proc.pid)
                break
            if time.monotonic() >= deadline:
                exec_error = f"沙箱执行超时 ({timeout_sec}s)"
                platform_compat.kill_process_tree(proc.pid)
                break
            time.sleep(0.08)

        try:
            proc.wait(timeout=2.0)
        except Exception:
            platform_compat.kill_process_tree(proc.pid)
        t_out.join(timeout=1.5)
        t_err.join(timeout=1.5)
        for p in (proc.stdout, proc.stderr):
            try:
                if p is not None:
                    p.close()
            except Exception:
                pass
        if overflow["killed"] and not exec_error:
            exec_error = "沙箱输出超过 2MB 安全上限，已强制终止"
        exit_code = int(proc.returncode if proc.returncode is not None else -1)
        return (
            exit_code,
            out_buf.decode("utf-8", errors="replace"),
            err_buf.decode("utf-8", errors="replace"),
            exec_error,
        )

    def run_python_experiment(
        self,
        *,
        session_id: str,
        node_id: str,
        code: str,
        expert_id: str = "",
        params: dict[str, Any] | None = None,
        timeout_sec: int = _DEFAULT_SANDBOX_TIMEOUT_SEC,
        oos_unlock_token: str = "",
        require_cost_model: bool = False,
        thresholds: dict[str, float] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Run an AST-audited Python experiment, evaluate DSR, persist artifacts & evidence."""
        session = self.store.get_session(session_id)
        if not session:
            raise ValueError(f"研究课题不存在: {session_id}")
        grant = session.get("sandboxGrant")
        if isinstance(grant, dict) and grant and not grant.get("granted"):
            raise ValueError("沙箱执行未获授权 (sandboxGrant.granted=false)")
        node = self.store.get_node(node_id)
        if not node or node.get("sessionId") != session_id:
            raise ValueError(f"假说节点不存在: {node_id}")

        oos_lock = session.get("oosLock") or {}
        is_oos = False
        if oos_unlock_token:
            consumed_lock, ok_tok = OOSVault.consume_unlock_token(oos_lock, session_id, node_id, oos_unlock_token)
            if not ok_tok:
                raise ValueError("OOS 盲测解锁令牌无效、已核销或与目标假说节点不匹配")
            self.store.update_session(session_id, oosLock=consumed_lock)
            oos_lock = consumed_lock
            is_oos = True

        ds_spec = session.get("datasetSpec") or {}
        oos_paths = list(oos_lock.get("oosPaths") or [])
        if ds_spec.get("oosPath"):
            oos_paths.append(str(ds_spec["oosPath"]))

        # 1. Mandatory static AST guardrail scan before execution
        scan = scan_quant_code(
            code,
            oos_paths=oos_paths,
            allow_oos=is_oos,
            require_cost_model=require_cost_model,
            allow_simulation=False,
        )
        prior_exps = self.store.list_experiments(session_id, node_id=node_id, limit=200)
        attempt_no = len(prior_exps) + 1
        dataset_hash = str(ds_spec.get("datasetHash") or "unspecified")

        if not scan["passed"]:
            self.store.increment_attempts(session_id, 1)
            err_detail = "; ".join(b["detail"] for b in scan["blockers"][:5])
            ev_hash = compute_evidence_hash(
                session_id=session_id,
                node_id=node_id,
                code_sha256=scan["codeSha256"],
                dataset_hash=dataset_hash,
                params=params or {},
                metrics={},
                guardrail_passed=False,
            )
            exp = self.store.record_experiment({
                "sessionId": session_id,
                "nodeId": node_id,
                "attemptNo": attempt_no,
                "expertId": expert_id,
                "codeSha256": scan["codeSha256"],
                "datasetHash": dataset_hash,
                "params": params or {},
                "metrics": {},
                "guardrail": {"ast": scan, "metricsGate": None},
                "evidenceHash": ev_hash,
                "status": "blocked_by_guardrail",
                "isOos": is_oos,
                "durationSec": 0.0,
                "error": err_detail,
            })
            err_fp = hashlib.sha256(err_detail.encode("utf-8")).hexdigest()[:16]
            same_err = err_fp == str(node.get("lastErrorFp") or "")
            self.store.update_node(
                node_id,
                visitCount=int(node.get("visitCount") or 0) + 1,
                stallCount=(int(node.get("stallCount") or 0) + 1) if same_err else 1,
                lastErrorFp=err_fp,
            )
            return {"ok": False, "experiment": exp, "guardrail": scan, "artifacts": [], "error": err_detail}

        # 2. Execute script in isolated temp directory with shared concurrency semaphore
        t0 = time.monotonic()
        capped_timeout = max(3, min(180, int(timeout_sec or _DEFAULT_SANDBOX_TIMEOUT_SEC)))
        artifacts: list[dict[str, Any]] = []
        stdout_text = ""
        stderr_text = ""
        exit_code = -1
        exec_error = ""
        metrics_from_file: dict[str, Any] = {}

        code_art = self.blackboard.put_text(
            session_id=session_id,
            node_id=node_id,
            kind="experiment_code",
            content=code,
            title=f"实验脚本 #{attempt_no} ({node['title'][:40]})",
            summary=f"sha256={scan['codeSha256'][:12]} lines={len(code.splitlines())}",
            ext=".py",
        )
        artifacts.append(code_art)

        data_file = str(ds_spec.get("oosPath") if is_oos else ds_spec.get("explorePath") or "")
        with self.exec_semaphore:
            if cancel_event is not None and cancel_event.is_set():
                return {
                    "ok": False,
                    "blocked": False,
                    "cancelled": True,
                    "exitCode": -1,
                    "durationSec": round(max(0.001, time.monotonic() - t0), 3),
                    "metrics": {},
                    "audit": {"passed": False, "failures": ["作业在排队等待沙箱时已被取消"]},
                    "artifacts": [],
                    "stdoutTail": "",
                    "stderrTail": "作业已取消",
                }
            with tempfile.TemporaryDirectory(prefix="allharness_exp_", dir=str(self._tmp_root())) as tmpdir:
                script_path = Path(tmpdir) / "experiment.py"
                params_path = Path(tmpdir) / "params.json"
                metrics_path = Path(tmpdir) / "metrics_out.json"
                script_path.write_text(code, encoding="utf-8")
                params_path.write_text(json.dumps(params or {}, ensure_ascii=False), encoding="utf-8")
                extra_env = {
                    "ALLHARNESS_PARAMS_PATH": str(params_path),
                    "ALLHARNESS_METRICS_PATH": str(metrics_path),
                    "ALLHARNESS_EXP_DIR": tmpdir,
                    "TEMP": str(tmpdir),
                    "TMP": str(tmpdir),
                }
                if data_file and Path(data_file).is_file():
                    extra_env["ALLHARNESS_DATA_FILE"] = data_file
                env = self._sanitized_env(session, is_oos=is_oos, extra_env=extra_env)
                try:
                    exit_code, stdout_text, stderr_text, exec_error = self._run_bounded_subprocess(
                        [sys.executable, "-E", "-P", str(script_path)],
                        cwd=tmpdir,
                        env=env,
                        timeout_sec=capped_timeout,
                        cancel_event=cancel_event,
                    )
                    if metrics_path.is_file() and metrics_path.stat().st_size <= 512 * 1024:
                        try:
                            parsed_m = json.loads(metrics_path.read_text(encoding="utf-8"))
                            if isinstance(parsed_m, dict):
                                metrics_from_file = parsed_m
                        except Exception:
                            pass
                except Exception as exc:
                    exec_error = f"沙箱进程启动失败: {exc}"

        duration = round(max(0.001, time.monotonic() - t0), 3)
        total_trials = self.store.increment_attempts(session_id, 1)

        # 3. Parse metrics & evaluate scientific DSR / quant thresholds
        metrics = metrics_from_file or (self._extract_metrics_from_stdout(stdout_text) if exit_code == 0 and not exec_error else {})
        uses_sim = bool(scan.get("usesSimulation")) or (metrics.get("evidenceSource") == "simulation")
        if metrics and uses_sim:
            metrics = dict(metrics, _simulation=True)

        from . import research_trial_ledger
        trial_stats: dict[str, Any] = {}
        effective_trials = total_trials
        try:
            trial_stats = research_trial_ledger.record_trial_and_stats(
                self.store.storage,
                project_key=str(session.get("projectKey") or "_global"),
                dataset_key=str(dataset_hash or ds_spec.get("source") or "unspecified"),
                session_id=session_id,
                node_id=node_id,
                code_sha256=scan["codeSha256"],
                sharpe=metrics.get("valSharpe", metrics.get("sharpe")) if metrics else None,
                net_expectancy=metrics.get("fillableNetExpectancy", metrics.get("netExpectancy", metrics.get("net_pct"))) if metrics else None,
                num_obs=int((metrics or {}).get("numObs") or 60),
            )
            effective_trials = max(
                total_trials,
                int(trial_stats.get("globalTrials") or 1),
                int((metrics or {}).get("numTrials") or 1),
            )
        except Exception:
            trial_stats = {"globalTrials": total_trials, "sharpeStd": 0.5}

        has_real_dataset = bool(data_file and Path(data_file).is_file())
        metrics_gate = (
            evaluate_quant_metrics(
                metrics,
                num_trials=effective_trials,
                trials_sharpe_std=float(trial_stats.get("sharpeStd") or 0.5),
                thresholds=thresholds,
                require_real_evidence=has_real_dataset,
            )
            if metrics
            else {"passed": False, "insufficientEvidence": True, "failures": ["实验未输出结构化量化指标"]}
        )
        stress_report: dict[str, Any] | None = None
        if metrics and not uses_sim and not is_oos:
            stress_report = research_trial_ledger.evaluate_counterfactual_stress(metrics, code=code)
            metrics = dict(metrics, _stressSurvivalScore=stress_report["survivalScore"])
        if metrics_gate and metrics_gate.get("normalized"):
            metrics = {**metrics, **metrics_gate["normalized"]}
        if uses_sim and metrics_gate:
            metrics_gate["passed"] = False
            metrics_gate.setdefault("failures", []).append("使用 random 合成仿真数据，禁止升格为实盘 verified")

        log_art = self.blackboard.put_text(
            session_id=session_id,
            node_id=node_id,
            kind="experiment_log",
            content=f"=== EXIT {exit_code} ({duration}s) ===\n--- STDOUT ---\n{stdout_text}\n--- STDERR ---\n{stderr_text}",
            title=f"实验日志 #{attempt_no} (exit={exit_code})",
            summary=(exec_error or stderr_text.strip() or stdout_text.strip())[:240],
            ext=".log",
        )
        artifacts.append(log_art)

        if metrics:
            metrics_art = self.blackboard.put_json(
                session_id=session_id,
                node_id=node_id,
                kind="quant_metrics",
                payload={"metrics": metrics, "metricsGate": metrics_gate, "astWarnings": scan["warnings"], "trialLedger": trial_stats},
                title=f"实验指标 #{attempt_no} ({'OOS' if is_oos else 'IS/Val'})",
                summary=json.dumps({k: metrics[k] for k in list(metrics)[:6]}, ensure_ascii=False)[:240],
            )
            artifacts.append(metrics_art)
        if stress_report is not None:
            stress_art = self.blackboard.put_json(
                session_id=session_id,
                node_id=node_id,
                kind="stress_report",
                payload=stress_report,
                title=f"反事实压测 #{attempt_no} ({stress_report['survivalScore']}/100)",
                summary=stress_report["summary"][:240],
            )
            artifacts.append(stress_art)

        guardrail_passed = bool(scan["passed"]) and bool(metrics) and not uses_sim and bool(metrics_gate.get("passed"))
        ev_hash = compute_evidence_hash(
            session_id=session_id,
            node_id=node_id,
            code_sha256=scan["codeSha256"],
            dataset_hash=dataset_hash,
            params=params or {},
            metrics=metrics,
            guardrail_passed=guardrail_passed,
        )

        if exit_code != 0 or exec_error:
            status = "failed"
        elif not metrics or uses_sim or metrics_gate.get("insufficientEvidence"):
            status = "insufficient_evidence"
        else:
            status = "completed"

        error_msg = exec_error or (stderr_text.strip()[:800] if exit_code != 0 else "")
        if not error_msg and not guardrail_passed and metrics_gate.get("failures"):
            error_msg = "; ".join(metrics_gate["failures"][:4])

        exp = self.store.record_experiment({
            "sessionId": session_id,
            "nodeId": node_id,
            "attemptNo": attempt_no,
            "expertId": expert_id,
            "codeSha256": scan["codeSha256"],
            "datasetHash": dataset_hash,
            "params": params or {},
            "metrics": metrics,
            "guardrail": {"ast": scan, "metricsGate": metrics_gate, "stress": stress_report, "trialLedger": trial_stats},
            "evidenceHash": ev_hash,
            "status": status,
            "isOos": is_oos,
            "durationSec": duration,
            "error": error_msg,
        })

        # Update node metrics & stall tracker without polluting Val metrics with OOS results
        fresh_node = self.store.get_node(node_id) or node
        ckpt = dict(fresh_node.get("checkpoint") or {})
        if is_oos:
            if status == "completed" and guardrail_passed:
                ckpt["oosMetrics"] = metrics
                ckpt["oosEvidenceHash"] = ev_hash
                ckpt["oosVerifiedAt"] = time.time()
                self.store.update_node(
                    node_id,
                    status="oos_verified",
                    checkpoint=ckpt,
                    visitCount=int(fresh_node.get("visitCount") or 0) + 1,
                )
            else:
                ckpt["lastOosError"] = error_msg or "OOS 验证未通过门禁"
                self.store.update_node(
                    node_id,
                    checkpoint=ckpt,
                    visitCount=int(fresh_node.get("visitCount") or 0) + 1,
                )
        elif status in ("completed", "insufficient_evidence") and metrics:
            next_status = "verified" if guardrail_passed else ("insufficient_evidence" if status == "insufficient_evidence" else "debated")
            self.store.update_node(
                node_id,
                metrics=metrics,
                status=next_status,
                visitCount=int(fresh_node.get("visitCount") or 0) + 1,
                stallCount=0 if guardrail_passed else int(fresh_node.get("stallCount") or 0),
                lastErrorFp="",
            )
        else:
            err_fp = hashlib.sha256((error_msg or "empty").encode("utf-8")).hexdigest()[:16]
            same_err = err_fp == str(fresh_node.get("lastErrorFp") or "")
            self.store.update_node(
                node_id,
                visitCount=int(fresh_node.get("visitCount") or 0) + 1,
                stallCount=(int(fresh_node.get("stallCount") or 0) + 1) if same_err else 1,
                lastErrorFp=err_fp,
            )

        return {
            "ok": status == "completed" and guardrail_passed,
            "processOk": exit_code == 0 and not exec_error,
            "guardrailPassed": guardrail_passed,
            "experiment": exp,
            "guardrail": {"ast": scan, "metricsGate": metrics_gate, "stress": stress_report, "trialLedger": trial_stats},
            "artifacts": artifacts,
            "error": error_msg,
        }

    def dispatch_tool(self, session_id: str, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Controlled tool proxy allowing API experts to interact with sandbox, web, market data & blackboard."""
        name = str(tool_name or "").strip()
        if name == "read_artifact":
            return self.blackboard.read_slice(
                str(args.get("uri") or args.get("artifactId") or ""),
                section=str(args.get("section") or ""),
                start_line=int(args.get("startLine") or 1),
                end_line=int(args.get("endLine") or 200),
            )
        if name == "list_dead_ends":
            return {"deadEnds": self.store.list_dead_ends(session_id, limit=int(args.get("limit") or 20))}
        if name == "run_stat_test":
            return compute_deflated_sharpe_ratio(
                float(args.get("sharpe") or 0.0),
                num_trials=int(args.get("numTrials") or 1),
                num_obs=int(args.get("numObs") or 252),
                skewness=float(args.get("skewness") or 0.0),
                kurtosis=float(args.get("kurtosis") or 3.0),
            )
        if name == "web_search":
            from . import research_web
            res = research_web.federated_search(
                str(args.get("query") or ""),
                sources=args.get("sources") or "auto",
                max_results=int(args.get("maxResults") or 8),
                repo_root=self.workspace_root,
                board_dir=self.board_dir,
            )
            if session_id and res.get("results"):
                self.blackboard.put_json(
                    session_id=session_id,
                    kind="web_search",
                    payload=res,
                    title=f"联网检索: {str(args.get('query') or '')[:60]}",
                    summary=f"{len(res['results'])} 条结果",
                )
            return res
        if name == "web_fetch":
            from . import research_web
            res = research_web.fetch_page(
                str(args.get("url") or ""),
                max_chars=int(args.get("maxChars") or 12000),
                use_firecrawl=bool(args.get("useFirecrawl", False)),
                repo_root=self.workspace_root,
                board_dir=self.board_dir,
            )
            if session_id and res.get("content"):
                self.blackboard.put_text(
                    session_id=session_id,
                    kind="web_page",
                    content=f"# {res.get('title', '')}\nURL: {res.get('url', '')}\n\n{res.get('content', '')}",
                    title=f"网页正文: {str(res.get('title') or res.get('url') or '')[:60]}",
                    ext=".md",
                )
            return res
        if name == "fetch_market_data":
            from . import research_quant_data
            syms = args.get("symbols") or ["000300", "510300"]
            if isinstance(syms, str):
                syms = [x.strip() for x in syms.split(",") if x.strip()]
            snap = research_quant_data.materialize_dataset_snapshot(
                self.blackboard.base_dir,
                session_id or "adhoc",
                source=str(args.get("source") or "eastmoney_public"),
                symbols=syms,
                start=str(args.get("start") or ""),
                end=str(args.get("end") or ""),
                is_end=str(args.get("isEnd") or ""),
                val_end=str(args.get("valEnd") or ""),
                repo_root=self.workspace_root,
            )
            if session_id and snap.get("ok"):
                sess = self.store.get_session(session_id)
                if sess:
                    ds = dict(sess.get("datasetSpec") or {}, **{
                        "source": snap["source"],
                        "symbols": snap["symbols"],
                        "datasetHash": snap["datasetHash"],
                        "explorePath": snap["explorePath"],
                        "oosPath": snap["oosPath"],
                        "dateRange": snap["dateRange"],
                        "isEnd": snap["isEnd"],
                        "valEnd": snap["valEnd"],
                        "oosStart": snap["oosStart"],
                        "oosEnd": snap["oosEnd"],
                    })
                    prev_lock = sess.get("oosLock") or {}
                    lock = OOSVault.create_lock(
                        is_end=snap["isEnd"],
                        val_end=snap["valEnd"],
                        oos_start=snap["oosStart"],
                        oos_end=snap["oosEnd"],
                        oos_paths=[snap["oosPath"]],
                        max_unlocks=int(prev_lock.get("maxUnlocks") or 1),
                    )
                    if prev_lock.get("unlockCount"):
                        lock["unlockCount"] = int(prev_lock["unlockCount"])
                    if prev_lock.get("grants"):
                        lock["grants"] = list(prev_lock["grants"])
                    if prev_lock.get("consumedTokens"):
                        lock["consumedTokens"] = list(prev_lock["consumedTokens"])
                    self.store.update_session(session_id, datasetSpec=ds, oosLock=lock)
            return snap
        if name == "run_deterministic_backtest":
            from . import research_quant_data
            sess = self.store.get_session(session_id) if session_id else None
            ds = (sess or {}).get("datasetSpec") or {}
            req_file = str(args.get("dataFile") or "").strip()
            if req_file:
                cand_p = Path(req_file).resolve()
                base_p = Path(self.blackboard.base_dir).resolve()
                if not str(cand_p).startswith(str(base_p)) or cand_p.name.startswith("oos_"):
                    return {"ok": False, "error": "禁止读取非本会话探索快照或越权路径"}
                explore_path = str(cand_p)
            else:
                explore_path = str(ds.get("explorePath") or "")
            if not explore_path or not Path(explore_path).is_file():
                syms = args.get("symbols") or ["000300", "510300"]
                if isinstance(syms, str):
                    syms = [x.strip() for x in syms.split(",") if x.strip()]
                snap = research_quant_data.materialize_dataset_snapshot(
                    self.blackboard.base_dir,
                    session_id or "adhoc",
                    source=str(args.get("source") or "eastmoney_public"),
                    symbols=syms,
                    repo_root=self.workspace_root,
                )
                if not snap.get("ok"):
                    return snap
                explore_path = snap["explorePath"]
            loaded = json.loads(Path(explore_path).read_text(encoding="utf-8"))
            bt = research_quant_data.run_deterministic_backtest(
                loaded.get("barsBySymbol") or {},
                strategy=str(args.get("strategy") or "momentum"),
                params=args.get("params") if isinstance(args.get("params"), dict) else {},
                is_end=str(loaded.get("isEnd") or ""),
                val_end=str(loaded.get("valEnd") or ""),
                cost_bps=float(args.get("costBps") or 35.0),
            )
            gate = evaluate_quant_metrics(bt, num_trials=max(1, int((sess or {}).get("totalAttempts") or 1)), require_real_evidence=True)
            return {"ok": True, "backtest": bt, "metricsGate": gate}
        if name == "run_python_experiment":
            return self.run_python_experiment(
                session_id=session_id,
                node_id=str(args.get("nodeId") or ""),
                code=str(args.get("code") or ""),
                expert_id=str(args.get("expertId") or ""),
                params=args.get("params") if isinstance(args.get("params"), dict) else {},
                timeout_sec=int(args.get("timeoutSec") or _DEFAULT_SANDBOX_TIMEOUT_SEC),
            )
        raise ValueError(f"研究沙箱未开放的工具: {name}")
