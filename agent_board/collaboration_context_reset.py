"""Archive-and-clear and direct-clear context reset for collaboration rooms."""
from __future__ import annotations

import time
from typing import Any

from .collaboration_compaction import _collect_room_raw_transcript, write_lossless_compaction_archive
from .collaboration_memory import default_room_memory, normalize_room_memory, resolve_compressor_info
from .collaboration_lease import heal_orphan_run
from .collaboration_recovery import scrub_abandoned_inflight
from .collaboration_store import Conflict, EXECUTING_RUN_STATUSES


def _compute_before_tokens(service: Any, room_id: str, memory: dict[str, Any], latest_run: dict[str, Any] | None) -> int:
    cleared_seq = int(memory.get("contextClearedUpToSeq") or 0)
    compacted_seq = max(int(memory.get("compactedUpToSeq") or 0), cleared_seq)
    if compacted_seq > 0:
        delta = service.store.room_context_stats(room_id, after_seq=compacted_seq)
        window_est = int(memory.get("workingTokens") or 0) + int(delta.get("estTokens") or 0)
    else:
        stats = service.store.room_context_stats(room_id)
        window_est = int(stats.get("estTokens") or 0)
    run_tokens = 0
    if latest_run:
        run_cleared = bool(
            cleared_seq > 0
            and (
                int(latest_run.get("contextClearedSeq") or 0) >= cleared_seq
                or (
                    latest_run.get("status") not in EXECUTING_RUN_STATUSES
                    and float(latest_run.get("updatedAt") or 0) <= float(memory.get("contextClearedAt") or 0) + 1.0
                )
            )
        )
        if not run_cleared:
            run_tokens = int(latest_run.get("reservedTokens") or 0)
    return max(0, max(window_est, run_tokens))


def _is_exited_worker_thread(th: Any) -> bool:
    if th is None:
        return True
    started_ev = getattr(th, "_started", None)
    if started_ev is not None and hasattr(started_ev, "is_set"):
        return bool(started_ev.is_set() and not th.is_alive())
    return False


def _ensure_no_active_runs(service: Any, room_id: str) -> None:
    workers = getattr(service, "workers", None)
    if not isinstance(workers, dict):
        workers = {}
    live_runs = service.store.runs_in_room_by_statuses(room_id, EXECUTING_RUN_STATUSES, limit=16)
    healed = False
    for r in live_runs:
        rid = str(r.get("id") or "")
        if rid and r.get("status") in ("queued", "running"):
            th = workers.get(rid)
            th_exited = th is not None and _is_exited_worker_thread(th)
            if th is None or th_exited:
                if th_exited:
                    workers.pop(rid, None)
                if heal_orphan_run(service, rid, grace_sec=2.0):
                    healed = True
    if healed:
        live_runs = service.store.runs_in_room_by_statuses(room_id, EXECUTING_RUN_STATUSES, limit=16)
    if live_runs:
        raise Conflict("当前群聊仍有任务正在执行，请先停止后再清空上下文")
    for rid, th in list(workers.items()):
        if _is_exited_worker_thread(th):
            workers.pop(rid, None)
            continue
        run_obj = service.store.get("run", rid, read_only=True)
        if run_obj and run_obj.get("roomId") == room_id and run_obj.get("status") in EXECUTING_RUN_STATUSES:
            raise Conflict("当前群聊仍有任务正在执行，请先停止后再清空上下文")


def clear_room_context(service: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Archive-and-clear or directly clear active context, working memory, and chat tail for a room."""
    if not isinstance(payload, dict):
        raise ValueError("请求体格式错误")
    room_id = str(payload.get("roomId") or "").strip()
    if not room_id:
        raise ValueError("缺少 roomId")
    room_obj = service.store.get("room", room_id)
    if not room_obj:
        raise ValueError("群聊不存在")

    mode = str(payload.get("mode") or "archive_and_clear").strip().lower()
    if mode not in ("archive_and_clear", "clear_only"):
        raise ValueError("无效的清空模式，仅支持 archive_and_clear 或 clear_only")
    keep_pinned = bool(payload.get("keepPinned", True))
    note = str(payload.get("note") or "").strip()[:300]

    with service.lock:
        _ensure_no_active_runs(service, room_id)
        try:
            from . import compaction_core

            compaction_core.cancel_background_job(service.board, room_id)
        except Exception:
            pass
        prev_mem = normalize_room_memory(service.store.get("room_memory", room_id), room_id)
        runs = service.store.runs(room_id=room_id, limit=1, include_archived=False)
        latest_run = runs[0] if runs else None
        before_tokens = _compute_before_tokens(service, room_id, prev_mem, latest_run)

        tail_msgs = service.store.messages(room_id, tail=True, limit=1) or []
        prev_max_seq = int(tail_msgs[-1].get("seq") or 0) if tail_msgs else 0
        prev_cleared_seq = int(prev_mem.get("contextClearedUpToSeq") or 0)

        archive_doc: dict[str, Any] | None = None
        kb_archive: dict[str, Any] | None = None
        archive_skipped = False
        if mode == "archive_and_clear":
            has_unarchived_content = bool(
                prev_max_seq > prev_cleared_seq
                or before_tokens > 0
                or prev_mem.get("summary")
                or prev_mem.get("coreFacts")
                or prev_mem.get("decisions")
                or prev_mem.get("researchProcess")
            )
            if has_unarchived_content:
                epoch = max(1, int((latest_run or {}).get("compactionEpoch") or 0) + 1)
                archive_doc, full_room_md = write_lossless_compaction_archive(
                    service.board,
                    service.store,
                    room_obj,
                    latest_run,
                    epoch=epoch,
                    trigger="archive_and_clear",
                )
                raw_room_text = _collect_room_raw_transcript(service.store, room_id, latest_run) or full_room_md
                try:
                    from . import kb_curator

                    if raw_room_text:
                        arch_ref = str((archive_doc or {}).get("mirrorRelPath") or (archive_doc or {}).get("relPath") or "")
                        ptr_refs = [
                            str(sp.get("pointer") or "")
                            for sp in ((archive_doc or {}).get("sectionPointers") or [])[:8]
                            if isinstance(sp, dict) and sp.get("pointer")
                        ]
                        kb_archive = kb_curator.archive_compaction_raw_to_kb(
                            service.board,
                            room_obj,
                            raw_text=raw_room_text,
                            compaction_epoch=epoch,
                            run_id=str((latest_run or {}).get("id") or ""),
                            summary=note or f"群聊归档并清空上下文（{room_obj.get('name') or room_id[:8]}）",
                            extra_tags=["trigger:archive_and_clear", "atc-v3"],
                            archive_ref=arch_ref,
                            file_refs=ptr_refs,
                        )
                except Exception:
                    kb_archive = None
            else:
                archive_skipped = True

        arch_id = str((archive_doc or {}).get("archiveId") or "")
        arch_rel = str((archive_doc or {}).get("mirrorRelPath") or (archive_doc or {}).get("relPath") or "")
        kb_chunks = int((kb_archive or {}).get("chunks") or 0) if isinstance(kb_archive, dict) else 0
        pin_note = "已保留群置顶约束" if keep_pinned else "已同步清空置顶约束"

        if mode == "archive_and_clear":
            if archive_skipped:
                divider_text = f"🧹 已归档并清空当前上下文（当前无新增待归档对话，活跃上下文已保持为 0 tok · {pin_note}）。后续对话将从空白上下文开始。"
            else:
                divider_text = (
                    f"🧹 已归档并清空当前上下文（原活跃约 {before_tokens:,} tok → 0 tok"
                    + (f" · 无损原文档案 `{arch_id}`" if arch_id else "")
                    + (f" · 知识库 {kb_chunks} 片" if kb_chunks else "")
                    + f" · {pin_note}）。后续对话将从空白上下文开始。"
                )
        else:
            divider_text = f"🧹 已直接清空当前上下文（原活跃约 {before_tokens:,} tok → 0 tok · 未写归档 · {pin_note}）。后续对话将从空白上下文开始。"

        divider_msg = service.store.message(
            room_id,
            "system",
            divider_text,
            step="context-clear",
            archiveId=arch_id,
            archiveRelPath=arch_rel,
        )
        now_ts = time.time()
        cutoff_seq = max(prev_max_seq, int((divider_msg or {}).get("seq") or 0))

        new_mem = default_room_memory(room_id)
        new_mem["compactedUpToSeq"] = cutoff_seq
        new_mem["contextClearedUpToSeq"] = cutoff_seq
        new_mem["distilledUpToSeq"] = max(int(prev_mem.get("distilledUpToSeq") or 0), cutoff_seq)
        new_mem["contextClearedAt"] = now_ts
        new_mem["updatedAt"] = now_ts
        new_mem["version"] = int(prev_mem.get("version") or 0) + 1
        distilled_runs = list(prev_mem.get("distilledRunIds") or [])
        if latest_run and latest_run.get("id") and latest_run["id"] not in distilled_runs:
            distilled_runs.append(str(latest_run["id"]))
        new_mem["distilledRunIds"] = distilled_runs[-100:]

        archives = list(prev_mem.get("archiveDocs") or [])
        if archive_doc:
            archives.append(archive_doc)
        new_mem["archiveDocs"] = archives
        if arch_id:
            new_mem["latestArchiveId"] = arch_id
        elif mode == "archive_and_clear":
            new_mem["latestArchiveId"] = str(prev_mem.get("latestArchiveId") or "")
        else:
            new_mem["latestArchiveId"] = ""

        if keep_pinned:
            new_mem["pinnedNotes"] = str(prev_mem.get("pinnedNotes") or "")
            new_mem["constraints"] = list(prev_mem.get("constraints") or [])

        saved_mem = service.store.save("room_memory", normalize_room_memory(new_mem, room_id))

        runs_to_settle: dict[str, dict[str, Any]] = {}
        for item in service.store.runs_in_room_by_statuses(
            room_id, ("awaiting_user", "interrupted", "awaiting_acceptance"), limit=64
        ):
            rid = str((item or {}).get("id") or "")
            if rid:
                runs_to_settle[rid] = item
        for item in service.store.runs_in_room_by_statuses(
            room_id, ("failed", "rejected"), limit=16
        ):
            rid = str((item or {}).get("id") or "")
            if rid and rid not in runs_to_settle:
                runs_to_settle[rid] = item
        if latest_run and latest_run.get("status") not in EXECUTING_RUN_STATUSES:
            l_rid = str(latest_run.get("id") or "")
            if l_rid and l_rid not in runs_to_settle:
                runs_to_settle[l_rid] = latest_run

        settled_run_ids: list[str] = []
        for rid, run_item in runs_to_settle.items():
            updated_run = dict(run_item)
            st = str(updated_run.get("status") or "")
            if st in ("awaiting_user", "interrupted"):
                scrub_abandoned_inflight(updated_run, preserve_unknown_inflight=False, clear_warm_chats=True)
                updated_run.update(
                    status="cancelled",
                    error="",
                    errorKind="",
                    pendingApproval=None,
                    resumeFromCheckpoint=False,
                    cancelledByContextClear=True,
                )
            elif st == "awaiting_acceptance":
                updated_run.update(
                    status="completed",
                    acceptance={
                        "note": "清空上下文时自动结清上一轮待验收交付",
                        "at": now_ts,
                        "actor": "operator",
                        "auto": True,
                    },
                )
            updated_run["compactedContext"] = None
            updated_run["reservedTokens"] = 0
            updated_run["needsManualCompact"] = False
            updated_run["autoCompactCount"] = 0
            updated_run["contextClearedSeq"] = cutoff_seq
            updated_run["contextClearedAt"] = now_ts
            updated_run["updatedAt"] = now_ts
            service.store.save("run", updated_run)
            settled_run_ids.append(rid)

        with service.store._stats_lock:
            service.store._summary_cache.pop(room_id, None)
        service.store._bump_rev(room_id=room_id, invalidate_kind="room_memory")

    if hasattr(service.board, "broadcast"):
        try:
            service.board.broadcast("collaboration", {"roomId": room_id, "kind": "context_clear", "mode": mode})
        except Exception:
            pass

    return {
        "roomId": room_id,
        "mode": mode,
        "keepPinned": keep_pinned,
        "beforeTokens": before_tokens,
        "afterTokens": 0,
        "clearedUpToSeq": cutoff_seq,
        "archiveSkipped": archive_skipped,
        "archiveDoc": archive_doc,
        "kbArchive": kb_archive,
        "settledRunIds": settled_run_ids,
        "memory": saved_mem,
        "compressor": resolve_compressor_info(service.board, store=service.store),
    }
