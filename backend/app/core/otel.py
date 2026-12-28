"""零依赖 OpenTelemetry（GenAI SemConv）OTLP HTTP/JSON 导出器（045）。

设计原则（与 `core/sentry.py` 保持一致）：
1. 零强制外部依赖：不强绑 `opentelemetry-sdk`，直接按 OTLP/HTTP JSON 规范组装
   `resourceSpans`，可无缝对接 Grafana Tempo、Langfuse OTLP、Jaeger、Honeycomb 等。
2. 默认关闭、零开销：`OTEL_EXPORTER_OTLP_ENDPOINT` 留空时完全不发网络请求。
3. 失败开放（Fail-open）：导出超时或网络异常仅记 warning，绝不阻断或拖慢 Run 执行。
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog

from app import __version__
from app.core.config import settings
from app.schemas.eval_and_trace import RunTraceOut, TraceSpanOut

logger = structlog.get_logger(__name__)


def is_otel_enabled() -> bool:
    return bool((settings.otel_exporter_otlp_endpoint or "").strip())


def _hex_id(seed: str, length: int) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]


def _parse_otlp_headers(raw: str) -> dict[str, str]:
    headers: dict[str, str] = {"Content-Type": "application/json"}
    for part in (raw or "").split(","):
        item = part.strip()
        if "=" not in item:
            continue
        k, _, v = item.partition("=")
        k = k.strip()
        v = v.strip()
        if k and v:
            headers[k] = v
    return headers


def _otlp_attr(key: str, value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": str(value)[:500]}}


def _span_to_otlp(span: TraceSpanOut, *, root_start_ns: int) -> dict[str, Any]:
    start_ns = root_start_ns + max(0, span.offset_ms) * 1_000_000
    end_ns = start_ns + max(1, span.duration_ms) * 1_000_000

    raw_attrs: dict[str, Any] = {
        "aw.run.id": span.run_id,
        "aw.span.category": span.category,
        "aw.span.status": span.status,
        "aw.cost_cents": span.cost_cents,
    }
    if span.ttft_ms is not None:
        raw_attrs["aw.llm.ttft_ms"] = span.ttft_ms

    # OpenTelemetry GenAI Semantic Conventions
    if span.category == "llm":
        raw_attrs["gen_ai.operation.name"] = "chat"
        raw_attrs["gen_ai.system"] = "litellm"
        if span.attributes.get("model"):
            raw_attrs["gen_ai.request.model"] = span.attributes["model"]
        if span.attributes.get("prompt_tokens") is not None:
            raw_attrs["gen_ai.usage.input_tokens"] = span.attributes["prompt_tokens"]
        if span.attributes.get("completion_tokens") is not None:
            raw_attrs["gen_ai.usage.output_tokens"] = span.attributes[
                "completion_tokens"
            ]
    elif span.category in {"tool", "sandbox", "mcp"}:
        raw_attrs["gen_ai.operation.name"] = "execute_tool"
        if span.attributes.get("tool_name"):
            raw_attrs["gen_ai.tool.name"] = span.attributes["tool_name"]
    elif span.category == "run":
        raw_attrs["gen_ai.operation.name"] = "invoke_agent"
        if span.attributes.get("strategy"):
            raw_attrs["aw.run.strategy"] = span.attributes["strategy"]

    for k, v in span.attributes.items():
        if k not in raw_attrs and isinstance(v, (str, int, float, bool)):
            raw_attrs[f"aw.attr.{k}"] = v

    attrs = [a for k, v in raw_attrs.items() if (a := _otlp_attr(k, v)) is not None]
    status_code = 2 if span.status in {"failed", "timeout"} else 1
    out: dict[str, Any] = {
        "traceId": _hex_id(span.trace_id, 32),
        "spanId": _hex_id(span.span_id, 16),
        "name": span.name,
        "kind": 1,  # SPAN_KIND_INTERNAL
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(end_ns),
        "attributes": attrs,
        "status": {"code": status_code},
    }
    if span.parent_span_id:
        out["parentSpanId"] = _hex_id(span.parent_span_id, 16)
    return out


def build_otlp_payload(
    trace: RunTraceOut, *, root_started_at: datetime | None = None
) -> dict[str, Any]:
    """将平台 RunTraceOut 转换为标准 OTLP/HTTP JSON `resourceSpans` 载荷。"""
    base_dt = root_started_at or datetime.now(UTC)
    if base_dt.tzinfo is None:
        base_dt = base_dt.replace(tzinfo=UTC)
    root_start_ns = int(base_dt.timestamp() * 1_000_000_000)

    otlp_spans = [_span_to_otlp(s, root_start_ns=root_start_ns) for s in trace.spans]
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {
                            "key": "service.name",
                            "value": {"stringValue": settings.otel_service_name},
                        },
                        {
                            "key": "service.version",
                            "value": {"stringValue": __version__},
                        },
                        {
                            "key": "deployment.environment",
                            "value": {"stringValue": settings.app_env},
                        },
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {
                            "name": "agent-workbench.orchestrator",
                            "version": __version__,
                        },
                        "spans": otlp_spans,
                    }
                ],
            }
        ]
    }


async def export_trace_otlp(
    trace: RunTraceOut, *, root_started_at: datetime | None = None
) -> bool:
    """将 RunTrace 异步推送至配置的 OTLP HTTP 接收端（未配置直接返回 False）。"""
    endpoint = (settings.otel_exporter_otlp_endpoint or "").strip()
    if not endpoint:
        return False
    url = (
        endpoint
        if endpoint.endswith("/v1/traces")
        else f"{endpoint.rstrip('/')}/v1/traces"
    )
    payload = build_otlp_payload(trace, root_started_at=root_started_at)
    headers = _parse_otlp_headers(settings.otel_exporter_otlp_headers)
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url, json=payload, headers=headers)
            if resp.status_code >= 400:
                logger.warning(
                    "otel_otlp_export_http_error",
                    status_code=resp.status_code,
                    root_run_id=trace.root_run_id,
                )
                return False
        return True
    except Exception as exc:  # noqa: BLE001 - 观测导出永不阻断主链路
        logger.warning(
            "otel_otlp_export_failed",
            error=str(exc)[:200],
            root_run_id=trace.root_run_id,
        )
        return False
