"""多Agent协作调度器的重启恢复、在途清理、热会话健康判定与失败检查点驱逐。"""
from __future__ import annotations

import contextlib
import json
import os
import threading
from typing import Any

from . import circuit_breaker, collaboration_tools, env_compat
from .session_discovery import _redact_secrets

_READONLY_STEP_PREFIXES = ("clarify", "review", "direct-review", "synthesize", "peer:")
_NON_REUSABLE_CHAT_STATUSES = frozenset({
    "closed",
    "error",
    "interrupted",
    "cancelled",
    "starting",
    "running",
})
_NON_RETRYABLE_ERROR_HINTS = (
    "单步安全熔断",
    "超出已批准权限",
    "绑定项目文件夹已不可用",
    "未在本机安装",
    "需要浏览器授权",
    "invalid api key",
    "unauthorized",
    "permission denied",
    "quota exceeded",
    "配额已用尽",
    "not logged in",
    "401",
    "auth",
)
_FALLBACK_BLOCKED_HINTS = (
    "绑定项目文件夹已不可用",
    "超出已批准权限",
)
_QUOTA_OR_INFRA_CLI_HINTS = (
    "quota",
    "配额",
    "额度",
    "usage limit",
    "rate limit",
    "429",
    "credits",
    "insufficient",
    "billing",
    "not logged in",
    "需要浏览器授权",
    "401",
    "auth required",
    "unauthorized",
    "invalid api key",
    "未在本机安装",
    "冷启动超时",
    "empty output",
    "mcp 连接断开",
    "mcp session",
    "unknown or expired mcp-session-id",
    "connection reset",
    "broken pipe",
    "502",
    "503",
    "504",
    "service unavailable",
)
_HEAVY_ACP_HARNESSES = frozenset({"devin", "opencode", "goose", "deepseek-harness"})
_HARNESS_SEM_LOCK = threading.Lock()
_HARNESS_SEMAPHORES: dict[str, threading.Semaphore] = {}


def _compact_inflight_record(item: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "key",
        "expertId",
        "backend",
        "at",
        "chatId",
        "reservedTokens",
        "permission",
        "resolvedPermission",
        "reservedRefunded",
    )
    return {k: item[k] for k in keep if k in item}


def collect_abandoned_inflight(run: dict[str, Any]) -> list[dict[str, Any]]:
    """汇总 run 中残留的 inFlight 与 inFlightMap 条目并按 key 去重。"""
    merged: dict[str, dict[str, Any]] = {}
    anonymous: list[dict[str, Any]] = []
    raw_items: list[Any] = []
    infl_map = run.get("inFlightMap")
    if isinstance(infl_map, dict):
        raw_items.extend(infl_map.values())
    if isinstance(run.get("inFlight"), dict):
        raw_items.append(run["inFlight"])

    for item in raw_items:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        if not key:
            anonymous.append(dict(item))
            continue
        prev = merged.get(key)
        if prev is None or (int(item.get("reservedTokens") or 0) > int(prev.get("reservedTokens") or 0)):
            merged[key] = dict(item)
        elif item.get("reservedRefunded") and not prev.get("reservedRefunded"):
            prev["reservedRefunded"] = True
    return list(merged.values()) + anonymous


def scrub_abandoned_inflight(
    run: dict[str, Any],
    *,
    preserve_unknown_inflight: bool = False,
    clear_warm_chats: bool = True,
    close_chat_fn: Any = None,
) -> dict[str, int]:
    """清理废弃的在途调用、退还泄漏的 reservedTokens，并释放失效热会话与临时 MCP 配置。"""
    abandoned = collect_abandoned_inflight(run)
    refunded = 0
    uncertain = run.setdefault("uncertainCalls", [])
    for item in abandoned:
        if not item.get("reservedRefunded"):
            refunded += max(0, int(item.get("reservedTokens") or 0))
            item["reservedRefunded"] = True
        uncertain.append(_compact_inflight_record(item))
    if len(uncertain) > 200:
        del uncertain[:-200]

    if refunded > 0:
        run["reservedTokens"] = max(0, int(run.get("reservedTokens") or 0) - refunded)

    run["inFlightMap"] = {}
    cur_infl = run.get("inFlight")
    has_ctx = isinstance(run.get("room"), dict) and isinstance(run.get("team"), dict)
    is_unknown_infl = (not has_ctx) or (isinstance(cur_infl, dict) and not cur_infl.get("backend"))
    if not (preserve_unknown_inflight and cur_infl is not None and is_unknown_infl):
        run["inFlight"] = None

    if clear_warm_chats:
        warm_map = run.get("_warmCliChats")
        if isinstance(warm_map, dict):
            if callable(close_chat_fn):
                for cid in list(warm_map.values()):
                    try:
                        if int(cid) > 0:
                            close_chat_fn(int(cid))
                    except Exception:
                        pass
            run["_warmCliChats"] = {}
        tmp_cfgs = run.get("_tempMcpConfigs")
        if isinstance(tmp_cfgs, list):
            for cfg_path in list(tmp_cfgs):
                try:
                    if cfg_path and os.path.isfile(cfg_path):
                        os.unlink(cfg_path)
                except OSError:
                    pass
            run["_tempMcpConfigs"] = []

    return {"abandonedCount": len(abandoned), "refundedTokens": refunded}


def is_safe_auto_resume(run: dict[str, Any], *, max_recover: int = 3) -> bool:
    """判定任务在网关重启后是否可以安全自动续跑（仅放行无在途、API、或只读/安全步骤）。"""
    room = run.get("room")
    team = run.get("team")
    if not isinstance(room, dict) or not isinstance(team, dict):
        return False
    if int(run.get("restartRecoverCount") or 0) >= max_recover:
        return False

    abandoned = collect_abandoned_inflight(run)
    if not abandoned:
        return True

    for item in abandoned:
        backend = str(item.get("backend") or "").strip().lower()
        if backend == "api":
            continue
        if backend != "cli":
            return False
        res_perm = str(item.get("resolvedPermission") or "").strip().lower()
        perm = str(item.get("permission") or "").strip().lower()
        if res_perm in ("read-only", "plan", "dry-run") or perm == "read-only":
            continue
        step_key = str(item.get("key") or "").strip()
        exp_id = str(item.get("expertId") or "").strip()
        expert = team.get(exp_id) if isinstance(team.get(exp_id), dict) else None
        if step_key.startswith(_READONLY_STEP_PREFIXES) and expert is not None:
            role = str(expert.get("role") or "").strip().lower()
            if role in ("lead", "reviewer"):
                continue
            try:
                if collaboration_tools.resolve_effective_policy(expert, room).get("autoApprove"):
                    continue
            except Exception:
                pass
        return False
    return True


def evict_failed_step_checkpoints(run: dict[str, Any]) -> list[str]:
    """清理失败/中断步骤的残余检查点，避免恢复时卡在坏输出或旧轮次。"""
    calls = run.get("calls")
    if not isinstance(calls, dict) or not calls:
        return []
    evicted: list[str] = []

    def _pop(k: str) -> None:
        if k in calls:
            calls.pop(k, None)
            evicted.append(k)

    tasks = run.get("tasks") or []
    results = run.get("results") or {}
    phase = str(run.get("phase") or "")
    if not tasks:
        clarify_key = "clarify:" + str(len((run.get("clarification") or {}).get("rounds") or []) + 1)
        _pop(clarify_key)
        _pop(clarify_key + ":retry")
    elif all(t.get("id") in results for t in tasks) and phase in ("execute", "review"):
        r_round = int(run.get("repairRound") or 0)
        r_key = "review" if r_round == 0 else f"review:{r_round}"
        _pop(r_key)
        _pop(r_key + ":retry")
    elif phase == "synthesize" and not run.get("final"):
        _pop("synthesize")
        _pop("synthesize:retry")

    for item in collect_abandoned_inflight(run):
        k = str(item.get("key") or "").strip()
        if k.endswith((":retry", ":recover")):
            _pop(k)
    task_errors = run.get("taskErrors")
    if isinstance(task_errors, dict):
        for tid_err in task_errors:
            _pop(f"task:{tid_err}")
            _pop(f"task:{tid_err}:recover")
    return evicted


def is_warm_chat_reusable(detail: dict[str, Any] | None) -> bool:
    """判断热 CLI/ACP 会话是否处于健康可复用状态。"""
    if not isinstance(detail, dict):
        return False
    status = str(detail.get("status") or "").strip().lower()
    if status in _NON_REUSABLE_CHAT_STATUSES:
        return False
    if detail.get("disconnected") or detail.get("running"):
        return False
    if detail.get("canSend", True) is False:
        return False
    return True


def format_cli_failure(
    chat_id: int,
    harness: str,
    detail: dict[str, Any] | None,
    msgs_now: list[dict[str, Any]] | None = None,
) -> str:
    """提取真实 CLI/ACP 错误摘要并格式化为可排查且可触发熔断/重试的错误信息。"""
    det = detail if isinstance(detail, dict) else {}
    st = str(det.get("status") or "error").strip() or "error"
    reason = str(det.get("lastError") or det.get("last_error") or "").strip()
    if not reason:
        msg_list = msgs_now if isinstance(msgs_now, list) else (det.get("messages") or [])
        for m in reversed(msg_list):
            if not isinstance(m, dict):
                continue
            mkind = str(m.get("kind") or "").lower()
            mstatus = str(m.get("status") or "").lower()
            if mkind == "error" or mstatus == "error":
                txt = str(m.get("content") or m.get("text") or "").strip()
                if txt:
                    reason = txt
                    break
    if reason:
        clean_reason = _redact_secrets(" ".join(reason.splitlines())).strip()[:260]
        return f"CLI 调用失败（{harness} 会话 #{chat_id}，状态 {st}）：{clean_reason}"
    return f"CLI 调用失败（{harness} 会话 #{chat_id}，状态 {st}），请检查关联会话"


def is_non_retryable_cli_error(exc_or_msg: BaseException | str) -> bool:
    """判断是否为权限/本地缺失/鉴权/额度等不应在同引擎自动重试的确定性 CLI 错误。"""
    raw = str(exc_or_msg or "")
    low = raw.lower()
    return any(hint in low for hint in _NON_RETRYABLE_ERROR_HINTS)


def is_fallback_blocked_error(exc_or_msg: BaseException | str) -> bool:
    """仅工作区不可用或策略硬阻断权限才禁止跨引擎降级；鉴权/额度/冷启动超时等均允许立即降级。"""
    raw = str(exc_or_msg or "")
    return any(hint in raw for hint in _FALLBACK_BLOCKED_HINTS)


def is_quota_or_infra_cli_error(exc_or_msg: BaseException | str) -> bool:
    """识别账号额度耗尽、限流、未登录、进程冷启动超时、MCP 传输断连等基础设施异常（允许 Worker 保权限跨端接力）。"""
    if is_fallback_blocked_error(exc_or_msg):
        return False
    low = str(exc_or_msg or "").lower()
    return any(hint in low for hint in _QUOTA_OR_INFRA_CLI_HINTS)


_TRANSIENT_DAG_HINTS = (
    "timeout", "timed out", "429", "502", "503", "504",
    "connection", "reset", "rate limit", "temporarily",
    "空输出", "empty", "eof", "broken pipe", "冷启动超时",
)
_DETERMINISTIC_DAG_HINTS = (
    "预算", "token", "配置不可用", "凭据已过期", "Base URL",
    "权限", "不可用", "不存在", "无效", "非法", "禁止", "格式", "CLAIM_REQUIRED",
)


def is_retryable_dag_error(exc: BaseException) -> bool:
    """区分 DAG 节点瞬态故障（可安全 :recover 重试）与确定性逻辑/配置/预算错误（直接抛出避免盲烧配额）。"""
    if is_fallback_blocked_error(exc):
        return False
    raw = str(exc or "")
    low = raw.lower()
    if any(tok in low for tok in _TRANSIENT_DAG_HINTS):
        return True
    if any(tok in raw for tok in _DETERMINISTIC_DAG_HINTS):
        return False
    if isinstance(exc, (ValueError, PermissionError, FileNotFoundError, KeyError, TypeError)):
        return False
    return True


def harness_concurrency_limit(harness: str) -> int:
    hid = str(harness or "").strip().lower()
    if hid == "devin":
        env_v = env_compat.env_str("ALLHARNESS_COLLAB_DEVIN_MAX_CONCURRENCY", "ALLHARNESS_DEVIN_MAX_CONCURRENCY", "FLOWOPS_DEVIN_MAX_CONCURRENCY", default="")
        if env_v:
            try:
                return max(1, min(16, int(env_v)))
            except ValueError:
                pass
    env_all = env_compat.env_str("ALLHARNESS_COLLAB_HARNESS_MAX_CONCURRENCY", "ALLHARNESS_HARNESS_MAX_CONCURRENCY", "FLOWOPS_HARNESS_MAX_CONCURRENCY", default="")
    if env_all:
        try:
            return max(1, min(16, int(env_all)))
        except ValueError:
            pass
    return 2 if hid in _HEAVY_ACP_HARNESSES else 4


@contextlib.contextmanager
def harness_concurrency_slot(
    harness: str,
    stop: threading.Event,
    check_fn: Any = None,
):
    """按 Harness 限制并行重进程并发数，并在排队等待期间响应取消与超时中断。"""
    hid = str(harness or "cli").strip().lower() or "cli"
    with _HARNESS_SEM_LOCK:
        sem = _HARNESS_SEMAPHORES.get(hid)
        if sem is None:
            sem = threading.Semaphore(harness_concurrency_limit(hid))
            _HARNESS_SEMAPHORES[hid] = sem
    acquired = False
    try:
        while not acquired:
            if stop.is_set():
                raise InterruptedError("cancelled while waiting harness slot")
            if callable(check_fn):
                check_fn()
            acquired = sem.acquire(timeout=0.25)
        yield
    finally:
        if acquired:
            sem.release()


def close_collab_chat_safely(chat_mgr: Any, chat_id: int, *, reap_delay_sec: float = 1.2) -> None:
    """协作调用结束/中断时安全关闭底层会话，并延迟复查晚启动的后台 ACP 子进程防止孤儿泄漏。"""
    if not chat_mgr or int(chat_id or 0) <= 0:
        return
    cid = int(chat_id)
    try:
        if hasattr(chat_mgr, "cancel"):
            chat_mgr.cancel(cid, actor="collaboration")
    except Exception:
        pass
    try:
        if hasattr(chat_mgr, "close"):
            chat_mgr.close(cid, actor="collaboration")
    except Exception:
        pass
    if reap_delay_sec > 0 and hasattr(chat_mgr, "_states") and hasattr(chat_mgr, "storage"):
        def _reap_late_boot() -> None:
            try:
                row = chat_mgr.storage.get_chat_session(cid)
                if not row or row.get("status") != "closed":
                    return
                st = chat_mgr._states.get(cid) if isinstance(chat_mgr._states, dict) else None
                if st is None:
                    return
                with st.lock:
                    has_live = bool(st.client is not None or st.booting)
                if has_live and hasattr(chat_mgr, "close"):
                    chat_mgr.close(cid, actor="collaboration")
            except Exception:
                pass
        t = threading.Timer(float(reap_delay_sec), _reap_late_boot)
        t.daemon = True
        t.name = f"collab-reap-{cid}"
        t.start()


def resolve_fallback_cli_candidates(
    service: Any,
    expert: dict[str, Any],
    failed_harness: str,
    *,
    limit: int = 2,
    preserve_permission: bool = False,
) -> list[dict[str, Any]]:
    """返回最多 limit 个能力等价且当前未熔断的健康备选 CLI 专家配置。"""
    from .collaboration import chat_capable, resolve_permission

    raw_items = service._harness_items() if hasattr(service, "_harness_items") else []
    avail_map = {
        str(x.get("id") or "").strip().lower(): x
        for x in (raw_items or [])
        if isinstance(x, dict) and chat_capable(x) and str(x.get("id") or "").strip()
    }
    fb_hids = circuit_breaker.select_fallback_harnesses(failed_harness, set(avail_map.keys()), limit=limit)
    out: list[dict[str, Any]] = []
    req_perm = str(expert.get("permissionMode") or "read-only")
    if req_perm in ("read-write", "bypass") and not (bool(expert.get("allowFallback")) or preserve_permission):
        req_perm = "read-only"
    for fb_hid in fb_hids:
        fb_item = avail_map.get(fb_hid) or {}
        try:
            fb_perm = resolve_permission(fb_item, req_perm)
        except Exception:
            fb_perm = "read-only"
        out.append(dict(
            expert,
            harness=fb_hid,
            model=str(fb_item.get("effectiveModel") or ""),
            resolvedPermission=fb_perm,
        ))
    return out


def _pick_healthy_chat_provider(service: Any) -> dict[str, Any] | None:
    oai_store = getattr(getattr(getattr(service, "board", None), "runner", None), "openai_store", None)
    if oai_store is None or not hasattr(oai_store, "list_providers"):
        return None
    try:
        provs = oai_store.list_providers() or []
    except Exception:
        return None
    cand = circuit_breaker.select_fallback_provider("", provs, purpose="chat")
    if not cand:
        return None
    pid = str(cand.get("id") or "").strip()
    if hasattr(oai_store, "get_provider"):
        try:
            full = oai_store.get_provider(pid, purpose="chat", include_secret=True)
            if isinstance(full, dict):
                return dict(full)
        except Exception:
            pass
    return dict(cand)


def run_api_fallback_for_cli(
    service: Any,
    run: dict[str, Any],
    expert: dict[str, Any],
    prompt: str,
    stop: threading.Event,
    started: float,
    *,
    primary_harness: str,
    step_key: str,
    call_meta: dict[str, Any] | None = None,
    policy: dict[str, Any] | None = None,
) -> str | None:
    """当所有可用 CLI 引擎均不可用时，使用挂载完整 MCP/本地工具运行时的网关健康 API 模型兜底完成本步任务。"""
    prov = _pick_healthy_chat_provider(service)
    if not prov:
        return None
    from . import collaboration as _collab_mod

    stream_fn = getattr(_collab_mod, "stream_chat_completion", None)
    if not callable(stream_fn):
        return None
    pid = str(prov.get("id") or "api")
    exp_id = str(expert.get("id") or "")
    service.store.message(
        run["roomId"], "system",
        f"所有可用 CLI 引擎均不可用（原引擎 {primary_harness}），已自动兜底切换至带工具健康 API 模型 {pid} 完成本步任务",
        runId=run["id"], agentId=exp_id, step="fallback", fallbackFrom=primary_harness,
    )
    sys_prompt = "你是多Agent协作系统的应急兜底专家，已挂载本群 MCP 与工具能力，请严格依据实测证据与约束直接完成本步任务并遵守输出格式。"
    try:
        eff_policy = policy or collaboration_tools.resolve_effective_policy(expert, run.get("room"))
        tool_rt = collaboration_tools.CollabToolRuntime(service, run, expert, eff_policy)
        res = collaboration_tools.run_api_tool_loop(
            service, run, exp_id, expert, step_key, prov, sys_prompt, prompt[:48000], tool_rt,
            stream_fn=stream_fn, max_tokens=int(expert.get("maxOutputTokens") or 4096),
            stop=stop, started=started, visible=False,
            on_delta=lambda _d: None, on_thought=lambda _t: None,
            set_progress=lambda _p: None, flush_thought=lambda _f=False: None,
        )
        out = str((res or {}).get("text") or (res or {}).get("content") or "").strip()
        if not out:
            return None
        circuit_breaker.GLOBAL_BREAKER.record_success(f"provider:{pid}")
        if call_meta is not None:
            call_meta["fallbackFrom"] = primary_harness
            call_meta["effectiveProviderId"] = pid
            if prov.get("model"):
                call_meta["effectiveModel"] = str(prov["model"])
        return out
    except Exception as exc:
        circuit_breaker.GLOBAL_BREAKER.record_failure(f"provider:{pid}", exc)
        return None


def try_repair_structured_output(
    service: Any,
    run: dict[str, Any],
    raw_output: str,
    validator: Any,
    *,
    retry_hint: str = "",
    expert: dict[str, Any] | None = None,
    stop: threading.Event | None = None,
) -> Any | None:
    """两级轻量结构化修复：先零成本扫描末尾 JSON 候选，再走快速 API 无损抽取，免除重型 CLI 重跑。"""
    raw = str(raw_output or "").strip()
    if not raw:
        return None
    decoder = json.JSONDecoder()
    brace_positions = [idx for idx, ch in enumerate(raw) if ch == "{"]
    for idx in reversed(brace_positions[-24:]):
        try:
            candidate, _ = decoder.raw_decode(raw[idx:])
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict):
            try:
                return validator(json.dumps(candidate, ensure_ascii=False))
            except (ValueError, json.JSONDecodeError):
                continue

    is_cli = isinstance(expert, dict) and str(expert.get("backend") or "") != "api"
    if len(raw) < 40 and not is_cli:
        return None
    prov = _pick_healthy_chat_provider(service)
    if not prov:
        return None
    from . import collaboration as _collab_mod

    stream_fn = getattr(_collab_mod, "stream_chat_completion", None)
    if not callable(stream_fn):
        return None
    extract_prov = dict(prov, temperature=0.0)
    extract_prompt = (
        "请把下面专家输出无损转换为严格合法的单个 JSON 对象。"
        "严禁编造、删改原始结论、证据或驳回项，只做结构化抽取。\n"
        + (f"目标格式要求：{retry_hint}\n" if retry_hint else "")
        + "\n专家原始输出：\n" + raw[:24000]
    )
    try:
        res = stream_fn(
            extract_prov,
            [
                {"role": "system", "content": "你是严格 JSON 结构化抽取器，只输出单个合法 JSON 对象。"},
                {"role": "user", "content": extract_prompt},
            ],
            max_tokens=2048,
            cancel_event=stop,
        )
        extracted = str((res or {}).get("text") or (res or {}).get("content") or "").strip()
        if not extracted:
            return None
        return validator(extracted)
    except Exception:
        return None
