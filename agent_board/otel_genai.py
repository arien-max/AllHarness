"""OpenTelemetry GenAI semantic conventions OTLP/JSON exporter & cross-family model router.

Zero-dependency implementation:
1. W3C ``traceparent`` parsing/generation (``00-<trace_id>-<span_id>-<flags>``).
2. ``build_otlp_traces_payload``: exports ``trace_store`` + ``evidence_ledger`` +
   ``usage_telemetry`` spans in standard OTLP/JSON ``ExportTraceServiceRequest``
   format with ``gen_ai.system``, ``gen_ai.request.model``, ``gen_ai.operation.name``,
   ``gen_ai.agent.name``, ``gen_ai.usage.input_tokens``, ``gen_ai.usage.output_tokens``,
   and ``allharness.provenance``.
3. ``recommend_model_routing``: recommends an ``implementer`` and a strictly
   cross-family ``reviewer`` (``reviewer.family != implementer.family``) to
   prevent same-family blind spots.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import time
from typing import Any

from . import env_compat

_TRACEPARENT_RE = re.compile(r"^([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$", re.I)

_FAMILY_PROFILES: dict[str, dict[str, Any]] = {
    "claude-code": {"family": "anthropic", "system": "anthropic", "defaultModel": "claude-sonnet-4", "costTier": 3, "strengths": ("refactor", "implement", "independent_review")},
    "codex": {"family": "openai", "system": "openai", "defaultModel": "gpt-5-codex", "costTier": 3, "strengths": ("implement", "independent_review", "quant_audit")},
    "gemini-cli": {"family": "google", "system": "google", "defaultModel": "gemini-2.5-pro", "costTier": 2, "strengths": ("explore", "implement", "independent_review")},
    "opencode": {"family": "open", "system": "openai", "defaultModel": "opencode-default", "costTier": 1, "strengths": ("explore", "implement")},
    "deepseek-harness": {"family": "deepseek", "system": "deepseek", "defaultModel": "deepseek-chat", "costTier": 1, "strengths": ("explore", "quant_audit", "independent_review")},
    "devin": {"family": "cognition", "system": "cognition", "defaultModel": "devin-swe", "costTier": 3, "strengths": ("implement", "refactor", "quant_audit")},
}


def parse_traceparent(header: str) -> dict[str, str] | None:
    m = _TRACEPARENT_RE.match(str(header or "").strip())
    if not m:
        return None
    ver, trace_id, span_id, flags = m.group(1).lower(), m.group(2).lower(), m.group(3).lower(), m.group(4).lower()
    if trace_id == "0" * 32 or span_id == "0" * 16:
        return None
    return {"version": ver, "traceId": trace_id, "spanId": span_id, "flags": flags}


def make_traceparent(*, trace_id: str = "", span_id: str = "", sampled: bool = True) -> str:
    tid = trace_id if (len(trace_id) == 32 and all(c in "0123456789abcdef" for c in trace_id.lower())) else secrets.token_hex(16)
    sid = span_id if (len(span_id) == 16 and all(c in "0123456789abcdef" for c in span_id.lower())) else secrets.token_hex(8)
    return f"00-{tid.lower()}-{sid.lower()}-{'01' if sampled else '00'}"


def _attr_str(k: str, v: str) -> dict[str, Any]:
    return {"key": k, "value": {"stringValue": str(v)}}


def _attr_int(k: str, v: int) -> dict[str, Any]:
    return {"key": k, "value": {"intValue": str(int(v))}}


def _attr_bool(k: str, v: bool) -> dict[str, Any]:
    return {"key": k, "value": {"boolValue": bool(v)}}


def _infer_gen_ai_system(model_or_harness: str) -> str:
    low = str(model_or_harness or "").lower()
    if "claude" in low or "anthropic" in low:
        return "anthropic"
    if "gemini" in low or "google" in low:
        return "google"
    if "deepseek" in low:
        return "deepseek"
    if "qwen" in low or "dashscope" in low:
        return "alibaba"
    if "gpt" in low or "codex" in low or "o1" in low or "o3" in low or "o4" in low:
        return "openai"
    return "allharness"


def _hex_id(seed: str, length: int) -> str:
    return hashlib.sha256(seed.encode("utf-8", errors="ignore")).hexdigest()[:length]


def build_otlp_traces_payload(
    board: Any = None,
    *,
    project: str = "",
    limit: int = 50,
    service_name: str = "allharness-gateway",
) -> dict[str, Any]:
    """Build an OTLP/JSON ``ExportTraceServiceRequest`` payload with GenAI attributes."""
    spans: list[dict[str, Any]] = []
    cap = max(1, min(200, int(limit or 50)))

    if board is not None and hasattr(board, "storage"):
        try:
            from . import trace_store
            rows = trace_store.query_traces(board.storage, project=project, limit=cap).get("items") or []
        except Exception:
            rows = []
        for idx, row in enumerate(rows):
            run_id = str(row.get("runId") or row.get("id") or f"run-{idx}")
            trace_id = _hex_id(f"trace:{run_id}", 32)
            span_id = _hex_id(f"span:{run_id}", 16)
            start_ms = int(row.get("startedAtMs") or (time.time() * 1000))
            dur_ms = max(1, int(row.get("durationMs") or 100))
            model = str(row.get("model") or row.get("harness") or "unknown")
            agent = str(row.get("actorName") or row.get("agent") or "agent")
            spans.append({
                "traceId": trace_id,
                "spanId": span_id,
                "name": f"invoke_agent {agent}",
                "kind": 1,
                "startTimeUnixNano": str(start_ms * 1_000_000),
                "endTimeUnixNano": str((start_ms + dur_ms) * 1_000_000),
                "attributes": [
                    _attr_str("gen_ai.operation.name", "invoke_agent"),
                    _attr_str("gen_ai.system", _infer_gen_ai_system(model)),
                    _attr_str("gen_ai.request.model", model),
                    _attr_str("gen_ai.agent.name", agent),
                    _attr_int("gen_ai.usage.input_tokens", int(row.get("inputTokens") or 0)),
                    _attr_int("gen_ai.usage.output_tokens", int(row.get("outputTokens") or 0)),
                    _attr_str("allharness.project", str(row.get("project") or project or "default")),
                    _attr_str("allharness.provenance", str(row.get("provenance") or "agent_trace")),
                ],
                "status": {"code": 2 if str(row.get("status") or "").lower() in ("error", "failed") else 1},
            })

        try:
            from . import evidence_ledger
            verifs = evidence_ledger.list_verifications(board.storage, limit=cap)
        except Exception:
            verifs = []
        for idx, v in enumerate(verifs):
            vid = str(v.get("id") or idx)
            trace_id = _hex_id(f"task:{v.get('taskId', 0)}", 32)
            span_id = _hex_id(f"verify:{vid}", 16)
            ts_ms = int((float(v.get("createdAt") or time.time())) * 1000)
            dur_ms = max(1, int(v.get("durationMs") or 50))
            spans.append({
                "traceId": trace_id,
                "spanId": span_id,
                "name": f"execute_tool verification",
                "kind": 1,
                "startTimeUnixNano": str(ts_ms * 1_000_000),
                "endTimeUnixNano": str((ts_ms + dur_ms) * 1_000_000),
                "attributes": [
                    _attr_str("gen_ai.operation.name", "execute_tool"),
                    _attr_str("gen_ai.system", "allharness"),
                    _attr_str("gen_ai.agent.name", str(v.get("actor") or "operator")),
                    _attr_str("allharness.provenance", str(v.get("provenance") or "self_reported")),
                    _attr_bool("allharness.verification.passed", bool(v.get("passed"))),
                    _attr_int("allharness.task_id", int(v.get("taskId") or 0)),
                ],
                "status": {"code": 1 if v.get("passed") else 2},
            })

    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attr_str("service.name", service_name),
                        _attr_str("service.version", env_compat.VERSION),
                        _attr_str("telemetry.sdk.name", "allharness-stdlib-otel"),
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "allharness.genai", "version": env_compat.VERSION},
                        "spans": spans[:cap],
                    }
                ],
            }
        ]
    }


def _model_family(name: str) -> str:
    low = str(name or "").lower()
    if any(k in low for k in ("claude", "anthropic")):
        return "anthropic"
    if any(k in low for k in ("codex", "gpt", "openai", "o1", "o3", "o4")):
        return "openai"
    if any(k in low for k in ("gemini", "google")):
        return "google"
    if "deepseek" in low:
        return "deepseek"
    if "qwen" in low:
        return "qwen"
    if "devin" in low:
        return "cognition"
    return "open"


def recommend_model_routing(
    task_kind: str = "implement",
    *,
    available_harnesses: list[str] | None = None,
    board: Any = None,
) -> dict[str, Any]:
    """Recommend an implementer + strictly cross-family independent reviewer."""
    kind = str(task_kind or "implement").strip().lower()
    if kind not in ("explore", "implement", "refactor", "independent_review", "quant_audit"):
        kind = "implement"

    candidates = list(available_harnesses or _FAMILY_PROFILES.keys())
    scored: list[tuple[float, str, dict[str, Any]]] = []
    for hid in candidates:
        prof = _FAMILY_PROFILES.get(hid, {
            "family": _model_family(hid),
            "system": _infer_gen_ai_system(hid),
            "defaultModel": hid,
            "costTier": 2,
            "strengths": ("implement",),
        })
        score = 1.0
        if kind in prof.get("strengths", ()):
            score += 2.0
        if kind == "explore" and prof.get("costTier", 2) == 1:
            score += 1.2
        if kind in ("implement", "refactor") and prof.get("costTier", 2) >= 2:
            score += 0.6
        scored.append((score, hid, prof))

    scored.sort(key=lambda item: (-item[0], item[1]))
    if not scored:
        return {"ok": False, "error": "no candidate harnesses available"}

    _, impl_id, impl_prof = scored[0]
    impl_family = str(impl_prof.get("family") or _model_family(impl_id))

    # Pick the highest-scoring reviewer from a STRICTLY different model family
    rev_id, rev_prof = None, None
    for _sc, hid, prof in scored:
        fam = str(prof.get("family") or _model_family(hid))
        if fam != impl_family:
            rev_id, rev_prof = hid, prof
            break
    if rev_id is None:
        # Fallback to built-in cross-family profiles if caller passed single-family list
        for hid, prof in _FAMILY_PROFILES.items():
            if prof["family"] != impl_family:
                rev_id, rev_prof = hid, prof
                break
    if rev_id is None:
        rev_id, rev_prof = impl_id, impl_prof

    return {
        "ok": True,
        "taskKind": kind,
        "implementer": {
            "harness": impl_id,
            "family": impl_family,
            "model": impl_prof.get("defaultModel", impl_id),
            "costTier": impl_prof.get("costTier", 2),
        },
        "reviewer": {
            "harness": rev_id,
            "family": str(rev_prof.get("family") or _model_family(rev_id)),
            "model": rev_prof.get("defaultModel", rev_id),
            "costTier": rev_prof.get("costTier", 2),
        },
        "crossFamily": str(rev_prof.get("family") or _model_family(rev_id)) != impl_family,
        "rationale": f"Selected {impl_id} ({impl_family}) for '{kind}' paired with cross-family reviewer {rev_id} ({rev_prof.get('family')}) to eliminate correlated model blind spots.",
    }
