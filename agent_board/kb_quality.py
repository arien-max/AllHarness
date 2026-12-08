"""Unified Knowledge Base quality gate, normalization, fingerprinting, and contamination checks."""
from __future__ import annotations

import hashlib
import re
from typing import Any

_CHINESE_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_./-]+|[\u4e00-\u9fff]{2,}")

_GREETING_OBJ_RE = re.compile(
    r"^(?:协作结论[:：]\s*)?(你好|您好|hi|hello|hey|test|测试|在吗|ok|好的|收到|谢谢|感谢|辛苦了)[\W_]*$",
    re.IGNORECASE,
)

_CHAT_QUESTION_RE = re.compile(
    r"^协作结论[:：]\s*.*(目前是什么情况|总结一下结论|现在是否满足|是什么意思|请问|帮我看看|都补全了吗|怎么样了).{0,24}$",
    re.IGNORECASE,
)

_META_DISPATCH_REPLY_RE = re.compile(
    r"(本轮以\s*reply\s*直接汇总|本轮不派发任务|不重复派发|维持不予放行|维持【不支持】|仅确认角色边界|暂无可执行结论)",
    re.IGNORECASE,
)

_TEST_NOISE_TITLE_RE = re.compile(
    r"(长效压缩测试群|测试群聊压缩|smoke[-_\s]?test[-_\s]?room|unit[-_\s]?test[-_\s]?kb)",
    re.IGNORECASE,
)
_BOILERPLATE_RE = re.compile(r"^(?:\[object\s+object\]|undefined|null|nan|none)$", re.IGNORECASE)

_ROUTINE_CLOSE_RE = re.compile(
    r"(已通过\s*worktree_integrate|清理\s*worktree\s*完成|已还原\s*docs/|已合入\s*master|单测.*全过.*重启.*提交|audit_gate.*PASS.*提交|Blender\s*Pass|腮帮子|建模与Three\.js|同步单测断言)",
    re.IGNORECASE,
)

_HIGH_VALUE_SIGNAL_RE = re.compile(
    r"(根因|修复|禁止|严禁|红线|约定|契约|口径|规范|防过拟合|净期望|幂等|死锁|泄漏|竞态|事务|回滚|隔离|架构|协议|SLA|P0|P1)",
    re.IGNORECASE,
)

_COMPACTION_HEADER_RE = re.compile(r"^>\s*归档来源：[^\n]*\n*", re.MULTILINE)
_MD_DECOR_LINE_RE = re.compile(r"^([#>\-*=`\s]{1,6}|[-=*_]{3,}|```.*)$")
_GAP_NOISE_RE = re.compile(
    r"^(你好|您好|hi|hello|hey|test|测试|予以撤销|予以驳回|驳回|撤销|同意|确认|收到|好的|ok|谢谢|感谢|请问|怎么|什么情况|哈哈|嗯|哦)$",
    re.IGNORECASE,
)


def normalize_gap_query(q: Any) -> str:
    """Normalize a gap query string for case-insensitive deduplication."""
    return " ".join(str(q or "").strip().lower().split())


def is_gap_noise_query(q: Any) -> tuple[bool, str]:
    """Return (is_noise, reason) for non-knowledge or trivial zero-hit queries."""
    norm = normalize_gap_query(q)
    if not norm:
        return True, "过短或无意义符号"
    compact = re.sub(r"[\W_]+", "", norm)
    if len(compact) < 2 or compact.isdigit():
        return True, "过短或无意义符号"
    if _GAP_NOISE_RE.match(norm):
        return True, "非知识检索词/口水短语"
    return False, ""


def normalize_single_line(text: Any, limit: int = 240) -> str:
    """Collapse all whitespace/newlines into single spaces and bound length."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if limit > 0:
        return cleaned[:limit]
    return cleaned


def escape_md_inline(text: Any, limit: int = 220) -> str:
    """Sanitize inline Markdown text so list items cannot be broken by newlines or heading markers."""
    s = normalize_single_line(text, limit=limit)
    s = s.replace("|", "\\|").replace("`", "'")
    return s


def canonical_tokens(text: Any) -> set[str]:
    """Extract ASCII identifier tokens + Chinese character bigrams (never single CJK unigrams)."""
    out: set[str] = set()
    for seg in _TOKEN_RE.findall(str(text or "")):
        if _CHINESE_RUN_RE.fullmatch(seg):
            for i in range(len(seg) - 1):
                out.add(seg[i : i + 2])
        else:
            tok = seg.lower().strip("./-")
            if len(tok) >= 2 or tok.isdigit():
                out.add(tok)
    return out


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def simhash64(text: Any) -> int:
    """Compute deterministic 64-bit SimHash over canonical tokens."""
    toks = canonical_tokens(text)
    if not toks:
        return 0
    weights = [0] * 64
    for tok in toks:
        digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(digest, "big")
        for bit in range(64):
            if (val >> bit) & 1:
                weights[bit] += 1
            else:
                weights[bit] -= 1
    out = 0
    for bit, w in enumerate(weights):
        if w > 0:
            out |= 1 << bit
    return out


def hamming_distance(a: int, b: int) -> int:
    return (int(a) ^ int(b)).bit_count()


def strip_compaction_header(body: Any) -> str:
    raw = str(body or "").strip()
    return _COMPACTION_HEADER_RE.sub("", raw, count=1).strip()


def body_fingerprint(body: Any) -> str:
    """Normalized SHA-256 prefix (16 hex) of body content without compaction timestamp header."""
    core = strip_compaction_header(body)
    norm = re.sub(r"\s+", " ", core).strip().lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def content_fingerprint(title: Any, summary: Any, body: Any) -> str:
    """Normalized SHA-256 prefix (16 hex) over pure textual content (independent of tags/status)."""
    t = normalize_single_line(title, 160).lower()
    s = normalize_single_line(summary, 240).lower()
    b = re.sub(r"\s+", " ", strip_compaction_header(body)).strip().lower()
    return hashlib.sha256(f"{t}\n{s}\n{b}".encode("utf-8")).hexdigest()[:16]


def extract_chunk_summary(chunk: str, idx: int, total: int, topic_hint: str = "") -> str:
    """Generate a unique, single-line summary for a specific compaction chunk."""
    lines = [normalize_single_line(ln, 200) for ln in str(chunk or "").splitlines()]
    picked = ""
    for ln in lines:
        if not ln or _MD_DECOR_LINE_RE.match(ln):
            continue
        if ln.startswith("归档来源："):
            continue
        stripped = re.sub(r"^[#>*\-\d.\s]+", "", ln).strip()
        if len(stripped) >= 8:
            picked = stripped
            break
    if not picked:
        picked = normalize_single_line(chunk, 140)
    prefix = f"[片段 {idx}/{total}] " if total > 1 else ""
    hint = normalize_single_line(topic_hint, 60)
    if idx == 1 and hint and hint not in picked:
        return normalize_single_line(f"{prefix}{hint} · {picked}", 180)
    return normalize_single_line(f"{prefix}{picked}", 180)


def is_routine_close_noise(note: Any) -> bool:
    """Return True if a task close note is routine housekeeping without reusable engineering insight."""
    text = normalize_single_line(note, 1000)
    if not text:
        return True
    if _HIGH_VALUE_SIGNAL_RE.search(text):
        return False
    if _ROUTINE_CLOSE_RE.search(text):
        return True
    # Short generic completion chatter
    compact = re.sub(r"[\W_]+", "", text)
    if len(compact) < 48:
        return True
    return False


def is_junk_entry(entry: dict[str, Any]) -> tuple[bool, str]:
    """Identify low-signal, greeting, meta-reply chatter, or leaked test noise entries."""
    if not isinstance(entry, dict):
        return False, ""
    if entry.get("pinned"):
        return False, ""
    eid = str(entry.get("id") or "")
    if eid.startswith("kb-wiki-") or eid.startswith("kb-hotspot-"):
        return False, ""

    title = normalize_single_line(entry.get("title") or "", 160)
    summary = normalize_single_line(entry.get("summary") or "", 240)
    body = str(entry.get("body") or "").strip()
    cat = str(entry.get("category") or "")

    if _TEST_NOISE_TITLE_RE.search(title):
        return True, "测试群聊污染条目"

    if _GREETING_OBJ_RE.match(title):
        return True, "寒暄或无效测试标题"

    if title.startswith("协作结论:") or title.startswith("协作结论："):
        if _META_DISPATCH_REPLY_RE.search(summary) or (
            _CHAT_QUESTION_RE.match(title) and len(summary) < 40 and not _HIGH_VALUE_SIGNAL_RE.search(summary)
        ):
            return True, "纯聊天问答或元调度答复，非可复用知识"

    if _BOILERPLATE_RE.match(title) or _BOILERPLATE_RE.match(summary) or _BOILERPLATE_RE.match(body):
        return True, "无效占位符内容"

    if cat != "episode" and "compact-archive" not in (entry.get("tags") or []):
        if len(summary) < 6 and len(body) < 20:
            return True, "低信息量短条目"

    return False, ""


def validate_card_quality(entry: dict[str, Any]) -> tuple[bool, str]:
    """Validate whether a knowledge card meets minimum quality standards for active KB."""
    if not isinstance(entry, dict):
        return False, "条目必须为对象"
    title = normalize_single_line(entry.get("title") or "", 160)
    if not title:
        return False, "知识卡标题不能为空"
    if entry.get("pinned"):
        return True, ""
    eid = str(entry.get("id") or "")
    if eid.startswith("kb-wiki-") or eid.startswith("kb-hotspot-"):
        return True, ""
    is_j, j_reason = is_junk_entry(entry)
    if is_j:
        return False, j_reason
    compact_title = re.sub(r"[\W_]+", "", title)
    if len(compact_title) < 2:
        return False, "知识卡标题有效字符过少"
    return True, ""


def detect_wiki_contamination(content: str) -> list[str]:
    """Detect whether synthesized Wiki Markdown contains leaked episodes, duplicate lines, or broken lists."""
    text = str(content or "")
    reasons: list[str] = []
    if "(episode)" in text or "(`episode`)" in text:
        reasons.append("Wiki正文混入episode流水条目")
    if "群聊压缩原文[" in text:
        reasons.append("Wiki正文混入群聊压缩原文切片")
    if "收工[#" in text:
        reasons.append("Wiki正文混入收工流水账")

    # Check consecutive identical or near-identical bullet summaries
    bullet_tails: list[str] = []
    for ln in text.splitlines():
        s = ln.strip()
        if s.startswith("- **") and "):" in s:
            tail = s.split("):", 1)[1].strip()
            bullet_tails.append(tail)
    if len(bullet_tails) >= 3:
        counts: dict[str, int] = {}
        for tail in bullet_tails:
            if tail:
                counts[tail] = counts.get(tail, 0) + 1
        if any(v >= 3 for v in counts.values()):
            reasons.append("Wiki列表存在连续重复摘要")
    return reasons
