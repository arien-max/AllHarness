"""Cognitive topology for autonomous scientific research:
1. Adversarial Red-Team Falsification (Skeptic / Bear stress testing).
2. Elo Tournament Evolution (pairwise blind comparison + Pareto filtering).
3. Dead-End Registry & Cross-Epoch Meta-Reviewer (distilling laws into KB).
"""
from __future__ import annotations

import json
import math
from typing import Any, Callable

from .research_guardrails import compute_pareto_front
from .research_store import ResearchStore

DEFAULT_ELO = 1200.0
ELO_K_FACTOR = 32.0


def compute_elo_update(rating_a: float, rating_b: float, score_a: float, k: float = ELO_K_FACTOR) -> tuple[float, float, float]:
    """Standard Elo update. score_a in {1.0 (A wins), 0.5 (draw), 0.0 (B wins)}.

    Returns (new_a, new_b, delta_a).
    """
    exp_a = 1.0 / (1.0 + math.pow(10.0, (rating_b - rating_a) / 400.0))
    delta = round(k * (float(score_a) - exp_a), 2)
    return round(rating_a + delta, 2), round(rating_b - delta, 2), delta


def _quantitative_composite_score(node: dict[str, Any]) -> float:
    """Deterministic fallback composite score prioritizing fillableNetExpectancy & DSR."""
    m = node.get("metrics") or {}
    raw_sr = m.get("valSharpe") if m.get("valSharpe") is not None else m.get("sharpe")
    sr = float(raw_sr if raw_sr is not None else 0.0)
    raw_dd = m.get("maxDrawdown") if m.get("maxDrawdown") is not None else m.get("maxDD")
    dd = abs(float(raw_dd if raw_dd is not None else 0.25))
    if dd > 1.0:
        dd /= 100.0
    dsr = float(m.get("dsr") if m.get("dsr") is not None else 0.5)
    raw_to = m.get("dailyTurnover") if m.get("dailyTurnover") is not None else m.get("turnover")
    to = float(raw_to if raw_to is not None else 0.2)
    fill_rate = float(m.get("fillRate", m.get("fill_rate", 1.0)) if m.get("fillRate", m.get("fill_rate")) is not None else 1.0)
    fill_rate = max(0.0, min(1.0, fill_rate))
    raw_exp = m.get("fillableNetExpectancy", m.get("netExpectancy", m.get("net_pct")))
    exp_val = (float(raw_exp) * (fill_rate if "fillableNetExpectancy" not in m else 1.0)) if raw_exp is not None else None
    exp_bps = (exp_val * 10000.0) if exp_val is not None else 0.0
    penalty = 0.0
    if exp_val is not None and exp_val <= 0.0:
        penalty -= 5.0
    sig_days = m.get("signalDays", m.get("signal_days"))
    if sig_days is not None and int(sig_days) < 30:
        penalty -= 4.0
    exp_score = max(-3.0, min(6.0, exp_bps / 15.0)) * 2.0
    return round(exp_score + sr * 0.8 + dsr * 1.5 - dd * 3.0 - to * 0.5 + penalty, 4)


def build_red_team_prompt(session: dict[str, Any], node: dict[str, Any], artifact_cards: str = "") -> str:
    """Construct an adversarial falsification prompt for the Red-Team Skeptic role."""
    return (
        "你是独立「红军证伪专家（Red-Team Skeptic）」。你的唯一目标是用严谨的科学方法尝试**推翻**以下研究假说与实验结果，"
        "严禁礼貌吹捧或模糊放行。\n"
        f"课题目标：{session.get('objective') or ''}\n"
        f"待证伪假说：{node.get('title')} — {node.get('hypothesis')}\n"
        f"声称机制：{node.get('mechanism') or '未说明'}\n"
        f"当前实测指标：{json.dumps(node.get('metrics') or {}, ensure_ascii=False)}\n"
        + (f"\n{artifact_cards}\n" if artifact_cards else "")
        + "\n请重点审查：1) 前视偏差/幸存者偏差/样本切分泄漏；2) 双倍滑点与流动性约束下是否崩溃；"
        "3) 单一极端行情驱动（regime collapse）；4) 多重检验过拟合风险。\n"
        '仅返回严格 JSON：{"verdict":"SURVIVED|WEAKENED|FALSIFIED","severity":"low|medium|critical",'
        '"attacks":["具体反例或漏洞"],"stressTests":["建议执行的压力测试"],"deadEndReason":"若FALSIFIED请写明证伪根因"}'
    )


def apply_red_team_verdict(
    store: ResearchStore,
    session_id: str,
    node_id: str,
    epoch: int,
    report: dict[str, Any],
) -> dict[str, Any]:
    """Persist Red-Team falsification critique and update node status / Dead-End Registry."""
    node = store.get_node(node_id)
    if not node:
        raise ValueError(f"假说节点不存在: {node_id}")
    verdict = str(report.get("verdict") or "WEAKENED").strip().upper()
    if verdict not in ("SURVIVED", "WEAKENED", "FALSIFIED"):
        verdict = "WEAKENED"
    attacks = [str(x).strip()[:300] for x in (report.get("attacks") or []) if str(x or "").strip()][:8]
    stress_tests = [str(x).strip()[:300] for x in (report.get("stressTests") or []) if str(x or "").strip()][:6]
    reason = str(report.get("deadEndReason") or (attacks[0] if attacks else "红军证伪未通过")).strip()[:500]

    elo = float(node.get("eloScore") or DEFAULT_ELO)
    elo_delta = 0.0
    updates: dict[str, Any] = {}
    if verdict == "FALSIFIED":
        elo_delta = -40.0
        updates = {"status": "falsified", "deadEndReason": reason, "eloScore": round(elo + elo_delta, 2)}
    elif verdict == "SURVIVED":
        elo_delta = 18.0
        updates = {"eloScore": round(elo + elo_delta, 2)}
        if node.get("status") == "proposed":
            updates["status"] = "debated"
    else:
        elo_delta = -10.0
        updates = {"eloScore": round(elo + elo_delta, 2)}

    updated_node = store.update_node(node_id, **updates) or node
    debate = store.record_debate({
        "sessionId": session_id,
        "epoch": epoch,
        "kind": "red_team",
        "nodeAId": node_id,
        "winnerId": node_id if verdict == "SURVIVED" else "",
        "eloDelta": elo_delta,
        "critique": {
            "verdict": verdict,
            "severity": str(report.get("severity") or "medium"),
            "attacks": attacks,
            "stressTests": stress_tests,
            "deadEndReason": reason if verdict == "FALSIFIED" else "",
        },
    })
    return {"node": updated_node, "debate": debate, "verdict": verdict}


def run_tournament_round(
    store: ResearchStore,
    session_id: str,
    epoch: int,
    *,
    judge_fn: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run pairwise Elo tournament + Pareto front ranking across active verified nodes."""
    all_nodes = store.list_nodes(session_id, limit=300)
    pareto_ids = set(compute_pareto_front(all_nodes))
    for n in all_nodes:
        rank = 1 if n["id"] in pareto_ids else 0
        if int(n.get("paretoRank") or 0) != rank:
            store.update_node(n["id"], paretoRank=rank)

    contenders = [
        n for n in all_nodes
        if n["status"] in ("verified", "oos_verified")
        and n.get("metrics")
        and not (n.get("metrics") or {}).get("_simulation")
    ]
    contenders.sort(key=lambda x: (1 if x["id"] in pareto_ids else 0, float(x.get("eloScore") or DEFAULT_ELO)), reverse=True)
    # Cap pairwise matches per epoch to top 6 contenders (max 15 pairs -> keep top 6 pairings)
    top = contenders[:6]
    matches: list[dict[str, Any]] = []
    ratings = {n["id"]: float(n.get("eloScore") or DEFAULT_ELO) for n in top}

    for i in range(len(top)):
        for j in range(i + 1, min(len(top), i + 3)):
            na, nb = top[i], top[j]
            if judge_fn is not None:
                verdict = judge_fn(na, nb) or {}
                winner = str(verdict.get("winner") or "").upper()
                rationale = str(verdict.get("rationale") or "")[:500]
                score_a = 1.0 if winner == "A" else (0.0 if winner == "B" else 0.5)
            else:
                sa = _quantitative_composite_score(na)
                sb = _quantitative_composite_score(nb)
                if abs(sa - sb) < 0.05:
                    score_a = 0.5
                    winner = "DRAW"
                elif sa > sb:
                    score_a = 1.0
                    winner = "A"
                else:
                    score_a = 0.0
                    winner = "B"
                rationale = f"帕累托与量化综合得分比对: A({sa}) vs B({sb})"

            new_a, new_b, delta = compute_elo_update(ratings[na["id"]], ratings[nb["id"]], score_a)
            ratings[na["id"]] = new_a
            ratings[nb["id"]] = new_b
            winner_id = na["id"] if score_a == 1.0 else (nb["id"] if score_a == 0.0 else "")
            deb = store.record_debate({
                "sessionId": session_id,
                "epoch": epoch,
                "kind": "tournament",
                "nodeAId": na["id"],
                "nodeBId": nb["id"],
                "winnerId": winner_id,
                "eloDelta": delta,
                "critique": {"winner": winner, "rationale": rationale},
            })
            matches.append(deb)

    for nid, rating in ratings.items():
        store.update_node(nid, eloScore=rating)

    ranked = sorted(
        [store.get_node(n["id"]) for n in top if store.get_node(n["id"])],
        key=lambda x: (1 if x["id"] in pareto_ids else 0, float(x.get("eloScore") or DEFAULT_ELO)),
        reverse=True,
    )
    best_id = ranked[0]["id"] if ranked else ""
    if best_id:
        store.update_session(session_id, bestNodeId=best_id)

    return {
        "paretoIds": list(pareto_ids),
        "matchesCount": len(matches),
        "matches": matches,
        "leaderboard": ranked[:6],
        "bestNodeId": best_id,
    }


def synthesize_meta_review(
    store: ResearchStore,
    session_id: str,
    epoch: int,
    *,
    llm_meta_fn: Callable[[str], str] | None = None,
    board: Any = None,
) -> dict[str, Any]:
    """Cross-epoch Meta-Reviewer: distill verified laws + dead-end warnings into session & KB."""
    session = store.get_session(session_id)
    if not session:
        raise ValueError(f"研究课题不存在: {session_id}")
    nodes = store.list_nodes(session_id, limit=300)
    verified = [n for n in nodes if n["status"] in ("verified", "oos_verified")]
    dead_ends = [n for n in nodes if n["status"] in ("falsified", "pruned")]

    verified.sort(key=lambda x: float(x.get("eloScore") or DEFAULT_ELO), reverse=True)
    lines = [f"## 元反思纪要 (Epoch {epoch} · 累计实验 {session.get('totalAttempts', 0)} 次)"]
    if verified:
        lines.append("### 有效规律与帕累托前沿")
        for n in verified[:5]:
            m = n.get("metrics") or {}
            net_exp = m.get("fillableNetExpectancy", m.get("netExpectancy", m.get("net_pct", "-")))
            sig_days = m.get("signalDays", m.get("signal_days", "-"))
            lines.append(
                f"- [{n['title']}] Elo={n['eloScore']} NetExp={net_exp} SignalDays={sig_days} ValSharpe={m.get('valSharpe', m.get('sharpe', '-'))} "
                f"DSR={m.get('dsr', '-')} MaxDD={m.get('maxDrawdown', '-')} | 机制: {n.get('mechanism', '')[:120]}"
            )
    if dead_ends:
        lines.append("### 已证伪死胡同（禁止重复试错）")
        for n in dead_ends[:8]:
            lines.append(f"- [{n['title']}] 根因: {n.get('deadEndReason') or n['status']}")

    structural_summary = "\n".join(lines)
    summary_text = structural_summary
    if llm_meta_fn is not None:
        try:
            refined = str(llm_meta_fn(structural_summary) or "").strip()
            if refined:
                summary_text = refined[:3800]
        except Exception:
            pass

    store.update_session(session_id, metaSummary=summary_text)
    deb = store.record_debate({
        "sessionId": session_id,
        "epoch": epoch,
        "kind": "meta_review",
        "critique": {
            "verifiedCount": len(verified),
            "deadEndCount": len(dead_ends),
            "summary": summary_text[:1500],
        },
    })

    # Optional safe KB wiki ingestion
    kb_ingested = False
    if board is not None and verified:
        try:
            from . import kb_curator
            if hasattr(kb_curator, "ingest_note"):
                kb_curator.ingest_note(
                    board,
                    project=session.get("projectKey") or "_global",
                    title=f"自主科研元反思: {session.get('title')}",
                    content=summary_text,
                    tags=["autonomous-research", "meta-review"],
                )
                kb_ingested = True
        except Exception:
            pass

    return {"summary": summary_text, "debate": deb, "kbIngested": kb_ingested}
