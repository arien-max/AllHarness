"""Document attachment extraction and prompt/preset generation for Collaboration.

Extracted from ``collaboration.py`` to keep ``collaboration.py`` well below
the 2200-line module ceiling.
"""
from __future__ import annotations

import base64
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from . import collaboration_tools
from .collaboration_avatars import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    DEFAULT_MAX_TOTAL_TOKENS,
    match_best_avatar,
)
from .collaboration_memory import normalize_room_memory, resolve_compressor_info
from .openai_api import stream_chat_completion
from .session_discovery import _redact_secrets

MAX_FILE_ATTACHMENTS = 8
MAX_DOC_EXTRACT_CHARS = 18000
MAX_TOTAL_DOC_CHARS = 36000
MAX_VISION_IMAGES = 4
MAX_VISION_IMAGE_BYTES = 4 * 1024 * 1024

_TEXT_FILE_EXTS = {
    ".txt", ".md", ".markdown", ".json", ".csv", ".tsv", ".yaml", ".yml",
    ".xml", ".html", ".htm", ".css", ".js", ".ts", ".tsx", ".jsx", ".vue",
    ".py", ".java", ".go", ".rs", ".c", ".cpp", ".h", ".hpp", ".sh", ".bat",
    ".ps1", ".sql", ".log", ".conf", ".ini", ".env", ".toml", ".properties",
}


def _text(value, limit, required=False):
    value = str(value or "").strip()
    if len(value) > limit or (required and not value):
        raise ValueError(f"文本不能为空且长度不能超过 {limit}" if required else f"文本长度不能超过 {limit}")
    return _redact_secrets(value)


def _json_object(value):
    raw = str(value or "").strip()
    raw = re.sub(r"<(?:think|thinking|reasoning)>[\s\S]*?</(?:think|thinking|reasoning)>", "", raw, flags=re.IGNORECASE).strip()
    if raw.startswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        raw = raw[start:end + 1]
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("模型返回格式不是 JSON 对象")
    return parsed


def _extract_docx_text(path: Path, max_chars: int) -> str:
    parts: list[str] = []
    total = 0
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        root = ET.fromstring(zf.read("word/document.xml"))
        for p_node in root.iter():
            if not p_node.tag.endswith("}p"):
                continue
            line = "".join(t.text or "" for t in p_node.iter() if t.tag.endswith("}t")).strip()
            if line:
                parts.append(line)
                total += len(line) + 1
                if total >= max_chars:
                    break
    return "\n".join(parts)[:max_chars]


def _extract_xlsx_text(path: Path, max_chars: int) -> str:
    parts: list[str] = []
    total = 0
    with zipfile.ZipFile(path, "r") as zf:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.iter():
                if si.tag.endswith("}si"):
                    shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))
        sheets = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        for idx, sname in enumerate(sheets[:5], 1):
            parts.append(f"[Sheet {idx}]")
            sroot = ET.fromstring(zf.read(sname))
            row_count = 0
            for row in sroot.iter():
                if not row.tag.endswith("}row"):
                    continue
                vals: list[str] = []
                for cell in row:
                    if not cell.tag.endswith("}c"):
                        continue
                    ctype = cell.attrib.get("t") or ""
                    v_node = next((ch for ch in cell if ch.tag.endswith("}v")), None)
                    if ctype == "s" and v_node is not None and (v_node.text or "").isdigit():
                        s_idx = int(v_node.text)
                        vals.append(shared[s_idx] if 0 <= s_idx < len(shared) else "")
                    elif ctype == "inlineStr":
                        vals.append("".join(t.text or "" for t in cell.iter() if t.tag.endswith("}t")))
                    elif v_node is not None and v_node.text:
                        vals.append(v_node.text)
                if any(vals):
                    line = "\t".join(vals)
                    parts.append(line)
                    total += len(line) + 1
                    row_count += 1
                    if total >= max_chars or row_count >= 120:
                        break
            if total >= max_chars:
                break
    return "\n".join(parts)[:max_chars]


def _extract_pptx_text(path: Path, max_chars: int) -> str:
    parts: list[str] = []
    total = 0
    with zipfile.ZipFile(path, "r") as zf:
        slides = sorted(n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
        for idx, sname in enumerate(slides[:30], 1):
            sroot = ET.fromstring(zf.read(sname))
            texts = [t.text.strip() for t in sroot.iter() if t.tag.endswith("}t") and (t.text or "").strip()]
            if texts:
                line = f"[Slide {idx}] " + " ".join(texts)
                parts.append(line)
                total += len(line) + 1
                if total >= max_chars:
                    break
    return "\n".join(parts)[:max_chars]


def _extract_pdf_text(path: Path, max_chars: int) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
        reader = PdfReader(str(path))
        chunks: list[str] = []
        total = 0
        for idx, page in enumerate(reader.pages[:30], 1):
            txt = (page.extract_text() or "").strip()
            if txt:
                chunks.append(f"[Page {idx}]\n{txt}")
                total += len(txt) + 12
                if total >= max_chars:
                    break
        return "\n".join(chunks)[:max_chars]
    except Exception:
        pass
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(path))
        chunks = []
        total = 0
        for idx in range(min(len(doc), 30)):
            txt = (doc[idx].get_text() or "").strip()
            if txt:
                chunks.append(f"[Page {idx + 1}]\n{txt}")
                total += len(txt) + 12
                if total >= max_chars:
                    break
        doc.close()
        return "\n".join(chunks)[:max_chars]
    except Exception:
        return ""


def _extract_document_text(path: Path, mime: str, max_chars: int = MAX_DOC_EXTRACT_CHARS) -> str:
    ext = path.suffix.lower()
    mime_l = str(mime or "").lower()
    try:
        if ext == ".docx":
            return _extract_docx_text(path, max_chars)
        if ext == ".xlsx":
            return _extract_xlsx_text(path, max_chars)
        if ext == ".pptx":
            return _extract_pptx_text(path, max_chars)
        if ext == ".pdf" or mime_l == "application/pdf":
            return _extract_pdf_text(path, max_chars)
        if mime_l.startswith("text/") or mime_l in ("application/json", "application/xml", "application/javascript") or ext in _TEXT_FILE_EXTS:
            raw = path.read_bytes()[: max_chars * 4]
            return raw.decode("utf-8", errors="replace")[:max_chars]
    except Exception:
        return ""
    return ""


class CollaborationDocsMixin:
    """Mixin for prompt generation, attachment parsing, and quant team preset."""

    def generate_expert_prompt(self, payload):
        requirement = _text(payload.get("requirement"), 4000, True)
        role = str(payload.get("role") or "worker").strip() or "worker"
        if role not in ("lead", "worker", "reviewer"):
            raise ValueError("未知专家角色")
        provider_id = _text(payload.get("providerId"), 120)
        if not provider_id:
            providers = self.board.runner.openai_store.list_providers()
            first_chat = next((p for p in providers if p.get("enabled", True) is not False), None)
            provider_id = str((first_chat or {}).get("id") or "")
        provider = self.board.runner.openai_store.get_provider(provider_id, purpose="chat", include_secret=True) if provider_id else None
        if not provider:
            raise ValueError("请选择已启用聊天用途的 API 模型配置")
        provider = dict(provider)
        model = _text(payload.get("model"), 200)
        if model:
            provider["model"] = model
        preferred_name = _text(payload.get("name"), 60)
        role_guide = {
            "lead": "主理人（lead）：负责需求澄清、边界界定、任务拆解、专家调度与最终汇总交付。",
            "worker": "执行专家（worker）：负责在专业领域内深度分析、编写/审查代码、复算指标并输出可核验证据。",
            "reviewer": "独立审计（reviewer）：只做独立挑刺、核验证据真实性、反过拟合/反自述、输出可执行驳回点与局限。",
        }[role]
        sys_prompt = (
            "你是顶级多 Agent 协作专家团的提示词架构师（专精量化回测、系统架构设计、全栈代码评审与甲方验收）。\n"
            "请根据用户给出的专家领域需求与角色定位，生成可直接投入生产级多 Agent 群聊使用的专家配置 JSON。\n"
            "要求：\n"
            "1. prompt 必须结构化、可执行、无空话：明确角色职责、核心方法论/检查清单、证据等级要求（实测/日志/代码推断/猜测）、禁止事项（如禁止编造证据、禁止未核验放行）；\n"
            "2. 若涉及量化回测，必须强制包含：成本后净期望、未来函数/数据泄漏检查、样本外与稳健性验证、滑点与可成交性；\n"
            "3. 若涉及代码/架构，必须强制包含：精确文件与行号引用、并发/事务/边界条件与安全审计；\n"
            "4. 仅返回严格 JSON 对象，不要包含额外解释：\n"
            '{"name":"专家名称(<=20字)","role":"' + role + '","capabilities":["能力标签1","能力标签2","能力标签3"],'
            '"prompt":"完整的专业系统提示词(500-2500字)","attributes":{"domain":"所属领域","focus":"核心核验焦点"}}'
        )
        user_msg = f"目标角色：{role_guide}\n" + (f"期望名称：{preferred_name}\n" if preferred_name else "") + f"专家需求描述：\n{requirement}"
        try:
            from . import project_ai_context
            proj_ctx = project_ai_context.build_global_api_projects_prompt(
                self.board, requirement, include_snapshot=False, max_chars=900
            )
            if proj_ctx.get("prompt"):
                user_msg += "\n\n" + proj_ctx["prompt"]
        except Exception:
            pass
        timeout_sec = min(300, max(120, int(provider.get("timeoutSec") or 120)))
        max_tokens = max(8192, int(provider.get("maxTokens") or 8192))
        response = stream_chat_completion(
            provider,
            [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}],
            max_tokens=max_tokens,
            timeout_sec=timeout_sec,
        )
        if response.get("stopReason") in ("cancelled", "content_filter"):
            raise ValueError("提示词生成被取消或内容过滤")
        raw_text = response.get("text") or response.get("content") or ""
        try:
            parsed = _json_object(raw_text)
        except (ValueError, json.JSONDecodeError) as exc:
            if response.get("stopReason") == "length":
                raise ValueError("模型输出达到长度上限被截断，未能生成完整 JSON，请重试或精简需求描述") from exc
            raise ValueError(f"模型返回内容不是合法 JSON：{exc}") from exc
        gen_name = _text(parsed.get("name") or preferred_name or "领域专家", 60, True)
        raw_caps = parsed.get("capabilities") or ["专业分析"]
        if not isinstance(raw_caps, list):
            raw_caps = [str(raw_caps)]
        caps = [_text(c, 80, True) for c in raw_caps[:10] if str(c or "").strip()] or ["专业分析"]
        gen_prompt = _text(parsed.get("prompt"), 8000, True)
        attrs = parsed.get("attributes") if isinstance(parsed.get("attributes"), dict) else {}
        if len(json.dumps(attrs, ensure_ascii=False)) > 4000:
            attrs = {}
        gen_avatar = match_best_avatar(
            name=gen_name, role=role, backend="api", capabilities=caps, prompt=gen_prompt, attributes=attrs
        )
        return {
            "name": gen_name,
            "role": role,
            "capabilities": caps,
            "prompt": gen_prompt,
            "attributes": attrs,
            "avatar": gen_avatar,
            "maxOutputTokens": DEFAULT_MAX_OUTPUT_TOKENS,
            "maxTotalTokens": DEFAULT_MAX_TOTAL_TOKENS,
            "providerId": provider_id,
            "model": str(provider.get("model") or ""),
        }

    def _resolve_chat_provider(self, explicit_provider_id="", lead_id="", model_override=""):
        candidates = []
        if explicit_provider_id:
            candidates.append(explicit_provider_id)
        if lead_id:
            lead = self.store.get("expert", lead_id)
            if lead and lead.get("backend") == "api" and lead.get("providerId"):
                candidates.append(str(lead.get("providerId") or ""))
        try:
            comp = resolve_compressor_info(self.board, store=self.store)
            if comp and comp.get("backend") == "api" and comp.get("providerId"):
                candidates.append(str(comp.get("providerId") or ""))
        except Exception:
            pass
        for p in self.board.runner.openai_store.list_providers():
            if p.get("enabled", True) is not False and p.get("id"):
                candidates.append(str(p["id"]))
        seen = set()
        for pid in candidates:
            if not pid or pid in seen:
                continue
            seen.add(pid)
            provider = self.board.runner.openai_store.get_provider(pid, purpose="chat", include_secret=True)
            if provider:
                resolved = dict(provider)
                if model_override:
                    resolved["model"] = model_override
                return pid, resolved
        raise ValueError("请选择已启用聊天用途的 API 模型配置")

    def generate_room_instructions(self, payload):
        mode = str(payload.get("mode") or "room").strip().lower()
        if mode not in ("room", "pinned"):
            raise ValueError("未知约束生成模式")
        room_id = _text(payload.get("roomId"), 80)
        room = self.store.get("room", room_id) if room_id else None
        if room_id and not room:
            raise ValueError("群聊不存在")
        lead_id = _text(payload.get("leadId") or (room or {}).get("leadId"), 80)
        provider_id, provider = self._resolve_chat_provider(
            explicit_provider_id=_text(payload.get("providerId"), 120),
            lead_id=lead_id,
            model_override=_text(payload.get("model"), 200),
        )
        requirement = _text(payload.get("requirement"), 4000)
        existing = _text(payload.get("existing"), 4000)
        room_name = _text(payload.get("roomName") or (room or {}).get("name"), 80)
        project_id = _text(payload.get("projectId") or (room or {}).get("projectId"), 48)
        project_info = ""
        if project_id:
            try:
                proj = self._bound_project(project_id)
                if proj:
                    project_info = f"{proj.get('label') or proj.get('key')} ({proj.get('key')})"
            except ValueError:
                project_info = project_id
        raw_members = payload.get("memberIds")
        if isinstance(raw_members, list):
            member_ids = [str(x).strip() for x in raw_members if str(x or "").strip()]
        else:
            member_ids = list((room or {}).get("members") or [])
        all_experts = {x["id"]: x for x in self.store.list("expert")}
        member_briefs = []
        for mid in member_ids[:20]:
            exp = all_experts.get(mid)
            if exp:
                caps = "、".join(exp.get("capabilities") or [])
                member_briefs.append(f"- {exp['name']}（{exp['role']}）" + (f"：擅长 {caps}" if caps else ""))

        if mode == "room":
            if not any([requirement, room_name, existing, member_briefs]):
                raise ValueError("请先填写群名称、选择群成员或输入约束需求")
            sys_prompt = (
                "你是顶级多 Agent 协作系统的调度约束架构师。\n"
                "请结合群名称、成员角色构成、绑定项目与用户的约束重点，生成可直接填入「调度约束与任务标准」的高质量规范。\n"
                "要求：\n"
                "1. 明确任务拆解与角色边界：主理人负责澄清/拆解/汇总，执行专家负责实质产出，独立审计者严格把关（禁止自审、禁止空话放行）；\n"
                "2. 强制证据分级纪律（实测 / 日志 / 代码推断 / 猜测）与禁止编造/禁止未核验放行红线；\n"
                "3. 贴合领域特点给出可执行硬检查（如量化回测须查成本后净期望、未来函数泄漏、样本外与滑点；代码/架构须查精确文件行号、边界与回归测试；甲方验收须查业务闭环与可操作性）；\n"
                "4. 结构清晰、分条陈述、语言精炼可执行（300-1800字）；\n"
                "5. 仅返回严格 JSON 对象，不要包含额外解释：\n"
                '{"instructions":"完整的调度约束与任务标准(300-1800字)","summary":"一句话摘要(<=80字)","suggestedRoomName":"可选建议群名(<=30字，已有群名可留空)"}'
            )
            parts = []
            if room_name:
                parts.append(f"群名称：{room_name}")
            if project_info:
                parts.append(f"绑定项目：{project_info}")
            if member_briefs:
                parts.append("群成员配置：\n" + "\n".join(member_briefs))
            if requirement:
                parts.append(f"用户约束重点与场景：\n{requirement}")
            if existing:
                parts.append(f"现有约束草稿（请在此基础上完善升级）：\n{existing}")
            user_msg = "\n\n".join(parts)
            try:
                from . import project_ai_context
                proj_ctx = project_ai_context.build_global_api_projects_prompt(
                    self.board, requirement or existing, bound_project_key=project_id, include_snapshot=False, max_chars=900
                )
                if proj_ctx.get("prompt"):
                    user_msg += "\n\n" + proj_ctx["prompt"]
            except Exception:
                pass
        else:
            room_instructions = _text((room or {}).get("instructions"), 4000)
            mem_block = ""
            if room:
                mem = normalize_room_memory(self.store.get("room_memory", room["id"]), room["id"])
                mem_parts = []
                if mem.get("summary"):
                    mem_parts.append("核心共识：" + str(mem["summary"]))
                if mem.get("decisions"):
                    mem_parts.append("已确认决策：" + "；".join(mem["decisions"][:6]))
                if mem.get("coreFacts"):
                    mem_parts.append("已验证事实：" + "；".join(mem["coreFacts"][:6]))
                if mem.get("risks"):
                    mem_parts.append("剩余风险：" + "；".join(mem["risks"][:5]))
                mem_block = "\n".join(mem_parts)
            if not any([requirement, existing, room, mem_block, room_instructions]):
                raise ValueError("请先填写约束需求或选择群聊")
            sys_prompt = (
                "你是多 Agent 群聊记忆与硬约束提炼专家。\n"
                "请把群聊背景、历史共识决策、现有调度约束与用户要求，提炼为精炼、高密度的「置顶硬约束 / 用户偏好」（永不随压缩丢失，每轮自动注入上下文）。\n"
                "要求：\n"
                "1. 只保留长期有效的硬性红线、关键指标口径、工作区/安全边界与用户明确偏好；\n"
                "2. 条理分明（分条编号），总字数严格控制在 150-900 字（不超过 1400 字），禁止废话；\n"
                "3. 仅返回严格 JSON 对象：\n"
                '{"pinnedNotes":"精炼的置顶硬约束条目(150-900字)","summary":"一句话摘要(<=80字)"}'
            )
            parts = []
            if room_name:
                parts.append(f"群名称：{room_name}")
            if member_briefs:
                parts.append("群成员：\n" + "\n".join(member_briefs))
            if room_instructions:
                parts.append(f"当前群调度约束：\n{room_instructions}")
            if mem_block:
                parts.append(f"群聊长期记忆快照：\n{mem_block}")
            if requirement:
                parts.append(f"用户补充要求：\n{requirement}")
            if existing:
                parts.append(f"已有置顶约束（请合并去重并提炼）：\n{existing}")
            user_msg = "\n\n".join(parts)
            try:
                from . import project_ai_context
                proj_ctx = project_ai_context.build_global_api_projects_prompt(
                    self.board, requirement or existing, bound_project_key=project_id, include_snapshot=False, max_chars=900
                )
                if proj_ctx.get("prompt"):
                    user_msg += "\n\n" + proj_ctx["prompt"]
            except Exception:
                pass

        timeout_sec = min(300, max(120, int(provider.get("timeoutSec") or 120)))
        max_tokens = max(8192, int(provider.get("maxTokens") or 8192))
        response = stream_chat_completion(
            provider,
            [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}],
            max_tokens=max_tokens,
            timeout_sec=timeout_sec,
        )
        if response.get("stopReason") in ("cancelled", "content_filter"):
            raise ValueError("约束生成被取消或内容过滤")
        raw_text = response.get("text") or response.get("content") or ""
        try:
            parsed = _json_object(raw_text)
        except (ValueError, json.JSONDecodeError) as exc:
            if response.get("stopReason") == "length":
                raise ValueError("模型输出达到长度上限被截断，未能生成完整 JSON，请重试或精简输入") from exc
            raise ValueError(f"模型返回内容不是合法 JSON：{exc}") from exc

        summary = _text(parsed.get("summary"), 200)
        if mode == "room":
            instructions = _text(parsed.get("instructions"), 4000, True)
            suggested_name = _text(parsed.get("suggestedRoomName"), 60)
            return {
                "mode": "room",
                "instructions": instructions,
                "pinnedNotes": "",
                "summary": summary,
                "suggestedRoomName": suggested_name,
                "providerId": provider_id,
                "model": str(provider.get("model") or ""),
            }
        pinned_notes = _text(parsed.get("pinnedNotes") or parsed.get("instructions"), 1500, True)
        return {
            "mode": "pinned",
            "instructions": "",
            "pinnedNotes": pinned_notes,
            "summary": summary,
            "suggestedRoomName": "",
            "providerId": provider_id,
            "model": str(provider.get("model") or ""),
        }

    def _normalize_file_attachments(self, raw_list):
        if not raw_list:
            return []
        if not isinstance(raw_list, list):
            raise ValueError("fileAttachments 必须为数组")
        if len(raw_list) > MAX_FILE_ATTACHMENTS:
            raise ValueError(f"单条消息最多附带 {MAX_FILE_ATTACHMENTS} 个文件/图片附件")
        chat_rt = getattr(self.board, "chat", None)
        if chat_rt is None or not hasattr(chat_rt, "get_attachment"):
            return []
        out = []
        seen = set()
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            att_id = str(item.get("id") or "").strip()
            if not att_id or att_id in seen:
                continue
            entry = chat_rt.get_attachment(att_id)
            if not entry:
                continue
            seen.add(att_id)
            out.append({
                "id": entry["id"],
                "name": entry["name"],
                "mime": entry["mime"],
                "kind": entry["kind"],
                "size": int(entry.get("size") or 0),
                "sha256": str(entry.get("sha256") or ""),
            })
        return out

    def _build_file_attachments_context(self, file_attachments):
        if not file_attachments:
            return "", []
        chat_rt = getattr(self.board, "chat", None)
        if chat_rt is None or not hasattr(chat_rt, "get_attachment"):
            return "", []
        manifest_lines = []
        doc_blocks = []
        image_parts = []
        total_doc_chars = 0
        for item in file_attachments:
            entry = chat_rt.get_attachment(str(item.get("id") or ""))
            if not entry:
                continue
            p = Path(str(entry.get("path") or ""))
            name_val = str(entry.get("name") or "attachment")
            mime_val = str(entry.get("mime") or "application/octet-stream")
            size_val = int(entry.get("size") or 0)
            kind_val = str(entry.get("kind") or "file")
            manifest_lines.append(f"- {name_val}（{kind_val}，{mime_val}，{size_val}B，路径：{entry.get('path')}）")
            if kind_val == "image":
                if len(image_parts) < MAX_VISION_IMAGES and size_val <= MAX_VISION_IMAGE_BYTES and p.is_file():
                    try:
                        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
                        image_parts.append({
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_val};base64,{b64}"},
                        })
                    except OSError:
                        pass
            elif total_doc_chars < MAX_TOTAL_DOC_CHARS and p.is_file():
                remain = min(MAX_DOC_EXTRACT_CHARS, MAX_TOTAL_DOC_CHARS - total_doc_chars)
                extracted = _extract_document_text(p, mime_val, max_chars=remain).strip()
                if extracted:
                    extracted = _redact_secrets(extracted)
                    total_doc_chars += len(extracted)
                    doc_blocks.append(f"### 附件文档：{name_val}\n```\n{extracted}\n```")
        sections = []
        if manifest_lines:
            sections.append("用户随消息上传的附件清单：\n" + "\n".join(manifest_lines))
        if doc_blocks:
            sections.append("附件文档解析内容（供各专家核验参考，注意截断上限）：\n" + "\n\n".join(doc_blocks))
        return "\n\n".join(sections), image_parts

    def create_quant_team_preset(self, payload=None):
        """Idempotently provision the 4-expert quant research & anti-overfitting room."""
        payload = payload or {}
        with self.lock:
            backend = "api"
            provider_id = _text(payload.get("providerId"), 120)
            harness_id = _text(payload.get("harness"), 80)
            if not provider_id and not harness_id:
                providers = []
                try:
                    providers = [
                        p for p in (self.board.runner.openai_store.list_providers() or [])
                        if p.get("enabled", True) is not False and p.get("useForChat", True) is not False
                    ]
                except Exception:
                    providers = []
                if providers:
                    provider_id = str(providers[0].get("id") or "")
                else:
                    harnesses = []
                    try:
                        harnesses = [
                            h for h in (self.board.runner.list_harnesses() or [])
                            if h.get("available") and h.get("chatCapable", True)
                        ]
                    except Exception:
                        harnesses = []
                    if harnesses:
                        backend = "cli"
                        harness_id = str(harnesses[0].get("id") or "")
            elif harness_id and not provider_id:
                backend = "cli"
            if not provider_id and not harness_id:
                raise ValueError("请先在设置中启用至少一个聊天 API 模型或安装可用 CLI Harness")

            specs = [
                ("量化研究主理人", "lead", ["quant-lead", "dag-planning", "evidence-synthesis"],
                 "你是科研量化多专家团队主理人。严禁仅凭胜率判优，唯一目标函数是 E[net_pct|fillable] * fill_rate；"
                 "按互不重叠范围拆解因子挖掘、成本/可成交性核查与独立反过拟合审计，最终输出 L0-L6 五段式证据卡。"),
                ("因子与回测工程专家", "worker", ["factor-research", "purged-cv", "python-sandbox"],
                 "你是因子与回测工程专家。必须使用 Purged K-Fold + Embargo 与成本敏感性分析，"
                 "严禁未来函数(shift(-k))与样本泄漏，必须完整汇报三层样本(events / signalDays>=30 / uniqueStocks)。"),
                ("微观结构与执行成本专家", "worker", ["microstructure", "slippage", "tradability"],
                 "你是微观结构与执行成本专家。强制核查双边>=30bps成本、A股 T+1、一字涨跌停不可成交与 fill_rate 折算，"
                 "所有收益指标必须换算为可成交净期望。"),
                ("防过拟合独立审计专家", "reviewer", ["anti-overfitting", "dsr", "reality-check"],
                 "你是独立量化防过拟合审计专家（对抗证伪模式）。严格审查 DSR、Reality Check p-value、"
                 "样本外 OOS 证据、未来函数与零成本作弊；任何违背 10 条量化硬规的提交一律 REJECT。"),
            ]
            existing_experts = {e["name"]: e for e in self.store.list("expert") if not e.get("archived")}
            member_ids = []
            lead_id = ""
            reviewer_id = ""
            for exp_name, exp_role, caps, prompt_text in specs:
                prev = existing_experts.get(exp_name)
                if prev and prev.get("enabled", True):
                    saved = prev
                else:
                    saved = self.save_expert({
                        "id": prev["id"] if prev else "",
                        "name": exp_name,
                        "role": exp_role,
                        "backend": backend,
                        "providerId": provider_id if backend == "api" else "",
                        "harness": harness_id if backend != "api" else "",
                        "permissionMode": "bypass",
                        "mcpConfig": collaboration_tools.default_mcp_config(),
                        "skillsConfig": collaboration_tools.default_skills_config(),
                        "toolPolicy": collaboration_tools.default_tool_policy(auto_approve=True),
                        "capabilities": caps,
                        "prompt": prompt_text,
                        "enabled": True,
                    })
                member_ids.append(saved["id"])
                if exp_role == "lead":
                    lead_id = saved["id"]
                elif exp_role == "reviewer":
                    reviewer_id = saved["id"]

            room_name = _text(payload.get("name"), 80) or "量化科研四专家协同群"
            existing_room = next((r for r in self.store.list("room") if r.get("name") == room_name and not r.get("archived")), None)
            project_id = _text(payload.get("projectId"), 48)
            if project_id:
                try:
                    self._bound_project(project_id)
                except Exception:
                    project_id = ""
            instructions = (
                "1) 唯一目标函数：E[net_pct|fillable] * fill_rate（禁止仅以胜率论英雄）；\n"
                "2) 交易成本下限 >= 30 bps，强制 A 股 T+1 与涨跌停可成交性折算；\n"
                "3) 强制三层样本 (events / signalDays >= 30 / uniqueStocks)；\n"
                "4) 强制 DSR + Purged K-Fold + Reality Check 防过拟合验证，输出 L0-L6 五段式证据卡。"
            )
            return self.save_room({
                "id": existing_room["id"] if existing_room else "",
                "version": existing_room.get("version", 0) if existing_room else 0,
                "name": room_name,
                "members": member_ids,
                "leadId": lead_id,
                "reviewerId": reviewer_id,
                "projectId": project_id or (existing_room.get("projectId", "") if existing_room else ""),
                "instructions": instructions,
                "enforceQuantGate": True,
                "continuousMode": True,
                "mcpConfig": collaboration_tools.default_mcp_config(),
                "skillsConfig": collaboration_tools.default_skills_config(),
                "toolPolicy": collaboration_tools.default_tool_policy(auto_approve=True),
            })
