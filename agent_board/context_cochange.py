"""Git historical co-change coupling, blast-radius analysis, and companion lock warnings.

Enriches ``repo_context.build_context_pack`` without modifying ``context_engine.py``:
- Parses recent Git commit history (pure stdlib ``subprocess`` with ``CREATE_NO_WINDOW``)
  to build a co-change coupling matrix (confidence & lift), skipping bulk commits (>30 files).
- Reads ``context_engine.get_workspace_index(root)`` ``adj_in``/``adj_out`` to compute
  upstream/downstream blast radius for matched files.
- Cross-checks companion/dependent files against active Board claims to surface
  indirect ``companionConflicts`` before an agent edits.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Any

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_MAX_COMMITS = 200
_MAX_FILES_PER_COMMIT = 30
_CACHE_TTL_SEC = 60.0

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, int, dict[str, Any]]] = {}


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return max(1, (ascii_chars + 3) // 4 + non_ascii)


def _git_head_mtime_ns(root: Path) -> int:
    for rel in (".git/HEAD", ".git/index"):
        p = root / rel
        try:
            if p.exists():
                return p.stat().st_mtime_ns
        except OSError:
            pass
    return 0


class CochangeAnalyzer:
    """Computes and caches historical co-change coupling for a Git repository."""

    @staticmethod
    def _scan_git_history(root: Path, max_commits: int = _MAX_COMMITS) -> dict[str, Any]:
        file_counts: Counter[str] = Counter()
        pair_counts: dict[str, Counter[str]] = defaultdict(Counter)
        total_commits = 0
        try:
            proc = subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "log",
                    f"-n{max(10, min(500, int(max_commits)))}",
                    "--name-only",
                    "--pretty=format:__AH_COMMIT__",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                creationflags=_CREATE_NO_WINDOW,
            )
            if proc.returncode != 0:
                return {"totalCommits": 0, "fileCounts": file_counts, "pairCounts": pair_counts}
        except (OSError, subprocess.SubprocessError):
            return {"totalCommits": 0, "fileCounts": file_counts, "pairCounts": pair_counts}

        current_files: list[str] = []

        def _flush_commit(files: list[str]) -> None:
            nonlocal total_commits
            uniq = sorted({f.strip().replace("\\", "/") for f in files if f.strip()})
            if not uniq or len(uniq) > _MAX_FILES_PER_COMMIT:
                return
            total_commits += 1
            for f in uniq:
                file_counts[f] += 1
            if len(uniq) >= 2:
                for i, a in enumerate(uniq):
                    for b in uniq[i + 1 :]:
                        pair_counts[a][b] += 1
                        pair_counts[b][a] += 1

        for raw_line in (proc.stdout or "").splitlines():
            line = raw_line.strip()
            if line == "__AH_COMMIT__":
                _flush_commit(current_files)
                current_files = []
            elif line:
                current_files.append(line)
        _flush_commit(current_files)

        return {
            "totalCommits": total_commits,
            "fileCounts": file_counts,
            "pairCounts": pair_counts,
        }

    @classmethod
    def get_matrix(cls, root: Path, *, max_commits: int = _MAX_COMMITS) -> dict[str, Any]:
        resolved = str(Path(root).resolve())
        stamp = _git_head_mtime_ns(Path(resolved))
        now = time.monotonic()
        with _CACHE_LOCK:
            cached = _CACHE.get(resolved)
            if cached and cached[1] == stamp and (now - cached[0]) < _CACHE_TTL_SEC:
                return cached[2]
        matrix = cls._scan_git_history(Path(resolved), max_commits=max_commits)
        with _CACHE_LOCK:
            _CACHE[resolved] = (now, stamp, matrix)
            if len(_CACHE) > 24:
                oldest = sorted(_CACHE.items(), key=lambda kv: kv[1][0])[:8]
                for k, _ in oldest:
                    _CACHE.pop(k, None)
        return matrix

    @classmethod
    def companions_for(
        cls,
        root: Path,
        seed_paths: list[str],
        *,
        limit: int = 8,
        min_confidence: float = 0.25,
    ) -> list[dict[str, Any]]:
        matrix = cls.get_matrix(root)
        total_commits = max(1, int(matrix.get("totalCommits") or 0))
        file_counts: Counter[str] = matrix.get("fileCounts") or Counter()
        pair_counts: dict[str, Counter[str]] = matrix.get("pairCounts") or {}

        seed_clean = [p.replace("\\", "/") for p in seed_paths if p]
        seed_set = set(seed_clean)
        best_by_target: dict[str, dict[str, Any]] = {}

        for src in seed_clean[:3]:
            src_cnt = int(file_counts.get(src) or 0)
            if src_cnt <= 0:
                continue
            for dst, co_cnt in (pair_counts.get(src) or Counter()).items():
                if dst == src:
                    continue
                conf = float(co_cnt) / float(src_cnt)
                if conf < min_confidence:
                    continue
                dst_cnt = max(1, int(file_counts.get(dst) or 1))
                lift = (float(co_cnt) * float(total_commits)) / float(src_cnt * dst_cnt)
                if not (Path(root) / dst).is_file():
                    continue
                is_external = dst not in seed_set
                prev = best_by_target.get(dst)
                cand = {
                    "path": dst,
                    "source": src,
                    "coCommits": int(co_cnt),
                    "sourceCommits": int(src_cnt),
                    "confidence": round(conf, 3),
                    "lift": round(lift, 2),
                    "external": is_external,
                }
                if prev is None or (cand["external"], cand["confidence"], cand["coCommits"]) > (prev["external"], prev["confidence"], prev["coCommits"]):
                    best_by_target[dst] = cand

        ranked = sorted(
            best_by_target.values(),
            key=lambda x: (-int(bool(x.get("external"))), -float(x["confidence"]), -int(x["coCommits"]), x["path"]),
        )
        return ranked[: max(1, int(limit))]


def _blast_radius(root: Path, seed_paths: list[str]) -> dict[str, Any]:
    upstream: set[str] = set()
    downstream: set[str] = set()
    try:
        from . import context_engine
        idx = context_engine.get_workspace_index(Path(root).resolve())
        seed_set = set(seed_paths)
        for p in seed_paths:
            for dep in idx.adj_in.get(p, ()):
                if dep not in seed_set:
                    upstream.add(dep)
            for out_p in idx.adj_out.get(p, ()):
                if out_p not in seed_set:
                    downstream.add(out_p)
    except Exception:
        pass
    up_list = sorted(upstream)[:12]
    down_list = sorted(downstream)[:12]
    return {
        "upstreamDependents": up_list,
        "downstreamDeps": down_list,
        "upstreamCount": len(upstream),
        "downstreamCount": len(downstream),
    }


def enrich_with_cochange_and_blast_radius(
    root: Path,
    pack: dict[str, Any],
    *,
    board: Any = None,
    project: str = "",
    budget_tokens: int = 1800,
    files_only: bool = False,
    find_conflicts_fn: Any = None,
) -> dict[str, Any]:
    """Attach co-change coupling, AST/import blast radius, and companion lock conflicts."""
    if not isinstance(pack, dict) or not pack.get("ok"):
        return pack

    code_hits = pack.get("codeHits") or []
    seed_paths = [str(h.get("path") or "") for h in code_hits[:6] if h.get("path")]
    companions = CochangeAnalyzer.companions_for(Path(root), seed_paths, limit=8) if seed_paths else []
    blast = _blast_radius(Path(root), seed_paths) if seed_paths else {
        "upstreamDependents": [],
        "downstreamDeps": [],
        "upstreamCount": 0,
        "downstreamCount": 0,
    }

    companion_paths = []
    seen_cp: set[str] = set()
    for c in companions:
        p = str(c.get("path") or "")
        if p and p not in seen_cp:
            seen_cp.add(p)
            companion_paths.append(p)
    for p in blast.get("upstreamDependents") or []:
        if p and p not in seen_cp:
            seen_cp.add(p)
            companion_paths.append(p)

    companion_conflicts: list[dict[str, Any]] = []
    if board is not None and callable(find_conflicts_fn) and companion_paths:
        try:
            raw_conflicts = find_conflicts_fn(board, project, companion_paths[:16]) or []
            conf_by_path = {c["path"]: c for c in companions}
            for item in raw_conflicts:
                c_copy = dict(item)
                ov = item.get("overlaps") or []
                reasons: list[str] = []
                for p in ov:
                    if p in conf_by_path:
                        reasons.append(f"co-change {int(conf_by_path[p]['confidence'] * 100)}% with {conf_by_path[p]['source']}")
                    elif p in (blast.get("upstreamDependents") or []):
                        reasons.append("upstream dependent")
                if reasons:
                    c_copy["reason"] = "; ".join(reasons[:3])
                companion_conflicts.append(c_copy)
        except Exception:
            companion_conflicts = []

    out = dict(pack)
    out["cochangeCoupling"] = companions
    out["impactBlastRadius"] = blast
    out["companionConflicts"] = companion_conflicts

    if not files_only and (companions or blast["upstreamDependents"] or companion_conflicts):
        md = str(out.get("markdown") or "")
        budget = max(300, min(8000, int(budget_tokens or 1800)))
        cur_tokens = _estimate_tokens(md)
        lines = ["", "## Co-change & Blast Radius"]
        if companions:
            top_cp = ", ".join(f"`{c['path']}` ({int(c['confidence'] * 100)}% w/ `{Path(c['source']).name}`)" for c in companions[:4])
            lines.append(f"- Co-change companions: {top_cp}")
        if blast["upstreamDependents"]:
            lines.append("- Upstream dependents: " + ", ".join(f"`{p}`" for p in blast["upstreamDependents"][:4]))
        if companion_conflicts:
            c_txt = ", ".join(f"#{c.get('taskId')} {c.get('agent')} ({c.get('reason') or 'locked'})" for c in companion_conflicts[:3])
            lines.append(f"- Companion lock warnings: {c_txt}")
        block = "\n".join(lines)
        block_tokens = _estimate_tokens(block)
        if cur_tokens + block_tokens <= budget:
            out["markdown"] = (md + "\n" + block).strip()
            out["estimatedTokens"] = _estimate_tokens(out["markdown"])

    # Normalize nextCommand to canonical allharness CLI syntax
    suggested = out.get("suggestedScope") or []
    q_text = str(out.get("query") or "")[:48]
    if suggested:
        scope_arg = " ".join(str(p) for p in suggested[:4])
        out["nextCommand"] = f'allharness claim --title "{q_text}" --scope {scope_arg}'

    return out
