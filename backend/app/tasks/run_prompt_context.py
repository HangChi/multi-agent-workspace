"""Run 提示词上下文组装、附件预览、前置依赖汇总与上游阶段制品加载模块（从 execute_run.py 拆出）。"""

from __future__ import annotations

import base64
import os
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.executors.sandbox_client import INPUT_DIR, UPSTREAM_DIR
from app.models.agent import Agent
from app.models.artifact import Artifact
from app.models.request import Request
from app.models.request_dependency import RequestDependency
from app.models.run import Run
from app.orchestrator.graph_engine import build_graph_upstream_context
from app.services import artifact_service
from app.services.artifact_service import (
    LoadedAttachment,
    LoadedUpstreamArtifact,
    UpstreamArtifactRef,
)
from app.services.document_parser import extract_document_preview

_INLINE_FILE_CHAR_CAP = 8_000
_INLINE_TOTAL_CHAR_CAP = 24_000
_IMAGE_MAX_BYTES = 5 * 1024 * 1024
_IMAGE_MAX_COUNT = 4
_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
_TEXT_MIMES = frozenset(
    {
        "application/json",
        "application/xml",
        "application/javascript",
        "application/x-yaml",
        "application/yaml",
        "application/sql",
    }
)
_TEXT_EXTS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".csv",
        ".tsv",
        ".json",
        ".yaml",
        ".yml",
        ".xml",
        ".html",
        ".css",
        ".js",
        ".ts",
        ".tsx",
        ".py",
        ".sh",
        ".sql",
        ".log",
        ".ini",
        ".toml",
        ".cfg",
    }
)

_DEP_ITEM_CHAR_CAP = 4_000
_DEP_TOTAL_CHAR_CAP = 12_000
_UPSTREAM_FILE_CHAR_CAP = 6_000
_UPSTREAM_TOTAL_CHAR_CAP = 16_000


def _bound_head_tail(text: str, cap: int) -> str:
    """超长上游文本保留头 1/3 + 尾 2/3（结论通常在末尾），防止上下文无限膨胀。"""
    cleaned = text.strip()
    if len(cleaned) <= cap:
        return cleaned
    head = max(200, cap // 3)
    tail = max(400, cap - head - 40)
    return (
        f"{cleaned[:head]}\n\n…（中间省略 {len(cleaned) - head - tail} 字符）…\n\n"
        f"{cleaned[-tail:]}"
    )


def _request_text(request: Any) -> str:
    """拼需求文本（标题 + 描述 + 期望产出）。"""
    parts = [request.title]
    if request.description:
        parts.append(request.description)
    if request.expected_output:
        parts.append(f"期望产出：{request.expected_output}")
    return "\n".join(parts)


def _is_inline_text_attachment(filename: str, mime: str) -> bool:
    lowered_mime = mime.lower().split(";", 1)[0].strip()
    if lowered_mime.startswith("text/") or lowered_mime in _TEXT_MIMES:
        return True
    _, ext = os.path.splitext(filename.lower())
    return ext in _TEXT_EXTS


def _build_request_prompt_and_parts(
    request: Any,
    loaded_attachments: Sequence[LoadedAttachment] = (),
    *,
    has_sandbox: bool = False,
) -> tuple[str, list[dict[str, Any]] | None]:
    """拼接带需求附件清单、受界文本预览的提示词，并在存在图片附件时构造多模态消息块。"""
    base_text = _request_text(request)
    if not loaded_attachments:
        return base_text, None

    manifest_lines = ["## 需求附件"]
    if has_sandbox:
        manifest_lines.append(
            f"以下附件已只读挂载至沙箱 `{INPUT_DIR}/` 目录（导出新产物请写入 `/workspace/output/`）："
        )
    for att in loaded_attachments:
        if att.available:
            loc = (
                f"，沙箱路径：`{INPUT_DIR}/{att.resolved_name}`" if has_sandbox else ""
            )
            manifest_lines.append(
                f"- `{att.resolved_name}`（类型：{att.mime}，大小：{att.size} B，状态：可用{loc}）"
            )
        else:
            reason = f"：{att.error}" if att.error else ""
            manifest_lines.append(
                f"- `{att.resolved_name}`（类型：{att.mime}，大小：{att.size} B，状态：不可用{reason}）"
            )

    preview_blocks: list[str] = []
    remaining_budget = _INLINE_TOTAL_CHAR_CAP
    for att in loaded_attachments:
        if not att.available or att.data is None or remaining_budget <= 0:
            continue
        cap = min(_INLINE_FILE_CHAR_CAP, remaining_budget)
        decoded: str | None = None
        if _is_inline_text_attachment(att.resolved_name, att.mime):
            if b"\x00" not in att.data[:4096]:
                decoded = att.data.decode("utf-8", errors="replace")
        else:
            decoded = extract_document_preview(
                att.resolved_name, att.mime, att.data, max_chars=cap + 1
            )
        if not decoded:
            continue
        truncated = len(decoded) > cap
        snippet = decoded[:cap]
        remaining_budget -= len(snippet)
        trunc_note = ""
        if truncated:
            loc_hint = (
                f"，完整文件位于 {INPUT_DIR}/{att.resolved_name}" if has_sandbox else ""
            )
            trunc_note = f"\n（内容较长已截断预览{loc_hint}）"
        preview_blocks.append(
            f"### 附件预览：`{att.resolved_name}`\n```\n{snippet}\n```{trunc_note}"
        )

    prompt = "\n\n".join([base_text, "\n".join(manifest_lines), *preview_blocks])

    image_parts: list[dict[str, Any]] = []
    for att in loaded_attachments:
        if len(image_parts) >= _IMAGE_MAX_COUNT:
            break
        lowered_mime = att.mime.lower().split(";", 1)[0].strip()
        if (
            att.available
            and att.data is not None
            and lowered_mime in _IMAGE_MIMES
            and len(att.data) <= _IMAGE_MAX_BYTES
        ):
            encoded = base64.b64encode(att.data).decode("ascii")
            image_parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{lowered_mime};base64,{encoded}"},
                }
            )

    if image_parts:
        return prompt, [{"type": "text", "text": prompt}, *image_parts]
    return prompt, None


def _format_dependency_context_summary(items: Sequence[tuple[str, str]]) -> str:
    """将已完成前置依赖需求的产出拼装为受界上下文摘要（032）。"""
    if not items:
        return ""
    lines = ["## 前置依赖需求产出摘要（请结合以下前置需求结论开展当前任务）"]
    remaining = _DEP_TOTAL_CHAR_CAP
    for idx, (title, raw_answer) in enumerate(items, start=1):
        if remaining <= 0:
            break
        cleaned = raw_answer.strip()
        if not cleaned:
            continue
        cap = min(_DEP_ITEM_CHAR_CAP, remaining)
        truncated = len(cleaned) > cap
        snippet = cleaned[:cap]
        remaining -= len(snippet)
        suffix = "…（已截断）" if truncated else ""
        lines.append(f"### 前置需求 {idx}：{title}\n{snippet}{suffix}")
    return "\n\n".join(lines) if len(lines) > 1 else ""


async def _extract_request_latest_output(
    db: AsyncSession, dep_request_id: str
) -> str | None:
    """提取某条已完成需求的最新有效产出文本（兼容单 Agent / router / map_reduce / pipeline / fan_out）。"""
    root_run = (
        (
            await db.execute(
                select(Run)
                .where(
                    Run.request_id == dep_request_id,
                    Run.parent_run_id.is_(None),
                    Run.status == "completed",
                )
                .order_by(Run.finished_at.desc(), Run.created_at.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    if root_run is None:
        return None

    if isinstance(root_run.result, dict):
        top_answer = root_run.result.get("answer")
        if isinstance(top_answer, str) and top_answer.strip():
            return top_answer.strip()

    child_rows = (
        await db.execute(
            select(Run, Agent.name)
            .outerjoin(Agent, Agent.id == Run.assignee_id)
            .where(
                Run.parent_run_id == root_run.id,
                Run.status == "completed",
            )
            .order_by(Run.sequence.asc(), Run.created_at.asc(), Run.id.asc())
        )
    ).all()
    if not child_rows:
        return None

    if root_run.strategy == "pipeline":
        last_child, _ = child_rows[-1]
        if isinstance(last_child.result, dict):
            ans = last_child.result.get("answer")
            if isinstance(ans, str) and ans.strip():
                return ans.strip()
        return None

    parts: list[str] = []
    for idx, (child_run, agent_name) in enumerate(child_rows, start=1):
        if not isinstance(child_run.result, dict):
            continue
        ans = child_run.result.get("answer")
        if isinstance(ans, str) and ans.strip():
            label = str(agent_name or f"成员 #{idx}")
            parts.append(f"[{label}] {ans.strip()}")
    return "\n\n".join(parts) if parts else None


async def _load_dependency_context_summary(
    db: AsyncSession, request_id: str
) -> str | None:
    """查询当前需求的全部已完成前置依赖需求并汇总其最新产出摘要（032）。"""
    rows = (
        (
            await db.execute(
                select(Request)
                .join(
                    RequestDependency,
                    RequestDependency.dependency_id == Request.id,
                )
                .where(
                    RequestDependency.request_id == request_id,
                    Request.status == "completed",
                )
                .order_by(
                    RequestDependency.created_at.asc(),
                    RequestDependency.id.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return None

    collected: list[tuple[str, str]] = []
    for dep_req in rows:
        answer = await _extract_request_latest_output(db, dep_req.id)
        if answer:
            collected.append((dep_req.title, answer))
    formatted = _format_dependency_context_summary(collected)
    return formatted or None


def _build_upstream_artifacts_section(
    loaded_upstream: Sequence[LoadedUpstreamArtifact],
    *,
    has_sandbox: bool,
) -> str:
    """拼装工作流上游阶段产出制品清单与受界文本预览（032）。"""
    if not loaded_upstream:
        return ""

    manifest_lines = ["## 上游阶段产出制品"]
    if has_sandbox:
        manifest_lines.append(
            f"以下上游阶段文件已只读挂载至沙箱 `{UPSTREAM_DIR}/` 目录（如需生成新交付物请写入 `/workspace/output/`）："
        )
    for item in loaded_upstream:
        if item.available:
            loc = (
                f"，沙箱路径：`{UPSTREAM_DIR}/{item.resolved_name}`"
                if has_sandbox
                else ""
            )
            manifest_lines.append(
                f"- `{item.resolved_name}`（来源：{item.source_label}，类型：{item.mime}，大小：{item.size} B，状态：可用{loc}）"
            )
        else:
            reason = f"：{item.error}" if item.error else ""
            manifest_lines.append(
                f"- `{item.resolved_name}`（来源：{item.source_label}，类型：{item.mime}，大小：{item.size} B，状态：不可用{reason}）"
            )

    preview_blocks: list[str] = []
    remaining_budget = _UPSTREAM_TOTAL_CHAR_CAP
    for item in loaded_upstream:
        if not item.available or item.data is None or remaining_budget <= 0:
            continue
        cap = min(_UPSTREAM_FILE_CHAR_CAP, remaining_budget)
        decoded: str | None = None
        if _is_inline_text_attachment(item.resolved_name, item.mime):
            if b"\x00" not in item.data[:4096]:
                decoded = item.data.decode("utf-8", errors="replace")
        else:
            decoded = extract_document_preview(
                item.resolved_name, item.mime, item.data, max_chars=cap + 1
            )
        if not decoded:
            continue
        truncated = len(decoded) > cap
        snippet = decoded[:cap]
        remaining_budget -= len(snippet)
        trunc_note = ""
        if truncated:
            loc_hint = (
                f"，完整文件位于 {UPSTREAM_DIR}/{item.resolved_name}"
                if has_sandbox
                else ""
            )
            trunc_note = f"\n（内容较长已截断预览{loc_hint}）"
        preview_blocks.append(
            f"### 上游制品预览：`{item.resolved_name}`（来源：{item.source_label}）\n"
            f"```\n{snippet}\n```{trunc_note}"
        )

    return "\n\n".join(["\n".join(manifest_lines), *preview_blocks])


async def _load_upstream_stage_artifacts(
    db: AsyncSession, run: Run
) -> list[LoadedUpstreamArtifact]:
    """加载 pipeline 前序阶段（sequence < run.sequence）或 map_reduce 并行分支（sequence == 1）产出的制品。"""
    if not run.parent_run_id:
        return []
    if run.strategy == "pipeline" and run.sequence > 1:
        stage_rows = (
            await db.execute(
                select(Run, Agent.name)
                .outerjoin(Agent, Agent.id == Run.assignee_id)
                .where(
                    Run.parent_run_id == run.parent_run_id,
                    Run.sequence < run.sequence,
                )
                .order_by(Run.sequence.asc(), Run.created_at.asc(), Run.id.asc())
            )
        ).all()
        source_by_run: dict[str, str] = {}
        ordered_run_ids: list[str] = []
        for stage_run, agent_name in stage_rows:
            ordered_run_ids.append(stage_run.id)
            label_agent = f"（{agent_name}）" if agent_name else ""
            source_by_run[stage_run.id] = f"第 {stage_run.sequence} 阶段{label_agent}"
    elif run.strategy == "map_reduce" and run.sequence == 2:
        branch_rows = (
            await db.execute(
                select(Run, Agent.name)
                .outerjoin(Agent, Agent.id == Run.assignee_id)
                .where(
                    Run.parent_run_id == run.parent_run_id,
                    Run.sequence == 1,
                )
                .order_by(Run.created_at.asc(), Run.id.asc())
            )
        ).all()
        source_by_run = {}
        ordered_run_ids = []
        for idx, (branch_run, agent_name) in enumerate(branch_rows, start=1):
            ordered_run_ids.append(branch_run.id)
            label_agent = f"（{agent_name}）" if agent_name else ""
            source_by_run[branch_run.id] = f"并行分支 #{idx}{label_agent}"
    elif run.strategy == "graph" and run.sequence > 1:
        _ctx_text, artifact_sources = await build_graph_upstream_context(db, run)
        source_by_run = {}
        ordered_run_ids = []
        for up_run_id, source_title in artifact_sources:
            ordered_run_ids.append(up_run_id)
            source_by_run[up_run_id] = source_title
    else:
        return []

    if not ordered_run_ids:
        return []

    artifacts = (
        (
            await db.execute(
                select(Artifact)
                .where(Artifact.run_id.in_(ordered_run_ids))
                .order_by(Artifact.created_at.asc(), Artifact.id.asc())
            )
        )
        .scalars()
        .all()
    )
    if not artifacts:
        return []

    order_index = {rid: pos for pos, rid in enumerate(ordered_run_ids)}
    sorted_artifacts = sorted(
        artifacts,
        key=lambda art: (order_index.get(art.run_id, 0), art.created_at, art.id),
    )
    refs = [
        UpstreamArtifactRef(
            artifact_id=art.id,
            object_key=art.object_key,
            filename=art.filename,
            mime_type=art.mime_type,
            size_bytes=int(art.size_bytes or 0),
            source_label=source_by_run.get(art.run_id, "上游阶段"),
        )
        for art in sorted_artifacts
    ]
    return await artifact_service.load_upstream_artifacts_async(refs)
