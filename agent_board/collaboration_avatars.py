"""多Agent协作专家与机器人内置形象库、智能匹配引擎与 Token 限额常量。"""
from __future__ import annotations

import hashlib
import json

DEFAULT_MAX_OUTPUT_TOKENS = 50000
MIN_MAX_OUTPUT_TOKENS = 256
MAX_MAX_OUTPUT_TOKENS = 50000

DEFAULT_MAX_TOTAL_TOKENS = 524288
MIN_MAX_TOTAL_TOKENS = 16384
MAX_MAX_TOTAL_TOKENS = 2097152

AVATAR_CATALOG: list[dict] = [
    {
        "id": "supernova-core",
        "category": "expert",
        "labelZh": "超新星主理人",
        "labelEn": "Supernova Core",
        "accent": "#A855F7",
        "roles": ["lead"],
        "backends": ["api", "cli", "harness"],
        "keywords": [
            "supernova", "超新星", "默认主理人", "上帝视角", "超级助手", "主理人", "自进化",
        ],
    },
    {
        "id": "quant-auditor",
        "category": "expert",
        "labelZh": "量化审计官",
        "labelEn": "Quant Auditor",
        "accent": "#F59E0B",
        "roles": ["reviewer", "worker"],
        "backends": ["api"],
        "keywords": [
            "量化", "回测", "过拟合", "未来函数", "数据泄漏", "样本外", "purged",
            "embargo", "dsr", "夏普", "滑点", "涨跌停", "净期望", "风控", "审计", "quant", "backtest",
        ],
    },
    {
        "id": "quant-strategist",
        "category": "expert",
        "labelZh": "量化策略师",
        "labelEn": "Quant Strategist",
        "accent": "#0EA5E9",
        "roles": ["worker", "lead"],
        "backends": ["api"],
        "keywords": [
            "策略", "因子", "选股", "alpha", "投研", "交易", "资金流", "板块", "信号",
            "波动率", "股票", "金融", "行情", "仓位", "portfolio", "factor", "trading",
        ],
    },
    {
        "id": "architect-lead",
        "category": "expert",
        "labelZh": "架构主理人",
        "labelEn": "Lead Architect",
        "accent": "#3B82F6",
        "roles": ["lead"],
        "backends": ["api", "cli", "harness"],
        "keywords": [
            "主理人", "群主", "架构", "统筹", "编排", "拆解", "技术总监", "规划", "协调",
            "lead", "architect", "orchestrat", "planner", "coordinator", "dag", "方案",
        ],
    },
    {
        "id": "fullstack-engineer",
        "category": "expert",
        "labelZh": "全栈工程师",
        "labelEn": "Full-Stack Engineer",
        "accent": "#8B5CF6",
        "roles": ["worker"],
        "backends": ["api", "cli", "harness"],
        "keywords": [
            "全栈", "代码", "开发", "工程", "后端", "前端", "java", "spring", "vue", "react",
            "python", "typescript", "sql", "接口", "api", "重构", "执行专家", "code", "fullstack", "engineer",
        ],
    },
    {
        "id": "security-guardian",
        "category": "expert",
        "labelZh": "安全审计盾",
        "labelEn": "Security Guardian",
        "accent": "#EA580C",
        "roles": ["reviewer"],
        "backends": ["api", "cli", "harness"],
        "keywords": [
            "安全", "漏洞", "渗透", "权限", "合规", "审查", "独立审计", "拦截", "鉴权",
            "xss", "csrf", "注入", "security", "audit", "reviewer", "guardian", "compliance",
        ],
    },
    {
        "id": "data-scientist",
        "category": "expert",
        "labelZh": "数据科学家",
        "labelEn": "Data Scientist",
        "accent": "#14B8A6",
        "roles": ["worker"],
        "backends": ["api"],
        "keywords": [
            "数据", "算法", "机器学习", "深度学习", "统计", "建模", "评估", "特征",
            "指标", "分析", "data", "ml", "ai", "model", "statistics", "analytics",
        ],
    },
    {
        "id": "product-acceptor",
        "category": "expert",
        "labelZh": "甲方终验官",
        "labelEn": "Acceptance Officer",
        "accent": "#F43F5E",
        "roles": ["reviewer", "lead"],
        "backends": ["api"],
        "keywords": [
            "甲方", "终验", "验收", "业务闭环", "产品", "打假", "体验", "可读性", "操作员",
            "需求", "pm", "product", "acceptance", "qa", "质量", "挑剔",
        ],
    },
    {
        "id": "devops-sre",
        "category": "expert",
        "labelZh": "运维发布官",
        "labelEn": "DevOps & SRE",
        "accent": "#06B6D4",
        "roles": ["worker"],
        "backends": ["api", "cli", "harness"],
        "keywords": [
            "运维", "部署", "发布", "网关", "sre", "devops", "docker", "k8s", "ci", "cd",
            "监控", "告警", "性能", "压测", "容器", "linux", "服务", "watchdog",
        ],
    },
    {
        "id": "research-scholar",
        "category": "expert",
        "labelZh": "深度研究员",
        "labelEn": "Research Scholar",
        "accent": "#6366F1",
        "roles": ["worker", "lead"],
        "backends": ["api"],
        "keywords": [
            "研究", "调研", "文献", "知识库", "百科", "洞察", "报告", "咨询", "取证",
            "research", "scholar", "wiki", "knowledge", "study", "report",
        ],
    },
    {
        "id": "creative-designer",
        "category": "expert",
        "labelZh": "交互设计师",
        "labelEn": "UX Designer",
        "accent": "#D946EF",
        "roles": ["worker"],
        "backends": ["api"],
        "keywords": [
            "设计", "ui", "ux", "交互", "视觉", "动效", "美学", "样式", "css", "排版",
            "界面", "design", "creative", "visual", "prototype",
        ],
    },
    {
        "id": "bot-commander",
        "category": "bot",
        "labelZh": "指挥官机甲",
        "labelEn": "Commander Bot",
        "accent": "#2563EB",
        "roles": ["lead"],
        "backends": ["cli", "harness"],
        "keywords": [
            "指挥", "调度", "总控", "机器人", "机甲", "bot", "commander", "orchestrator",
            "captain", "master", "autopilot", "agent",
        ],
    },
    {
        "id": "bot-coder",
        "category": "bot",
        "labelZh": "编程机甲",
        "labelEn": "Code Bot",
        "accent": "#7C3AED",
        "roles": ["worker"],
        "backends": ["cli", "harness"],
        "keywords": [
            "codex", "claude", "claude-code", "devin", "opencode", "cursor", "aider",
            "windsurf", "trae", "copilot", "codebuddy", "workbuddy", "编程", "代码机器人",
            "harness", "cli", "zcode", "grok",
        ],
    },
    {
        "id": "bot-inspector",
        "category": "bot",
        "labelZh": "巡检机器人",
        "labelEn": "Inspector Bot",
        "accent": "#D97706",
        "roles": ["reviewer"],
        "backends": ["cli", "harness"],
        "keywords": [
            "巡检", "质检", "测试", "检查", "守护", "门禁", "inspector", "sentinel",
            "checker", "lint", "test", "verify", "audit-bot",
        ],
    },
    {
        "id": "bot-quantum",
        "category": "bot",
        "labelZh": "量子算力核",
        "labelEn": "Quantum Core",
        "accent": "#0891B2",
        "roles": ["worker", "lead"],
        "backends": ["cli", "harness", "api"],
        "keywords": [
            "deepseek", "gemini", "agy", "antigravity", "mimo", "minimax", "glm", "qwen",
            "算力", "推理", "核心", "量子", "quantum", "neural", "core", "llm",
        ],
    },
    {
        "id": "bot-scout",
        "category": "bot",
        "labelZh": "情报侦察机",
        "labelEn": "Scout Bot",
        "accent": "#10B981",
        "roles": ["worker"],
        "backends": ["cli", "harness", "api"],
        "keywords": [
            "搜索", "采集", "爬虫", "情报", "侦察", "探索", "抓取", "检索", "索引",
            "scout", "search", "crawl", "fetch", "radar", "index",
        ],
    },
    {
        "id": "bot-assistant",
        "category": "bot",
        "labelZh": "通用智能体",
        "labelEn": "Smart Bot",
        "accent": "#6366F1",
        "roles": ["worker", "lead", "reviewer"],
        "backends": ["cli", "harness", "api"],
        "keywords": [
            "助手", "机器人", "智能体", "自动", "客服", "助理", "bot", "assistant",
            "helper", "auto", "copilot",
        ],
    },
]

AVATAR_BY_ID: dict[str, dict] = {item["id"]: item for item in AVATAR_CATALOG}
BOT_HINT_TOKENS = ("机器人", "bot", "机甲", "自动", "cli", "harness", "agent", "droid", "auto", "助手")


def _seed_for(name: str, role: str, backend: str, harness: str) -> str:
    raw = f"{name or ''}|{role or ''}|{backend or ''}|{harness or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def avatar_catalog_public() -> list[dict]:
    return [
        {
            "id": item["id"],
            "category": item["category"],
            "labelZh": item["labelZh"],
            "labelEn": item["labelEn"],
            "accent": item["accent"],
            "roles": list(item["roles"]),
        }
        for item in AVATAR_CATALOG
    ]


def match_best_avatar(
    *,
    name: str = "",
    role: str = "worker",
    backend: str = "api",
    harness: str = "",
    capabilities=None,
    prompt: str = "",
    attributes=None,
) -> dict:
    """根据专家名称、角色、后端/Harness、能力标签、属性与提示词自动匹配最佳形象。"""
    name_l = str(name or "").lower()
    role_l = str(role or "worker").lower()
    backend_l = str(backend or "api").lower()
    harness_l = str(harness or "").lower()
    caps_l = " ".join(str(c or "") for c in (capabilities or [])).lower()
    attrs_l = json.dumps(attributes or {}, ensure_ascii=False).lower() if isinstance(attributes, dict) else ""
    prompt_l = str(prompt or "")[:1200].lower()

    prefer_bot = backend_l in ("cli", "harness") or any(tok in name_l for tok in BOT_HINT_TOKENS)
    best_item = None
    best_score = -1.0
    best_hits: list[str] = []

    for item in AVATAR_CATALOG:
        score = 0.0
        hits: list[str] = []
        if role_l in item["roles"]:
            score += 2.6 if item["roles"][0] == role_l else 1.4
        if prefer_bot and item["category"] == "bot":
            score += 2.8
        elif not prefer_bot and item["category"] == "expert":
            score += 1.2
        if backend_l in item["backends"]:
            score += 0.6

        for kw in item["keywords"]:
            kw_l = kw.lower()
            matched = False
            if kw_l in name_l:
                score += 4.5
                matched = True
            if harness_l and kw_l in harness_l:
                score += 5.0
                matched = True
            if kw_l in caps_l:
                score += 3.0
                matched = True
            if kw_l in attrs_l:
                score += 2.5
                matched = True
            if kw_l in prompt_l:
                score += 1.1
                matched = True
            if matched and kw not in hits and len(hits) < 3:
                hits.append(kw)

        if score > best_score:
            best_score = score
            best_item = item
            best_hits = hits

    chosen = best_item or (
        AVATAR_BY_ID["bot-coder"] if prefer_bot
        else AVATAR_BY_ID["architect-lead"] if role_l == "lead"
        else AVATAR_BY_ID["security-guardian"] if role_l == "reviewer"
        else AVATAR_BY_ID["fullstack-engineer"]
    )
    reason = f"匹配关键词：{' / '.join(best_hits)}" if best_hits else (
        f"按{'机器人' if chosen['category'] == 'bot' else '专家'}角色自动匹配"
    )
    return {
        "id": chosen["id"],
        "mode": "auto",
        "category": chosen["category"],
        "label": chosen["labelZh"],
        "labelEn": chosen["labelEn"],
        "accent": chosen["accent"],
        "reason": reason,
        "seed": _seed_for(name, role, backend, harness),
    }


def normalize_avatar(raw_avatar, profile: dict) -> dict:
    """规范化头像配置；未指定或处于 auto 模式时自动匹配最佳形象。"""
    seed = _seed_for(
        profile.get("name", ""),
        profile.get("role", "worker"),
        profile.get("backend", "api"),
        profile.get("harness", ""),
    )
    if isinstance(raw_avatar, str) and raw_avatar.strip():
        aid = raw_avatar.strip()
        if aid in AVATAR_BY_ID:
            item = AVATAR_BY_ID[aid]
            return {
                "id": item["id"],
                "mode": "manual",
                "category": item["category"],
                "label": item["labelZh"],
                "labelEn": item["labelEn"],
                "accent": item["accent"],
                "reason": "手动选择形象",
                "seed": seed,
            }
    if isinstance(raw_avatar, dict):
        mode = str(raw_avatar.get("mode") or "auto").strip().lower()
        aid = str(raw_avatar.get("id") or "").strip()
        if mode == "manual" and aid == "generated":
            custom_seed = str(raw_avatar.get("seed") or seed).strip()[:32] or seed
            accent = str(raw_avatar.get("accent") or "#6366F1").strip()[:16]
            style = str(raw_avatar.get("style") or raw_avatar.get("category") or "expert").strip().lower()
            if style not in ("expert", "bot"):
                style = "bot" if profile.get("backend") in ("cli", "harness") else "expert"
            return {
                "id": "generated",
                "mode": "manual",
                "category": style,
                "style": style,
                "label": "赛博机甲精绘" if style == "bot" else "专家插画精绘",
                "labelEn": "Generated Mecha" if style == "bot" else "Generated Portrait",
                "accent": accent,
                "reason": "代码精绘专属形象",
                "seed": custom_seed,
            }
        if mode == "manual" and aid in AVATAR_BY_ID:
            item = AVATAR_BY_ID[aid]
            return {
                "id": item["id"],
                "mode": "manual",
                "category": item["category"],
                "label": item["labelZh"],
                "labelEn": item["labelEn"],
                "accent": item["accent"],
                "reason": "手动选择形象",
                "seed": seed,
            }
    return match_best_avatar(
        name=profile.get("name", ""),
        role=profile.get("role", "worker"),
        backend=profile.get("backend", "api"),
        harness=profile.get("harness", ""),
        capabilities=profile.get("capabilities") or [],
        prompt=profile.get("prompt", ""),
        attributes=profile.get("attributes") or {},
    )


def ensure_expert_defaults(expert: dict) -> dict:
    """为已保存的历史专家非破坏性补全默认头像与 50K/512K Token 字段。"""
    if not isinstance(expert, dict):
        return expert
    out = dict(expert)
    if not out.get("maxOutputTokens"):
        out["maxOutputTokens"] = DEFAULT_MAX_OUTPUT_TOKENS
    if not out.get("maxTotalTokens"):
        out["maxTotalTokens"] = DEFAULT_MAX_TOTAL_TOKENS
    # 历史专家记录未存 createdAt 时回退到 updatedAt，确保列表排序字段始终完整
    if not out.get("createdAt") and out.get("updatedAt"):
        out["createdAt"] = out["updatedAt"]
    if not isinstance(out.get("avatar"), dict) or not out["avatar"].get("id"):
        out["avatar"] = match_best_avatar(
            name=out.get("name", ""),
            role=out.get("role", "worker"),
            backend=out.get("backend", "api"),
            harness=out.get("harness", ""),
            capabilities=out.get("capabilities") or [],
            prompt=out.get("prompt", ""),
            attributes=out.get("attributes") or {},
        )
    return out
