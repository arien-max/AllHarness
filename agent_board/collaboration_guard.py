"""多Agent协作 · 5维死循环终止、4类意图与3层主动防跑偏、阶段思考降档与高质量交付门禁。"""
from __future__ import annotations

from collections import deque
import hashlib
import os
import re
import time
from typing import Any

from . import cli_setup, env_compat

STEP_FUSE_MARKER = "单步安全熔断"

_TIER_RANK: dict[str, int] = {
    "low": 1,
    "medium": 2,
    "high": 3,
    "xhigh": 4,
    "max": 5,
    "ultra": 6,
}

_AGY_SUFFIX_RE = re.compile(
    r"-(" + "|".join(re.escape(k) for k in _TIER_RANK) + r")$",
    re.IGNORECASE,
)

# --- 4-category task intent classification ---
_STRONG_STRATEGY_RE = re.compile(
    r"(?:策略评估|策略回测|回测验证|回测结果|回测报告|因子评估|因子回测|因子有效性|因子\s*ic|"
    r"选股策略|选股效果|模型回测|实盘模拟|策略收益|策略表现|策略优化|策略研发|alpha策略|"
    r"横截面动量|分层组合|多空分层|分层多空|滚动收益|多因子组合|净期望|deflated\s*sharpe|purged\s*k|"
    r"防过拟合|成本滑点|可成交性|quant_kit|"
    r"样本外验证|样本外测试|样本外评估|walk[-\s]?forward|\bsharpe\b|\bdsr\b|\bicir\b)",
    re.IGNORECASE,
)
_WEAK_STRATEGY_RE = re.compile(r"(?:胜率|夏普|回测|alpha|因子|信号表现|收益评估|多空|分层|截面|动量|backtest|\boos\b)", re.IGNORECASE)

_DATA_AUDIT_RE = re.compile(
    r"(?:数据可靠性|数据质量|数据校验|数据完整性|数据一致性|数据核查|数据清洗|数据治理|数据源|"
    r"数据基础|数据基建|data_hub|"
    r"缺失率|落库|复权|对账|字段缺失|表结构|脏数据|停牌|涨跌停字段|行情数据质量)",
    re.IGNORECASE,
)
_ENGINEERING_RE = re.compile(
    r"(?:卡死|卡顿|死锁|性能|页面|前端|后端|接口|报错|异常|日志|排查|bug|部署|网关|架构|"
    r"重构|配置|压缩|租约|超时|熔断|单测|测试失败|500|403|404)",
    re.IGNORECASE,
)
_DIAGNOSTIC_ACTION_RE = re.compile(
    r"(?:排查|定位|核查|核对|检查|校验|修复|为什么|怎么回事|原因|卡死|失败|报错|缺失|是否可靠)",
    re.IGNORECASE,
)
_NEGATED_STRATEGY_RE = re.compile(
    r"(?:不要|无需|不用|不必|禁止|严禁|并非|不是)(?:做|进行|输出|写|出|给|套用|生成)?(?:策略回测|策略评估|回测|绩效评估)",
    re.IGNORECASE,
)

_DRIFT_HIJACK_RE = re.compile(
    r"(?:双边成本|costBps|30\s*bps|夏普|Sharpe|DSR|"
    r"Purged\s*K|E\[net_pct|净期望|胜率|回测绩效|样本外\s*\(?OOS\)?|选股策略)",
    re.IGNORECASE,
)

_PROCESS_FILLER_RE = re.compile(
    r"^(?:我先|让我|接下来|首先|正在|现在开始|好的，?我|我将|下面我将|让我先)(?:去|来|开始)?(?:查看|检查|搜索|读取|分析|核查|排查)",
    re.IGNORECASE,
)

_WEB_NEED_RE = re.compile(
    r"(?:联网|上网|搜索|查资料|最新|新闻|公告|研报|论文|arxiv|官网|文档|政策|法规|开源|对比业界|市场动态|外盘|宏观|https?://|202[56]年)",
    re.IGNORECASE,
)
_LOCAL_ONLY_RE = re.compile(
    r"(?:当前数据|数据基础|本地|本机|仓库|数据库|落库|表结构|分钟级别|高精度回测|回测数据|缺失率|卡死|卡顿|网关|页面|报错|接口|源码|代码)",
    re.IGNORECASE,
)

CLI_MAX_TOOLS_COORD = env_compat.env_int("ALLHARNESS_COLLAB_CLI_MAX_TOOLS_COORD", "FLOWOPS_COLLAB_CLI_MAX_TOOLS_COORD", default=4, minimum=1)
CLI_MAX_TOOLS_REVIEW = env_compat.env_int("ALLHARNESS_COLLAB_CLI_MAX_TOOLS_REVIEW", "FLOWOPS_COLLAB_CLI_MAX_TOOLS_REVIEW", default=16, minimum=1)
CLI_MAX_TOOLS_TASK = env_compat.env_int("ALLHARNESS_COLLAB_CLI_MAX_TOOLS_TASK", "FLOWOPS_COLLAB_CLI_MAX_TOOLS_TASK", default=60, minimum=1)
CLI_MAX_TOOL_ERRORS = env_compat.env_int("ALLHARNESS_COLLAB_CLI_MAX_TOOL_ERRORS", "FLOWOPS_COLLAB_CLI_MAX_TOOL_ERRORS", default=18, minimum=1)
CLI_MAX_CONSEC_TOOL_ERRORS = env_compat.env_int("ALLHARNESS_COLLAB_CLI_MAX_CONSEC_TOOL_ERRORS", "FLOWOPS_COLLAB_CLI_MAX_CONSEC_TOOL_ERRORS", default=8, minimum=1)
COLLAB_MAX_PIVOTS = env_compat.env_int("ALLHARNESS_COLLAB_MAX_PIVOTS", "FLOWOPS_COLLAB_MAX_PIVOTS", default=1, minimum=0)


def _parse_single_thought_env() -> int:
    for key in (
        "ALLHARNESS_COLLAB_CLI_MAX_SINGLE_THOUGHT_CHARS",
        "ALLHARNESS_COLLAB_MAX_THOUGHT_CHARS",
        "FLOWOPS_COLLAB_CLI_MAX_SINGLE_THOUGHT_CHARS",
        "FLOWOPS_COLLAB_MAX_THOUGHT_CHARS",
    ):
        raw = os.environ.get(key)
        if raw is not None and str(raw).strip():
            if key.startswith("FLOWOPS_"):
                env_compat.record_legacy_env(key)
            try:
                val = int(str(raw).strip())
                return 0 if val <= 0 else max(2000, val)
            except (TypeError, ValueError):
                continue
    return 80000


CLI_MAX_THOUGHT_BURSTS = env_compat.env_int("ALLHARNESS_COLLAB_CLI_MAX_THOUGHT_BURSTS", "FLOWOPS_COLLAB_CLI_MAX_THOUGHT_BURSTS", default=45, minimum=1)
CLI_NO_PROGRESS_SEC = env_compat.env_float("ALLHARNESS_COLLAB_CLI_NO_PROGRESS_SEC", "FLOWOPS_COLLAB_CLI_NO_PROGRESS_SEC", default=300.0, minimum=5.0)
CLI_STEP_SEC_COORD = env_compat.env_float("ALLHARNESS_COLLAB_CLI_STEP_SEC_COORD", "FLOWOPS_COLLAB_CLI_STEP_SEC_COORD", default=300.0, minimum=5.0)
CLI_STEP_SEC_REVIEW = env_compat.env_float("ALLHARNESS_COLLAB_CLI_STEP_SEC_REVIEW", "FLOWOPS_COLLAB_CLI_STEP_SEC_REVIEW", default=600.0, minimum=5.0)
CLI_STEP_SEC_TASK = env_compat.env_float("ALLHARNESS_COLLAB_CLI_STEP_SEC_TASK", "FLOWOPS_COLLAB_CLI_STEP_SEC_TASK", default=900.0, minimum=5.0)
CLI_MAX_SINGLE_THOUGHT_CHARS = _parse_single_thought_env()


def classify_task_intent(objective: str) -> str:
    """4类任务意图分类：strategy_eval / data_audit / engineering / general_research。"""
    obj = str(objective or "").strip()
    if not obj:
        return "general_research"
    cleaned = _NEGATED_STRATEGY_RE.sub("", obj)

    data_hits = len(_DATA_AUDIT_RE.findall(cleaned))
    eng_hits = len(_ENGINEERING_RE.findall(cleaned))
    diag_hits = len(_DIAGNOSTIC_ACTION_RE.findall(cleaned))
    strong_strat_hits = len(_STRONG_STRATEGY_RE.findall(cleaned))
    weak_strat_hits = len(_WEAK_STRATEGY_RE.findall(cleaned))

    strat_score = strong_strat_hits * 3 + weak_strat_hits
    non_strat_score = data_hits * 3 + eng_hits * 3 + diag_hits * 2

    if data_hits > 0 and non_strat_score >= strat_score:
        return "data_audit"
    if eng_hits > 0 and (data_hits * 3 + eng_hits * 3) >= strat_score and strong_strat_hits == 0:
        return "engineering"
    if strong_strat_hits > 0 and strat_score >= (data_hits * 3 + eng_hits * 3):
        return "strategy_eval"
    if weak_strat_hits >= 2 and data_hits == 0 and eng_hits == 0:
        return "strategy_eval"
    if data_hits > 0:
        return "data_audit"
    if eng_hits > 0:
        return "engineering"
    return "general_research"


def is_quant_strategy_eval_objective(objective: str) -> bool:
    """仅当任务意图明确为 strategy_eval 时返回 True，防止数据/工程任务被误判。"""
    return classify_task_intent(objective) == "strategy_eval"


def should_run_quant_pre_gate(run: dict[str, Any]) -> bool:
    """仅当用户目标明确为策略/回测评估时才触发确定性量化机器预审门禁。"""
    return classify_task_intent(str((run or {}).get("objective") or "")) == "strategy_eval"


def should_run_web_research(objective: str, intent: str = "", *, has_bound_project: bool = False) -> tuple[bool, str]:
    """智能判断本轮是否需要联网检索：本地数据/代码/工程排查默认跳过公网搜索，防止无关网页污染。"""
    obj = str(objective or "").strip()
    if _WEB_NEED_RE.search(obj):
        return True, ""
    eff_intent = intent or classify_task_intent(obj)
    if eff_intent in ("data_audit", "engineering") or _LOCAL_ONLY_RE.search(obj) or has_bound_project:
        return False, "本轮为本地数据/代码核查任务，已自动跳过无关公网搜索（如需强制联网请在提问中注明「联网检索」）"
    return True, ""


def build_isolated_room_instructions(instructions: str, intent: str) -> str:
    """对非策略任务隔离群常驻策略条款，防止背景约束劫持当前问题。"""
    raw = str(instructions or "").strip()
    if not raw or intent == "strategy_eval":
        return raw
    if _STRONG_STRATEGY_RE.search(raw) or _DRIFT_HIJACK_RE.search(raw):
        return f"[群聊常驻背景约束（其中策略回测/成本bps/T+1/DSR专用条款对本轮「{intent}」任务自动休眠，严禁套用）]\n{raw}"
    return raw


def build_scope_anchor_block(objective: str, *, is_quant_eval: bool, intent: str = "") -> str:
    """生成嵌入用户原话与负面清单的任务焦点红线，防止背景约束或历史记忆偏题。"""
    eff_intent = intent or ("strategy_eval" if is_quant_eval else "general_research")
    obj_clip = re.sub(r"\s+", " ", str(objective or "").strip())[:200]
    lines = [
        f"【任务焦点红线】本轮唯一目标严格锚定为用户任务：「{obj_clip}」。"
        "群约束、长期记忆、近期对话尾窗与知识库召回仅作背景参考，严禁偏题展开。"
    ]
    if eff_intent == "strategy_eval" or is_quant_eval:
        lines.append(
            "本轮属于量化策略/回测评估任务：以成本后净期望 E[net_pct|fillable]*fill_rate 为目标，"
            "核查数据泄漏、成本滑点、A股T+1与样本外证据。"
        )
    else:
        lines.append(
            f"本轮意图分类为「{eff_intent}」，并非策略回测绩效评估任务：直接聚焦用户问题本身给出可核验证据与结论，"
            "禁止把本轮改写为策略绩效评估报告；若用户问题本身提及某字段名（如胜率/夏普等），可原样引用字段名与数据状态，但不得擅自推导策略绩效结论。"
        )
    return "\n".join(lines)


def build_recency_goal_reminder(objective: str, intent: str) -> str:
    """在长提示词尾部二次锚定用户目标（对抗 Lost-in-the-Middle）。"""
    obj_clip = re.sub(r"\s+", " ", str(objective or "").strip())[:180]
    if intent == "strategy_eval":
        return f"\n【再次锚定本轮目标】请确认输出直接回应「{obj_clip}」，结论须附 A/B/C 证据等级与边界。"
    return f"\n【再次锚定本轮目标】请确认输出直接解决了「{obj_clip}」；严禁把本轮改写成无关的策略回测评估。"


def build_clarify_routing_rules(max_tasks: int) -> str:
    return (
        "0) 严守任务焦点，禁止把非策略评估问题（如数据可靠性/工程排查）改写为策略回测；"
        "【阶段零工具提速硬约束】当前仅做任务路由与拆单决策，严禁调用任何文件检索/Shell/MCP工具提前代做执行工作，请立即直接输出路由 JSON！"
        "简单问答或明确结论优先 action=reply；单专家可独立完成的常规排查/分析/修复一律优先 action=direct 并设 \"fastTrack\":true（免多余审计与汇总直出）；"
        "仅复杂跨模块研究、高风险量化回测或多视角会审才用 action=plan；"
        "1) 默认一气呵成推进，严禁轻易返回 action=ask 打断用户！凡能结合仓库现状与合理显式假设推进的任务，一律写入 ledger.assumptions 后直接 direct 或 plan；仅当目标完全缺失/自相矛盾或涉及不可逆破坏操作必须人工拍板时，才允许提出 1 个最关键问题（给 2–4 个互斥选项）；"
        "2) 边界清楚且单个专家可完成时，action=direct（常规核查/问答请附 \"fastTrack\":true），选择最合适执行专家并重写可验收 instruction；"
        "3) 复杂、跨步骤或多专家互补任务，action=plan，按用户任务拆解精炼互补子任务（宁精勿滥，通常 2–3 项即可）并 @ 指定专家；"
        "4) 不能增加预算、成员或权限，不能让主理人/审计者执行，不得多轮空转追问；"
        "5) 输出务必精炼：question≤160字，reason≤120字，每个选项 label≤24字、description≤80字。"
        '\n仅返回JSON：{"action":"reply|ask|direct|plan","reason":"判断依据(≤120字)",'
        '"ledger":{"intent":"核心意图","facts":["已知事实"],"assumptions":["待核验假设"],"decisions":["约束决策"],"openQuestions":["待解疑问"],"dimensions":["分析维度"]},'
        '"reply":"reply时必填(直接给用户的完整回答)",'
        '"question":"ask时必填(≤160字)","options":[{"id":"a","label":"短选项(≤24字)","description":"一句话路径差异(≤80字)"}],'
        '"expertId":"direct时必填(必须来自可执行专家列表id)","fastTrack":true,"instruction":"direct时必填","acceptance":"验收证据",'
        '"tasks":[{"id":"t1","expertId":"必须来自可执行专家列表id","dependsOn":[],"instruction":"任务","acceptance":"验收证据","verifyCommand":"可选:只读/测试验证命令"}]}。'
        f"plan 最多{max_tasks}项，依赖必须排在前面。"
    )


def build_worker_norm_block(intent: str, objective: str) -> str:
    if intent == "strategy_eval":
        body = (
            "\n输出规范（量化与工程研讨标准）：结构化给出「1) 核心假设与结论、2) 可核验证据与证据等级（A=实测/回测/命令输出，"
            "B=源码/日志/知识库归档直证，C=推导/待验证假设）、3) 量化与实验核验（样本外 OOS、幸存者/前视偏差、交易成本/滑点、"
            "样本量 N 与失效边界）、4) 关键边界、局限与未完成项」；严禁把 C 级推测写成 A 级实测。"
        )
    else:
        body = (
            "\n输出规范：紧扣用户当前任务直接作答，结构化给出「1) 核心结论、2) 可核验证据与证据等级（A=实测/命令输出，"
            "B=源码/日志直证，C=推导/待验证假设）、3) 边界与未完成项」；严禁偏题或输出策略回测模板，控制检索次数并在证据足够时立即收敛输出。"
        )
    return body + build_recency_goal_reminder(objective, intent)


def build_review_focus_block(intent: str, *, round_no: int = 0) -> str:
    delta_rule = (
        f"【增量复审极速模式（第 {round_no} 轮）】本次仅需针对「上一轮审计驳回项」逐条核验是否已修复或已如实降级声明边界，"
        "严禁对已通过部分重做全仓搜索，工具核查请严格控制在 ≤6 次精准读取内立即裁定！"
        if round_no > 0
        else "【精准抽检效率约束】优先抽样核验核心结论引用的关键文件/数据口径，严禁复刻执行专家做全仓地毯式 Grep 扫描，工具调用请控制在 ≤8 次精准读取内立即收敛输出 JSON！"
    )
    if intent == "strategy_eval":
        return (
            "重点核查 1) 证据等级是否虚标（严禁 C 级推导冒充 A 级实测）；"
            "2) 量化/实验是否存在样本外(OOS)缺失、前视/幸存者偏差、成本滑点遗漏或小样本过拟合；"
            "3) 结论与代码/知识库召回证据是否一致。"
            + delta_rule
        )
    return (
        "重点核查 1) 产出是否紧扣用户当前任务（严禁偏题或强行套用无关的策略回测模板）；"
        "2) 证据等级是否虚标（严禁 C 级推导冒充 A 级实测）；"
        "3) 关键结论是否与已查证事实一致。"
        + delta_rule
    )


def detect_output_drift(objective: str, output: str, intent: str = "") -> dict[str, Any]:
    """事后语义跑偏检测：识别非策略任务却输出策略回测绩效报告的劫持现象。"""
    eff_intent = intent or classify_task_intent(objective)
    out_text = str(output or "").strip()
    obj_str = str(objective or "")
    if eff_intent == "strategy_eval" or not out_text:
        return {"drifted": False, "intent": eff_intent, "reason": "", "hijackHits": 0, "domainHits": 0}
    if re.search(r"(?:quant_kit|防过拟合|过拟合|成本滑点|可成交性|量化风控)", obj_str, re.IGNORECASE) and not _NEGATED_STRATEGY_RE.search(obj_str):
        return {"drifted": False, "intent": eff_intent, "reason": "", "hijackHits": 0, "domainHits": 0}

    obj_hijack = {m.lower() for m in _DRIFT_HIJACK_RE.findall(obj_str)}
    hijack_matches = [m for m in _DRIFT_HIJACK_RE.findall(out_text) if m.lower() not in obj_hijack]
    distinct_hijack = {m.lower() for m in hijack_matches}
    domain_re = _DATA_AUDIT_RE if eff_intent == "data_audit" else (_ENGINEERING_RE if eff_intent == "engineering" else _DIAGNOSTIC_ACTION_RE)
    domain_hits = len(domain_re.findall(out_text))

    # Extract 2-char Chinese bigrams + ASCII tokens for accurate coverage
    obj_tokens: list[str] = []
    for seg in re.findall(r"[\u4e00-\u9fff]+", obj_str):
        if len(seg) >= 2:
            obj_tokens.extend(seg[i : i + 2] for i in range(len(seg) - 1))
    obj_tokens.extend(re.findall(r"[A-Za-z0-9_]{3,}", obj_str))
    uniq_tokens = list(dict.fromkeys(obj_tokens))[:24]
    out_low = out_text.lower()
    obj_matched = sum(1 for t in uniq_tokens if t.lower() in out_low)
    obj_coverage = (obj_matched / len(uniq_tokens)) if uniq_tokens else 1.0

    drifted = (len(distinct_hijack) >= 4 or len(hijack_matches) >= 6) and (
        obj_coverage < 0.35 or len(hijack_matches) >= max(4, domain_hits * 2)
    )
    reason = ""
    if drifted:
        reason = f"非策略任务({eff_intent})输出包含 {len(distinct_hijack)} 类策略回测术语({', '.join(sorted(distinct_hijack)[:4])})且偏离原目标"
    return {
        "drifted": drifted,
        "intent": eff_intent,
        "reason": reason,
        "hijackHits": len(hijack_matches),
        "domainHits": domain_hits,
        "objectiveCoverage": round(obj_coverage, 3),
    }


def is_deliverable_output(output: str, objective: str = "", intent: str = "") -> bool:
    """校验产出是否为可交付结论，拦截空输出、过程旁白、未闭合代码块与明显跑偏半成品。"""
    txt = str(output or "").strip()
    if len(txt) < 40:
        return False
    first_line = txt.splitlines()[0].strip()
    if _PROCESS_FILLER_RE.match(first_line) and len(txt) < 400 and "结论" not in txt and "##" not in txt:
        return False
    if txt.count("```") % 2 == 1:
        return False
    if intent and detect_output_drift(objective, txt, intent).get("drifted"):
        return False
    return True


def is_fast_track_eligible(objective: str, output: str, intent: str = "") -> bool:
    """fastTrack 质量门禁：熔断产物、低质半成品或跑偏产出禁止跳过独立审计直出。"""
    txt = str(output or "").strip()
    if not txt or STEP_FUSE_MARKER in txt:
        return False
    return is_deliverable_output(txt, objective, intent)


def is_repair_stagnant(prev_findings: list[str] | None, curr_findings: list[str] | None) -> bool:
    """连续两轮审计驳回阻断项高度重合(>=0.65)时中止无意义返工循环。"""
    prev_list = [re.sub(r"\s+", " ", str(x or "")).strip().lower() for x in (prev_findings or []) if str(x or "").strip()]
    curr_list = [re.sub(r"\s+", " ", str(x or "")).strip().lower() for x in (curr_findings or []) if str(x or "").strip()]
    if not prev_list or not curr_list:
        return False
    prev_toks = set(re.findall(r"[\u4e00-\u9fff]{2}|[a-z0-9_]{2,}", " ".join(prev_list)))
    curr_toks = set(re.findall(r"[\u4e00-\u9fff]{2}|[a-z0-9_]{2,}", " ".join(curr_list)))
    if not prev_toks or not curr_toks:
        return set(prev_list) == set(curr_list)
    jaccard = len(prev_toks & curr_toks) / len(prev_toks | curr_toks)
    return jaccard >= 0.65


def build_host_env_hint() -> str:
    """注入宿主机 OS/Shell 常量提示（放入 static_prefix 以保持 KV Prefix Cache 命中）。"""
    if os.name == "nt":
        return (
            "\n[宿主机运行环境] Windows（默认 Shell 为 PowerShell/cmd，非 Linux bash）："
            "禁止使用 Unix 专用命令或管道（如 `ls -la | head`、`grep`、`sed`、`awk`、`wc -l`）；"
            "请优先使用内置文件/检索/MCP 工具，或使用 `python -c` / PowerShell 原生命令。"
            "同一工具或命令连续报错 2-3 次时，严禁原地死磕，必须立刻切换工具族或换一种实现路径。"
        )
    return (
        "\n[宿主机运行环境] POSIX/Linux Shell：同一工具或命令连续报错 2-3 次时，"
        "严禁原地死磕，必须立刻切换工具族或换一种实现路径。"
    )


def build_strategy_pivot_prompt(
    objective: str,
    step_key: str,
    expert_name: str,
    consec_errors: int,
    recent_errors: list[dict[str, Any]] | None,
    *,
    partial_out: str = "",
    evidence_records: list[dict[str, Any]] | None = None,
    is_json_step: bool = False,
    is_review_step: bool = False,
    extra_reason: str = "",
) -> str:
    """构建连续失败后的「另想办法、不要死磕」策略转向（Strategy Pivot）指令。"""
    seen_lines: list[str] = []
    seen_set: set[str] = set()
    for rec in (recent_errors or [])[-8:]:
        if not isinstance(rec, dict):
            continue
        tname = str(rec.get("tool") or "tool").strip()[:80]
        err = re.sub(r"\s+", " ", str(rec.get("error") or "")).strip()[:160]
        line = f"- {tname}: {err or '执行失败'}"
        if line not in seen_set:
            seen_set.add(line)
            seen_lines.append(line)
    err_block = "\n".join(seen_lines) if seen_lines else "- （多条工具调用连续失败）"

    ok_lines: list[str] = []
    for ev in (evidence_records or [])[-10:]:
        if not isinstance(ev, dict):
            continue
        if str(ev.get("status") or "") == "complete":
            tname = str(ev.get("tool") or "tool").strip()[:60]
            res = re.sub(r"\s+", " ", str(ev.get("resultPreview") or "")).strip()[:180]
            if res:
                ok_lines.append(f"- [已核实] {tname}: {res}")
    ev_block = ("\n已成功采集的部分证据（无需重复采集）：\n" + "\n".join(ok_lines)) if ok_lines else ""
    partial_clip = str(partial_out or "").strip()[:1200]
    partial_block = f"\n此前已生成的阶段草稿（供续接参考）：\n{partial_clip}" if partial_clip else ""
    reason_line = extra_reason.strip() or f"当前步骤已连续工具调用失败 {consec_errors} 次"
    is_think_pivot = any(k in reason_line for k in ("纯思考", "无有效", "过度思考", "重复自语"))

    if is_think_pivot:
        constraints = [
            "1) 立即停止反复权衡、自我复述或空转推理；",
            "2) 如果已有足够线索，立刻直接输出当前最佳结构化结论；",
            "3) 如果仍缺关键事实，请在 1-2 次精准工具调用内取证后立刻收口。",
        ]
    else:
        constraints = [
            "1) 严禁再次执行上述已失败的命令模式或同类无效路径（不要在同一个坑里死磕）；",
            "2) 必须立刻「另想办法」：例如切换为纯只读文件检索/MCP 工具、改用跨平台 `python -c` 脚本、跳过不可达目录，或直接基于上下文已提供的真实材料分析；",
            "3) 若确实无法通过工具获取更多证据，请诚实列出核查缺口并基于已有真实证据给出可控结论，严禁编造未验证事实。",
        ]
    if is_review_step:
        constraints.append(
            "4) 【独立审计红线】关键核验因工具受阻未完成时，严禁放水返回 PASS；"
            "必须诚实给出 REJECT 并在 findings/limitations 中写明具体缺口与工具受阻项。"
        )
    if is_json_step:
        constraints.append("5) 输出必须严格保持单个合法 JSON 对象格式（不要输出额外 Markdown 包裹）。")

    return (
        f"【系统纠偏 · 另想办法，不要死磕】\n"
        f"致 @{expert_name or '专家'}（步骤 {step_key}）：{reason_line}，系统已自动叫停原死磕路径。\n"
        f"最近失败记录：\n{err_block}"
        f"{ev_block}{partial_block}\n\n"
        f"原任务目标：{str(objective or '').strip()[:300]}\n"
        f"请立即调整思路，遵守以下要求继续完成本步：\n" + "\n".join(constraints)
    )


def build_review_fuse_convergence_prompt(
    objective: str,
    step_key: str,
    fuse_reason: str,
    tool_records: list[dict[str, Any]] | None,
    partial_out: str = "",
) -> str:
    """构建独立审计步骤熔断后的零工具收敛提示（强制 JSON 契约且防虚假 PASS）。"""
    evidence_lines = []
    for rec in (tool_records or [])[-16:]:
        if not isinstance(rec, dict):
            continue
        tname = str(rec.get("tool") or "tool")
        st = str(rec.get("status") or "")
        res = str(rec.get("resultPreview") or "")[:240].replace("\n", " ")
        evidence_lines.append(f"- [{st}] {tname}: {res}")
    ev_block = "\n".join(evidence_lines) if evidence_lines else "（暂无完整工具调用摘要）"
    partial_clip = str(partial_out or "").strip()[:1800]
    return (
        f"原任务目标：{objective}\n"
        f"独立审计步骤「{step_key}」因工具连续受阻触发收敛：{fuse_reason}。\n"
        f"已采集的真实工具调用记录：\n{ev_block}\n"
        + (f"\n已生成的审计草稿片段：\n{partial_clip}\n" if partial_clip else "")
        + "\n请勿再调用任何工具。严格基于上文已提供的前序产出与已采集真实证据，输出单个合法 JSON 对象：\n"
        '{"verdict":"PASS或REJECT","findings":["[阻断]/[建议] 具体证据与未核查缺口"],'
        '"limitations":["受工具受阻影响的未核查边界"],"affectedTaskIds":[]}\n'
        "【防放水硬规则】若关键核验因工具受阻未能完成，严禁返回 PASS，必须返回 REJECT 并在 findings/limitations 中如实写明缺口。"
    )


def classify_error_meta(
    raw_error: str,
    *,
    step_key: str = "",
    expert_id: str = "",
    expert_name: str = "",
    harness: str = "",
    fuse_detail: dict[str, Any] | None = None,
    kept_steps: int = 0,
    pivot_attempted: bool = False,
) -> dict[str, Any]:
    """将底层技术异常映射为操作员可读的结构化诊断元数据（隐藏内部会话编号等噪音）。"""
    raw = str(raw_error or "").strip()
    low = raw.lower()
    fd = fuse_detail if isinstance(fuse_detail, dict) else {}
    rec_errs = fd.get("recentErrors") if isinstance(fd.get("recentErrors"), list) else []
    last_rec = rec_errs[-1] if rec_errs else {}
    last_tool = str(last_rec.get("tool") or "").strip()[:80]
    last_err_line = str(last_rec.get("error") or "").splitlines()[0].strip()[:140] if last_rec.get("error") else ""

    code = str(fd.get("code") or "").strip()
    if not code:
        if "工具连续失败" in raw or "consec_tool_errors" in low:
            code = "consec_tool_errors"
        elif "工具累计失败" in raw:
            code = "total_tool_errors"
        elif "周期性振荡" in raw or "重复相同调用" in raw:
            code = "oscillation"
        elif "纯思考" in raw or "无有效工具或正文产出" in raw:
            code = "no_progress"
        elif "单步耗时" in raw or "timeout" in low or "超时" in raw:
            code = "step_timeout"
        elif "empty output" in low or "未返回有效输出" in raw:
            code = "cli_empty_output"
        elif "auth" in low or "授权" in raw or "not logged in" in low or "401" in low or "unauthorized" in low:
            code = "auth_required"
        elif "超出已批准权限" in raw or "permission" in low:
            code = "permission_denied"
        elif "预算" in raw or "长度上限" in raw or "max_tokens" in low or ("token" in low and any(k in low for k in ("budget", "limit", "exceed", "overflow", "context"))):
            code = "context_budget"
        elif "绑定项目文件夹已不可用" in raw:
            code = "workspace_unavailable"
        else:
            code = "execution_error"

    who = expert_name or expert_id or "当前专家"
    title_map = {
        "consec_tool_errors": "工具连续执行受阻",
        "total_tool_errors": "工具累计失败过多",
        "oscillation": "检测到重复无效调用",
        "no_progress": "长时间思考无有效推进",
        "step_timeout": "当前步骤执行超时",
        "cli_empty_output": "专家未返回有效正文",
        "permission_denied": "操作超出已批准权限",
        "context_budget": "上下文或输出预算受限",
        "auth_required": "模型或客户端需要重新授权",
        "workspace_unavailable": "绑定项目目录不可用",
        "execution_error": "当前步骤执行异常中断",
    }
    title = title_map.get(code, "执行异常中断")

    if code == "consec_tool_errors":
        cnt = int(fd.get("consecErrors") or 8)
        tool_hint = f"（最近工具：{last_tool}）" if last_tool else ""
        pivot_hint = "，自动换思路后仍未打通" if pivot_attempted else ""
        summary = f"{who} 连续 {cnt} 次调用工具失败{tool_hint}{pivot_hint}"
    elif code == "oscillation":
        summary = f"{who} 陷入重复调用循环{f'（{last_tool}）' if last_tool else ''}，已中止死磕"
    elif code == "cli_empty_output":
        summary = f"{who} 本轮未返回有效文本输出，可重跑本步或切换专家继续"
    elif code == "permission_denied":
        summary = f"{who} 多次请求超出当前权限范围的操作，已拦截并暂停"
    elif code == "step_timeout":
        summary = f"{who} 执行耗时超出单步时限，已保留前序产出等待继续"
    elif code == "context_budget":
        if "已达到自动智能压缩上限" in raw:
            summary = raw[:180]
        elif "截断" in raw:
            summary = f"{who} 输出达到长度上限被截断，建议压缩上下文或拆分任务后继续"
        else:
            summary = f"{who} 上下文或输出长度达到上限，建议压缩或拆分子任务后继续"
    elif code == "auth_required":
        summary = f"{who} 鉴权失效或需要重新登录授权"
    elif code == "workspace_unavailable":
        summary = "绑定的本地项目目录已不可访问，请检查路径后重试"
    else:
        clean_raw = re.sub(r"（[^）]*会话\s*#\d+[^）]*）", "", raw).strip()
        summary = f"{who} 执行中断：{clean_raw[:100]}" if clean_raw else f"{who} 执行意外中断"

    return {
        "code": code,
        "title": title,
        "summary": summary[:180],
        "stepKey": str(step_key or ""),
        "expertId": str(expert_id or ""),
        "expertName": str(expert_name or ""),
        "harness": str(harness or ""),
        "lastFailedTool": last_tool,
        "lastErrorLine": last_err_line,
        "keptSteps": max(0, int(kept_steps or 0)),
        "pivotAttempted": bool(pivot_attempted),
        "raw": raw[:500],
    }


def build_fuse_convergence_prompt(
    objective: str,
    step_key: str,
    fuse_reason: str,
    tool_records: list[dict[str, Any]] | None,
    partial_out: str = "",
) -> str:
    """构建熔断后的零工具收敛汇总提示，基于已采集真实证据产出诚实可控的阶段结论。"""
    evidence_lines = []
    for rec in (tool_records or [])[-16:]:
        if not isinstance(rec, dict):
            continue
        tname = str(rec.get("tool") or "tool")
        st = str(rec.get("status") or "")
        res = str(rec.get("resultPreview") or "")[:240].replace("\n", " ")
        evidence_lines.append(f"- [{st}] {tname}: {res}")
    ev_block = "\n".join(evidence_lines) if evidence_lines else "（暂无完整工具调用摘要）"
    partial_clip = str(partial_out or "").strip()[:1800]
    return (
        f"原任务目标：{objective}\n"
        f"执行步骤「{step_key}」触发安全熔断：{fuse_reason}。\n"
        f"已采集的真实工具调用证据：\n{ev_block}\n"
        + (f"\n已生成的草稿片段：\n{partial_clip}\n" if partial_clip else "")
        + "\n请勿再调用任何工具。严格基于上述已获得的真实证据，输出简洁、精准的阶段交付结论：\n"
        "1) 已核实的结论与证据等级（A/B/C）；\n"
        "2) 尚未完成或因熔断未能核查的缺口清单；\n"
        "3) 建议用户的最小下一步操作（严禁编造未验证事实）。"
    )


def _step_effort_cap(step_key: str, *, fast_track: bool = False) -> str:
    sk = str(step_key or "").strip().lower()
    if fast_track or sk == "clarify" or sk.startswith(("clarify:", "clarify-consult:", "synthesize", "peer:")):
        return "medium"
    if sk == "review" or sk.startswith("review:") or sk == "direct-review":
        cap = os.environ.get("FLOWOPS_COLLAB_REVIEW_EFFORT_CAP", "medium").strip().lower()
        return cap if cap in _TIER_RANK else "medium"
    cap = os.environ.get("FLOWOPS_COLLAB_TASK_EFFORT_CAP", "high").strip().lower()
    if cap in ("", "none", "off"):
        return ""
    return cap if cap in _TIER_RANK else "high"


def resolve_step_model_and_effort(
    harness: str,
    model: str,
    step_key: str,
    *,
    fast_track: bool = False,
) -> tuple[str, str]:
    """按执行阶段封顶思考档位：只降档不升档，覆盖 ultra/max/xhigh。"""
    hid = str(harness or "").strip().lower()
    mod = str(model or "").strip()
    cap = _step_effort_cap(step_key, fast_track=fast_track)
    if not cap:
        return mod, ""
    cap_rank = _TIER_RANK.get(cap, 3)

    if hid == "agy" and mod:
        m = _AGY_SUFFIX_RE.search(mod)
        if m:
            cur_tier = m.group(1).lower()
            if _TIER_RANK.get(cur_tier, 0) > cap_rank:
                # agy model IDs only carry low/medium/high/xhigh suffixes
                agy_cap = "xhigh" if cap in ("max", "ultra") else cap
                return f"{mod[:m.start()]}-{agy_cap}", ""
            return mod, ""

    if hid == "opencode" and mod and "#" in mod:
        base_m, cur_tier = mod.rsplit("#", 1)
        if _TIER_RANK.get(cur_tier.strip().lower(), 0) > cap_rank:
            return f"{base_m}#{cap}", ""
        return mod, ""

    eff = cli_setup.normalize_effort_for_model(hid, mod, cap)
    return mod, eff


def _norm_tool_signature(signature: str) -> str:
    s = re.sub(r"\s+", " ", str(signature or "").strip().lower())
    return hashlib.sha1(s.encode("utf-8", errors="ignore")).hexdigest()[:16] if len(s) > 80 else s


class DoomLoopDetector:
    """通用死循环检测器：覆盖同参成功重复、A-B/A-B-C 周期振荡、连续失败、累计失败与无进展纯思考。"""

    def __init__(
        self,
        *,
        max_tools: int,
        max_errors: int,
        max_consec_errors: int,
        max_sec: float,
        dup_window: int = 12,
        dup_threshold: int = 5,
        consec_dup_threshold: int = 4,
        max_thought_bursts: int = CLI_MAX_THOUGHT_BURSTS,
        no_progress_sec: float | None = None,
        max_single_thought_chars: int = CLI_MAX_SINGLE_THOUGHT_CHARS,
        max_single_thought_sec: float | None = None,
        max_pivots: int = COLLAB_MAX_PIVOTS,
        started_at: float | None = None,
    ) -> None:
        self.started_at = time.monotonic() if started_at is None else float(started_at)
        self.last_productive_at = self.started_at
        self.max_tools = max(1, int(max_tools))
        self.max_errors = max(1, int(max_errors))
        self.max_consec_errors = max(1, int(max_consec_errors))
        self.max_sec = max(1.0, float(max_sec))
        self.dup_window = max(4, int(dup_window))
        self.dup_threshold = max(2, int(dup_threshold))
        self.consec_dup_threshold = max(2, int(consec_dup_threshold))
        self.max_thought_bursts = max(5, int(max_thought_bursts))
        raw_tc = int(max_single_thought_chars)
        self.max_single_thought_chars = 0 if raw_tc <= 0 else max(2000, raw_tc)
        if max_single_thought_sec is None:
            self.max_single_thought_sec = (
                0.0
                if self.max_single_thought_chars == 0
                else float(max(120, min(900, round(self.max_single_thought_chars / 140.0))))
            )
        else:
            raw_ts = float(max_single_thought_sec)
            self.max_single_thought_sec = 0.0 if raw_ts <= 0 else max(20.0, raw_ts)
        if no_progress_sec is None:
            self.no_progress_sec = max(
                CLI_NO_PROGRESS_SEC,
                (self.max_single_thought_sec + 30.0) if self.max_single_thought_sec > 0 else 600.0,
            )
        else:
            self.no_progress_sec = max(15.0, float(no_progress_sec))
        self.max_pivots = max(0, int(max_pivots))

        self.call_count = 0
        self.error_count = 0
        self.consec_errors = 0
        self.pivot_count = 0
        self.thought_bursts_since_progress = 0
        # 双检测轴：_recent_ok_sigs 只记录非失败调用以拦截成功死循环/A-B 振荡；
        # 连续失败（含同命令重复失败）归口 consec_errors，确保达到 8 次才触发策略转向而非第 3/4 次误杀。
        self._recent_ok_sigs: deque[str] = deque(maxlen=self.dup_window)
        self.recent_sigs = self._recent_ok_sigs  # 向后兼容旧属性名
        self.recent_errors: deque[dict[str, Any]] = deque(maxlen=12)
        self._sig_error_counts: dict[str, int] = {}
        self._tool_states: dict[str, str] = {}
        self._thought_lens: dict[str, int] = {}
        self._thought_started_at: dict[str, float] = {}
        self._overthinking_reason: str = ""

    def record_call(
        self,
        call_key: str,
        state: str,
        *,
        signature: str = "",
        tool_name: str = "",
        error_preview: str = "",
        now: float | None = None,
    ) -> None:
        tk = str(call_key or "")
        st = str(state or "").strip().lower()
        cur = time.monotonic() if now is None else float(now)
        prev = self._tool_states.get(tk)

        # 被系统主动中止或取消的工具绝不计入失败，防止虚高失败数与触发误熔断
        if st in ("aborted", "cancelled"):
            self._tool_states[tk] = st
            return

        is_new_attempt = (prev is None) or (st == "running" and prev in ("complete", "error", "denied"))
        sig = _norm_tool_signature(signature or tk)
        if is_new_attempt:
            self.call_count += 1
            self._tool_states[tk] = st
        else:
            if prev == st:
                return
            self._tool_states[tk] = st

        if st == "error":
            self.error_count += 1
            self.consec_errors += 1
            self._sig_error_counts[sig] = self._sig_error_counts.get(sig, 0) + 1
            self.recent_errors.append({
                "tool": str(tool_name or tk)[:120],
                "signature": sig,
                "error": str(error_preview or "")[:240],
                "at": cur,
            })
        elif st == "denied":
            self.recent_errors.append({
                "tool": str(tool_name or tk)[:120],
                "signature": sig,
                "error": str(error_preview or "权限拦截")[:240],
                "denied": True,
                "at": cur,
            })
        elif st == "complete":
            self.consec_errors = 0
            self.thought_bursts_since_progress = 0
            self.last_productive_at = cur
            self._recent_ok_sigs.append(sig)

    def record_thought(self, thought_key: str, text_len: int, *, now: float | None = None) -> None:
        tk = str(thought_key or "")
        cur = time.monotonic() if now is None else float(now)
        cur_len = max(0, int(text_len or 0))
        prev_len = self._thought_lens.get(tk)
        if prev_len is None or cur_len < prev_len:
            self.thought_bursts_since_progress += 1
            self._thought_started_at[tk] = cur
        self._thought_lens[tk] = cur_len
        if self.max_single_thought_chars > 0 and cur_len >= self.max_single_thought_chars and not self._overthinking_reason:
            self._overthinking_reason = f"单段纯思考超过 {self.max_single_thought_chars} 字未产生行动或结论"
        elif self.max_single_thought_sec > 0 and (cur - self._thought_started_at.get(tk, cur)) >= self.max_single_thought_sec and cur_len >= 400 and not self._overthinking_reason:
            self._overthinking_reason = f"单段纯思考持续 {int(cur - self._thought_started_at.get(tk, cur))}s 无工具或正文推进"

    def record_productive_text(self, now: float | None = None) -> None:
        self.thought_bursts_since_progress = 0
        self._overthinking_reason = ""
        self.last_productive_at = time.monotonic() if now is None else float(now)

    def should_soft_nudge(self, signature: str = "") -> str:
        """在连续失败尚未触及 8 次硬上限前，给予轻量换思路提示（不中止当前轮次）。"""
        sig = _norm_tool_signature(signature) if signature else ""
        sig_errs = self._sig_error_counts.get(sig, 0) if sig else 0
        if sig_errs >= 2:
            return (
                f"[系统提示] 相同参数工具已连续失败 {sig_errs} 次，请勿原地重复相同调用，"
                "请立即更换参数、切换工具族或改用跨平台 python -c 命令。"
            )
        if self.consec_errors == max(3, self.max_consec_errors // 2):
            return (
                f"[系统提示] 已连续 {self.consec_errors} 次工具调用失败（上限 {self.max_consec_errors} 次），"
                "请勿死磕同一路径，建议切换替代工具或基于已有证据分析。"
            )
        return ""

    def can_pivot(self, detail: dict[str, Any] | None = None) -> bool:
        if self.pivot_count >= self.max_pivots:
            return False
        if not detail:
            return True
        return str(detail.get("code") or "") in (
            "consec_tool_errors", "readonly_denied", "overthinking", "thought_thrash", "no_progress"
        )

    def reset_for_pivot(self, now: float | None = None) -> None:
        cur = time.monotonic() if now is None else float(now)
        self.pivot_count += 1
        self.consec_errors = 0
        self.thought_bursts_since_progress = 0
        self._overthinking_reason = ""
        self._recent_ok_sigs.clear()
        self._sig_error_counts.clear()
        self.last_productive_at = cur
        # 转向后保留至少一轮完整连续尝试的累计失败余量，避免立刻撞 total_tool_errors 二次熔断
        self.max_errors = max(self.max_errors, self.error_count + self.max_consec_errors)

    def _detect_oscillation(self) -> str:
        seq = list(self._recent_ok_sigs)
        n = len(seq)
        # Check consecutive identical calls (skip bare truncated header prefixes without concrete args)
        if n >= self.consec_dup_threshold:
            tail_c = seq[-self.consec_dup_threshold :]
            if len(set(tail_c)) == 1:
                sample = tail_c[0]
                if not sample.endswith(('python -c "', "python -c '", "python -c")):
                    return f"连续 {self.consec_dup_threshold} 次重复相同调用"
        # Check sliding window duplicate dominance
        if self._recent_ok_sigs:
            counts: dict[str, int] = {}
            for s in self._recent_ok_sigs:
                counts[s] = counts.get(s, 0) + 1
            top = max(counts.values())
            if top >= self.dup_threshold:
                return f"最近 {len(self._recent_ok_sigs)} 次调用内同一操作重复 {top} 次"
        # Check 2-step (A-B) or 3-step (A-B-C) periodic oscillation (3 full cycles)
        for period in (2, 3):
            need = period * 3
            if n >= need:
                tail = seq[-need:]
                pat = tail[:period]
                if len(set(pat)) > 1 and tail == pat * 3:
                    return f"检测到 {period} 步周期性振荡循环（连续 3 个周期无新进展）"
        return ""

    def check_detail(self, now: float | None = None) -> dict[str, Any] | None:
        cur = time.monotonic() if now is None else float(now)
        hits: list[tuple[str, str]] = []
        if self.call_count >= self.max_tools:
            hits.append(("tool_call_limit", f"{STEP_FUSE_MARKER}（工具调用次数 {self.call_count} 达到上限 {self.max_tools}）"))
        if self.consec_errors >= self.max_consec_errors:
            hits.append(("consec_tool_errors", f"{STEP_FUSE_MARKER}（工具连续失败 {self.consec_errors} 次，已达到上限 {self.max_consec_errors}）"))
        if self.error_count >= self.max_errors:
            hits.append(("total_tool_errors", f"{STEP_FUSE_MARKER}（工具累计失败 {self.error_count} 次，已达到上限 {self.max_errors}）"))
        osc = self._detect_oscillation()
        if osc:
            hits.append(("oscillation", f"{STEP_FUSE_MARKER}（{osc}）"))
        if self._overthinking_reason:
            hits.append(("overthinking", f"{STEP_FUSE_MARKER}（{self._overthinking_reason}）"))
        if self.thought_bursts_since_progress >= self.max_thought_bursts:
            hits.append(("thought_thrash", f"{STEP_FUSE_MARKER}（连续 {self.thought_bursts_since_progress} 次纯思考无有效工具/正文推进）"))
        if self.thought_bursts_since_progress > 0 and (cur - self.last_productive_at) >= self.no_progress_sec:
            hits.append(("no_progress", f"{STEP_FUSE_MARKER}（连续 {int(cur - self.last_productive_at)}s 无有效工具或正文产出）"))
        elapsed = cur - self.started_at
        if elapsed >= self.max_sec:
            hits.append(("step_timeout", f"{STEP_FUSE_MARKER}（单步耗时 {int(elapsed)}s 超过上限 {int(self.max_sec)}s）"))
        if not hits:
            return None
        code, reason = hits[0]
        return {
            "code": code,
            "reason": reason,
            "allReasons": [r for _, r in hits],
            "consecErrors": self.consec_errors,
            "maxConsecErrors": self.max_consec_errors,
            "errorCount": self.error_count,
            "maxErrors": self.max_errors,
            "recentErrors": list(self.recent_errors),
            "pivotable": self.pivot_count < self.max_pivots and code in ("consec_tool_errors",),
        }

    def check(self, now: float | None = None) -> str | None:
        det = self.check_detail(now=now)
        return str(det["reason"]) if det else None


def _step_defaults(step_key: str) -> tuple[int, float]:
    sk = str(step_key or "").strip().lower()
    if sk == "clarify" or sk.startswith(("clarify:", "clarify-consult:", "synthesize", "peer:")):
        return CLI_MAX_TOOLS_COORD, CLI_STEP_SEC_COORD
    if sk == "review" or sk.startswith("review:") or sk == "direct-review":
        return CLI_MAX_TOOLS_REVIEW, CLI_STEP_SEC_REVIEW
    return CLI_MAX_TOOLS_TASK, CLI_STEP_SEC_TASK


class CliStepGuard(DoomLoopDetector):
    """CLI 单步安全熔断器（兼容既有接口并叠加 5 维死循环检测）。"""

    def __init__(
        self,
        step_key: str,
        *,
        started_at: float | None = None,
        max_tools: int | None = None,
        max_errors: int | None = None,
        max_consec_errors: int | None = None,
        max_sec: float | None = None,
        **kwargs: Any,
    ) -> None:
        def_tools, def_sec = _step_defaults(step_key)
        self.step_key = str(step_key or "")
        if max_sec is None:
            if kwargs.get("max_single_thought_sec") is not None:
                eff_ts = float(kwargs["max_single_thought_sec"])
            else:
                raw_tc = int(kwargs.get("max_single_thought_chars", CLI_MAX_SINGLE_THOUGHT_CHARS))
                eff_ts = 0.0 if raw_tc <= 0 else float(max(120, min(900, round(max(2000, raw_tc) / 140.0))))
            eff_step_sec = max(def_sec, eff_ts + 60.0) if eff_ts > 0 else def_sec
        else:
            eff_step_sec = max_sec
        super().__init__(
            max_tools=def_tools if max_tools is None else max_tools,
            max_errors=CLI_MAX_TOOL_ERRORS if max_errors is None else max_errors,
            max_consec_errors=CLI_MAX_CONSEC_TOOL_ERRORS if max_consec_errors is None else max_consec_errors,
            max_sec=eff_step_sec,
            started_at=started_at,
            **kwargs,
        )

    def observe_tool(
        self,
        tool_key: str,
        state: str,
        *,
        signature: str = "",
        tool_name: str = "",
        error_preview: str = "",
        now: float | None = None,
    ) -> None:
        self.record_call(
            tool_key,
            state,
            signature=signature,
            tool_name=tool_name,
            error_preview=error_preview,
            now=now,
        )

    def observe_thought(self, thought_key: str, text_len: int, *, now: float | None = None) -> None:
        self.record_thought(thought_key, text_len, now=now)


class ApiLoopGuard(DoomLoopDetector):
    """API ReAct 工具循环专用死循环保护器。"""

    def __init__(
        self,
        *,
        max_tools: int = 64,
        max_errors: int = 18,
        max_consec_errors: int | None = None,
        max_sec: float = 480.0,
    ) -> None:
        super().__init__(
            max_tools=max_tools,
            max_errors=max_errors,
            max_consec_errors=CLI_MAX_CONSEC_TOOL_ERRORS if max_consec_errors is None else max_consec_errors,
            max_sec=max_sec,
            dup_window=12,
            dup_threshold=4,
            consec_dup_threshold=3,
        )


def converge_fused_cli_step(
    service: Any,
    run: dict[str, Any],
    step_key: str,
    fuse_reason: str,
    partial_out: str,
    stop: Any,
    stream_fn: Any,
) -> str:
    """当 CLI 单步触发熔断且部分输出不足以直接交付时，调零工具 API 基于已采集证据收敛结论。"""
    oai_store = getattr(getattr(service.board, "runner", None), "openai_store", None)
    if oai_store is None or not hasattr(oai_store, "list_providers"):
        return ""
    lead_exp = (run.get("team") or {}).get((run.get("room") or {}).get("leadId") or "") or {}
    team_api = [
        exp for exp in (run.get("team") or {}).values()
        if isinstance(exp, dict) and exp.get("backend") == "api" and exp.get("providerId")
    ]
    cand_exp = lead_exp if (lead_exp.get("backend") == "api" and lead_exp.get("providerId")) else (team_api[0] if team_api else None)
    if not cand_exp:
        return ""
    prov = oai_store.get_provider(str(cand_exp["providerId"]), purpose="chat", include_secret=True)
    if not isinstance(prov, dict) or not prov.get("baseUrl"):
        return ""
    live_st = getattr(service, "live_state", None)
    if live_st and hasattr(live_st, "get_run_tool_calls"):
        raw_tcs = live_st.get_run_tool_calls(run["id"])
    elif live_st and hasattr(live_st, "get_tool_calls"):
        raw_tcs = live_st.get_tool_calls(run["id"])
    else:
        raw_tcs = run.get("toolCalls") or []
    t_recs = [tc for tc in raw_tcs if isinstance(tc, dict) and tc.get("step") == step_key]
    sk_str = str(step_key or "")
    is_json_review = sk_str == "review" or sk_str.startswith("review:")
    obj_str = str(run.get("objective") or "")
    prompt = (
        build_review_fuse_convergence_prompt(obj_str, step_key, fuse_reason, t_recs, partial_out)
        if is_json_review
        else build_fuse_convergence_prompt(obj_str, step_key, fuse_reason, t_recs, partial_out)
    )
    try:
        res = stream_fn(
            dict(prov),
            [{"role": "system", "content": "你是严谨的证据收敛助手，严禁编造事实。"}, {"role": "user", "content": prompt}],
            max_tokens=2048,
            timeout_sec=45,
            cancel_event=stop,
        )
        if str((res or {}).get("stopReason") or "").lower() == "length":
            return ""
        txt = str((res or {}).get("text") or (res or {}).get("content") or "").strip()
        if len(txt) < 40:
            return ""
        if is_json_review:
            import json as _json
            from .collaboration import json_object as _json_obj
            try:
                parsed = _json_obj(txt)
            except Exception:
                return ""
            if not isinstance(parsed, dict) or parsed.get("verdict") not in ("PASS", "REJECT"):
                return ""
            ok_tools = sum(1 for tc in t_recs if str(tc.get("status") or "") == "complete")
            if ok_tools == 0 and classify_task_intent(obj_str) in ("strategy_eval", "data_audit", "engineering"):
                parsed["verdict"] = "REJECT"
                lims = list(parsed.get("limitations") or []) if isinstance(parsed.get("limitations"), list) else []
                lims.append("[工具受限] 独立审计阶段因工具连续受阻已零工具收敛，未完成实机核验项严禁自动放行")
                parsed["limitations"] = lims
            txt = _json.dumps(parsed, ensure_ascii=False)
        run.setdefault("fusedSteps", []).append({"step": step_key, "reason": fuse_reason, "converged": True})
        return txt
    except Exception:
        return ""


def run_quant_pre_gate(service: Any, run: dict[str, Any]) -> dict[str, Any] | None:
    """Deterministic machine audit of quant code/metrics before independent review."""
    if not should_run_quant_pre_gate(run):
        return None
    combined = "\n\n".join(str(v or "") for v in (run.get("results") or {}).values())
    if not combined.strip():
        return None
    try:
        from . import research_guardrails
        report = research_guardrails.audit_quant_submission(combined)
    except Exception as exc:
        report = {
            "quantDetected": True,
            "passed": False,
            "auditError": str(exc),
            "blockers": [{"rule": "audit_error", "detail": f"量化门禁预审执行异常: {exc}"}],
            "warnings": [],
        }
    if not report.get("quantDetected"):
        return None
    run["quantPreGate"] = report
    summary = (
        f"[确定性量化门禁预审] {'PASS' if report.get('passed') else 'BLOCK'} · "
        f"阻断 {len(report.get('blockers') or [])} 项 · 告警 {len(report.get('warnings') or [])} 项"
    )
    if report.get("blockers"):
        summary += "\n阻断原因：" + "；".join(str(b.get("detail") or b.get("rule")) for b in report["blockers"][:4])
    service.store.message(run["roomId"], "system", summary, runId=run["id"], step="quant-gate", quantGate=report)
    service._publish_collab_delta(run["roomId"], run["id"], step="quant-gate", kind="message", status="complete")
    return report


def extract_cli_assistant_text(msgs: list[dict[str, Any]]) -> str:
    """白名单提取助手最终正文并按 msg_key/id 保留最长版本，排除 thought/reasoning/tool 噪音。"""
    keyed: dict[str, tuple[int, str]] = {}
    order: list[str] = []
    seen_hashes: set[str] = set()
    for idx, m in enumerate(msgs or ()):
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "").lower()
        kind = str(m.get("kind") or "").lower()
        if (role == "assistant" or kind == "assistant") and kind in ("", "assistant", "message", "text", "final", "output", "response", "markdown", "answer"):
            txt = str(m.get("text") or m.get("content") or "")
            cleaned = txt.strip()
            if not cleaned:
                continue
            mkey = str(m.get("msg_key") or m.get("messageKey") or m.get("id") or "")
            if mkey:
                prev = keyed.get(mkey)
                if prev is None:
                    order.append(mkey)
                    keyed[mkey] = (len(cleaned), txt)
                elif len(cleaned) >= prev[0]:
                    keyed[mkey] = (len(cleaned), txt)
            else:
                h = hashlib.sha1(cleaned.encode("utf-8", errors="ignore")).hexdigest()
                if h not in seen_hashes:
                    seen_hashes.add(h)
                    anon_k = f"__anon_{idx}"
                    order.append(anon_k)
                    keyed[anon_k] = (len(cleaned), txt)
    return "\n".join(keyed[k][1] for k in order)
