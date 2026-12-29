"""发布端点服务（044）：将 Agent / Agent 组发布为 OpenAI 兼容与 A2A 协议服务。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import __version__
from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.audit import write_audit
from app.core.redis import get_redis
from app.models.open_ecosystem import ApiKey, PublishedEndpoint
from app.models.run import Run
from app.orchestrator.state_machine import RunStatus, transition
from app.schemas.open_ecosystem import (
    OpenAIChatCompletionRequest,
    PublishedEndpointCreate,
    PublishedEndpointUpdate,
)
from app.schemas.request import RequestCreate
from app.services import (
    agent_service,
    api_key_service,
    assignment_service,
    group_service,
    project_service,
    request_service,
)
from app.tasks import events as run_events

logger = structlog.get_logger(__name__)

_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "timeout"})


async def _validate_publish_target(
    db: AsyncSession,
    *,
    owner_id: str,
    target_type: str,
    target_id: str,
    project_id: str | None,
) -> None:
    if target_type == "agent":
        agent = await agent_service.get_agent(db, target_id, owner_id)
        if agent.status != "active":
            raise AppError("INVALID_INPUT", "归档 Agent 不可发布")
    elif target_type == "group":
        group = await group_service.get_group(db, target_id, owner_id)
        if group.status != "active":
            raise AppError("INVALID_INPUT", "归档组不可发布")
    else:
        raise AppError("INVALID_INPUT", "target_type 仅支持 agent|group")
    if project_id:
        await project_service.load_active_owned_project(db, project_id, owner_id)


async def list_endpoints(db: AsyncSession, *, owner_id: str) -> list[PublishedEndpoint]:
    rows = (
        (
            await db.execute(
                select(PublishedEndpoint)
                .where(PublishedEndpoint.owner_id == owner_id)
                .order_by(
                    PublishedEndpoint.created_at.desc(), PublishedEndpoint.id.desc()
                )
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def list_public_a2a_endpoints(db: AsyncSession) -> list[PublishedEndpoint]:
    rows = (
        (
            await db.execute(
                select(PublishedEndpoint)
                .where(
                    PublishedEndpoint.enabled.is_(True),
                    PublishedEndpoint.enable_a2a.is_(True),
                    PublishedEndpoint.require_auth.is_(False),
                )
                .order_by(PublishedEndpoint.created_at.desc())
                .limit(100)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def get_owned_endpoint(
    db: AsyncSession, *, endpoint_id: str, owner_id: str
) -> PublishedEndpoint:
    row = await db.get(PublishedEndpoint, endpoint_id)
    if row is None or row.owner_id != owner_id:
        raise_for_missing("published_endpoint")
    return row


async def get_endpoint_by_slug(db: AsyncSession, slug: str) -> PublishedEndpoint | None:
    return (
        await db.execute(
            select(PublishedEndpoint).where(PublishedEndpoint.slug == slug.strip())
        )
    ).scalar_one_or_none()


async def create_endpoint(
    db: AsyncSession, *, owner_id: str, payload: PublishedEndpointCreate
) -> PublishedEndpoint:
    await _validate_publish_target(
        db,
        owner_id=owner_id,
        target_type=payload.target_type,
        target_id=payload.target_id,
        project_id=payload.project_id,
    )
    existing = await get_endpoint_by_slug(db, payload.slug)
    if existing is not None:
        raise AppError("CONFLICT", f"发布标识 slug「{payload.slug}」已被占用")
    row = PublishedEndpoint(
        owner_id=owner_id,
        slug=payload.slug.strip(),
        name=payload.name.strip(),
        description=(payload.description or "").strip() or None,
        target_type=payload.target_type,
        target_id=payload.target_id,
        strategy=payload.strategy,
        project_id=payload.project_id,
        enable_openai=payload.enable_openai,
        enable_a2a=payload.enable_a2a,
        require_auth=payload.require_auth,
        rate_limit_rpm=payload.rate_limit_rpm,
        enabled=payload.enabled,
    )
    db.add(row)
    await db.flush()
    return row


async def update_endpoint(
    db: AsyncSession,
    *,
    endpoint_id: str,
    owner_id: str,
    payload: PublishedEndpointUpdate,
) -> PublishedEndpoint:
    row = await get_owned_endpoint(db, endpoint_id=endpoint_id, owner_id=owner_id)
    new_project_id = (
        None
        if payload.clear_project_id
        else (payload.project_id if payload.project_id is not None else row.project_id)
    )
    if payload.project_id is not None:
        await _validate_publish_target(
            db,
            owner_id=owner_id,
            target_type=row.target_type,
            target_id=row.target_id,
            project_id=new_project_id,
        )
    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.description is not None:
        row.description = payload.description.strip() or None
    if payload.strategy is not None:
        row.strategy = payload.strategy or None
    row.project_id = new_project_id
    if payload.enable_openai is not None:
        row.enable_openai = payload.enable_openai
    if payload.enable_a2a is not None:
        row.enable_a2a = payload.enable_a2a
    if payload.require_auth is not None:
        row.require_auth = payload.require_auth
    if payload.rate_limit_rpm is not None:
        row.rate_limit_rpm = payload.rate_limit_rpm
    if payload.enabled is not None:
        row.enabled = payload.enabled
    await db.flush()
    return row


async def delete_endpoint(db: AsyncSession, *, endpoint_id: str, owner_id: str) -> None:
    row = await get_owned_endpoint(db, endpoint_id=endpoint_id, owner_id=owner_id)
    await db.delete(row)
    await db.flush()


async def check_endpoint_rate_limit(endpoint: PublishedEndpoint) -> None:
    """按分钟窗口校验发布端点调用频率（Redis 不可用时 fail-open）。"""
    if os.getenv("TESTING") == "1":
        return
    try:
        redis = get_redis()
        minute_bucket = int(time.time() // 60)
        key = f"pub:rl:{endpoint.id}:{minute_bucket}"
        count = int(await redis.incr(key))
        if count == 1:
            await redis.expire(key, 90)
        if count > int(endpoint.rate_limit_rpm):
            raise AppError(
                "RATE_LIMITED",
                f"发布端点调用频率超出限制（{endpoint.rate_limit_rpm} req/min）",
            )
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("published_endpoint_rate_limit_skipped: %s", exc)


def model_id_for_endpoint(endpoint: PublishedEndpoint) -> str:
    return f"{endpoint.target_type}/{endpoint.slug}"


def extract_slug_from_model_id(model: str) -> str:
    clean = (model or "").strip()
    for prefix in ("agent/", "group/"):
        if clean.startswith(prefix):
            return clean[len(prefix) :]
    return clean


def extract_prompt_from_messages(messages: list[Any]) -> tuple[str, str]:
    """从 OpenAI messages 提取 `(title, description)`。"""
    lines: list[str] = []
    last_user = ""
    for msg in messages:
        role = str(
            getattr(msg, "role", None)
            or (msg.get("role") if isinstance(msg, dict) else "user")
        )
        content = (
            getattr(msg, "content", None)
            if not isinstance(msg, dict)
            else msg.get("content")
        )
        if isinstance(content, list):
            parts = [
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            ]
            text = "\n".join(p for p in parts if p)
        else:
            text = str(content or "")
        text = text.strip()
        if not text:
            continue
        lines.append(f"[{role}] {text}")
        if role == "user":
            last_user = text
    title_seed = (last_user or (lines[-1] if lines else "API Request")).splitlines()[0]
    title = title_seed[:180] or "API Request"
    description = "\n\n".join(lines) if len(lines) > 1 else (last_user or title)
    return title, description[:12_000]


def extract_run_answer(run: Run) -> str:
    if isinstance(run.result, dict):
        for key in ("answer", "summary", "output", "final_answer"):
            val = run.result.get(key)
            if isinstance(val, str) and val.strip():
                return val
        if run.result.get("structured_output") is not None:
            return json.dumps(run.result["structured_output"], ensure_ascii=False)
    if run.error:
        return f"执行失败：{run.error}"
    return f"任务已受理（run_id={run.id}，当前状态={run.status}）"


async def _enrich_parent_run_answer(db: AsyncSession, run: Run) -> None:
    """若编排父 Run（pipeline / fan_out / graph）自身 result 无 answer，回退聚合已完成子 Run 回答。"""
    if isinstance(run.result, dict) and any(
        isinstance(run.result.get(k), str) and run.result[k].strip()
        for k in ("answer", "summary", "output", "final_answer")
    ):
        return
    if not callable(getattr(db, "execute", None)):
        return
    children = (
        (
            await db.execute(
                select(Run)
                .where(Run.parent_run_id == run.id, Run.status == "completed")
                .order_by(Run.sequence.desc(), Run.finished_at.desc())
                .limit(5)
            )
        )
        .scalars()
        .all()
    )
    for child in children:
        if isinstance(child.result, dict):
            for key in ("answer", "summary", "output", "final_answer"):
                val = child.result.get(key)
                if isinstance(val, str) and val.strip():
                    run.result = {**(run.result or {}), "answer": val}
                    return


async def invoke_published_endpoint(
    db: AsyncSession,
    *,
    endpoint: PublishedEndpoint,
    title: str,
    description: str,
    caller_user_id: str | None,
    api_key: ApiKey | None,
    source_channel: str,
    wait_timeout_seconds: float = 0.0,
) -> Run:
    """统一执行已发布端点：配额与限流校验 → 建单 → 分配入队 → 可选等待终态。"""
    if not endpoint.enabled:
        raise AppError("FORBIDDEN", "该发布端点已停用")
    await check_endpoint_rate_limit(endpoint)
    await api_key_service.assert_api_key_quota(db, api_key)

    actor_id = caller_user_id or endpoint.owner_id
    req = await request_service.create_request(
        db,
        user_id=endpoint.owner_id,
        payload=RequestCreate(
            title=title[:200],
            description=description,
            priority="normal",
            project_id=endpoint.project_id,
        ),
    )
    parent_run_id, runs, strategy = await assignment_service.assign(
        db,
        request_id=req.id,
        user_id=endpoint.owner_id,
        assignee_type=endpoint.target_type,
        assignee_id=endpoint.target_id,
        strategy=endpoint.strategy,
    )
    # 标记来源发布端点与公开属性：用于 A2A 跨 Run 防越权与公开端点工具隔离
    endpoint_meta = {
        "published_endpoint_id": endpoint.id,
        "published_endpoint_public": not bool(endpoint.require_auth),
    }
    parent_run = await db.get(Run, parent_run_id)
    if parent_run is not None:
        parent_run.result = {**(parent_run.result or {}), **endpoint_meta}
    for r in runs:
        if isinstance(r, Run):
            r.result = {**(r.result or {}), **endpoint_meta}

    endpoint.call_count = int(endpoint.call_count or 0) + 1
    endpoint.last_called_at = datetime.now(UTC)
    await write_audit(
        db,
        user_id=actor_id,
        action=f"published_endpoint_{source_channel}_invoke",
        target_type="published_endpoint",
        target_id=endpoint.id,
        detail={
            "slug": endpoint.slug,
            "request_id": req.id,
            "run_id": parent_run_id,
            "api_key_id": api_key.id if api_key else None,
        },
    )
    await db.commit()
    await assignment_service.dispatch_assigned(runs, strategy=strategy)

    run = await db.get(Run, parent_run_id)
    assert run is not None

    # 测试环境或异步调用模式直接返回已入队的 Run
    if wait_timeout_seconds <= 0 or os.getenv("TESTING") == "1":
        return run

    # P0 高并发优化：在进入长时间等待前主动释放请求级 DB 会话回连接池，
    # 避免 30 个同步等待请求占满整个 uvicorn worker 的 PostgreSQL 连接池。
    if hasattr(db, "close"):
        await db.close()
    return await wait_for_run_terminal(
        parent_run_id,
        fallback_run=run,
        timeout_seconds=wait_timeout_seconds,
    )


async def _fetch_run_fresh(run_id: str) -> Run | None:
    """使用独立短事务读取最新 Run 并在终态时补齐父 Run 答案，用完立即归还连接。"""
    from app.core.db import SessionLocal

    async with SessionLocal() as fresh_db:
        row = await fresh_db.get(Run, run_id)
        if row is not None and (
            row.status in _TERMINAL_STATUSES or row.status == "needs_input"
        ):
            await _enrich_parent_run_answer(fresh_db, row)
        return row


async def wait_for_run_terminal(
    run_id: str,
    *,
    fallback_run: Run,
    timeout_seconds: float,
) -> Run:
    """通过 Redis Pub/Sub 等待 Run 进入终态/needs_input，零长连接占用 DB 连接池。

    先订阅频道再查一次 DB，消除「入队后秒完成导致漏消息」的竞态；
    若 Redis 不可用则降级为低频短连接轮询（每次查询完立即释放连接）。
    """
    from app.core.events import subscribe_run_events

    terminal_event_types = frozenset(
        {"run_completed", "run_failed", "run_cancelled", "run_timeout", "needs_input"}
    )
    done_evt = asyncio.Event()
    ready_evt = asyncio.Event()

    async def _on_event(payload: dict[str, Any]) -> None:
        ev_type = payload.get("type")
        if ev_type in terminal_event_types or (
            ev_type == "status_change"
            and payload.get("status") in (_TERMINAL_STATUSES | {"needs_input"})
        ):
            done_evt.set()

    async def _on_ready() -> None:
        ready_evt.set()

    sub_task = asyncio.create_task(
        subscribe_run_events(run_id, _on_event, on_ready=_on_ready)
    )
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    try:
        try:
            await asyncio.wait_for(ready_evt.wait(), timeout=min(2.0, timeout_seconds))
        except TimeoutError:
            pass

        # 订阅就绪后查一次库，防止极速完成错过事件
        current = await _fetch_run_fresh(run_id)
        if current is not None and (
            current.status in _TERMINAL_STATUSES or current.status == "needs_input"
        ):
            return current

        remaining = deadline - time.monotonic()
        if remaining > 0 and not sub_task.done():
            wait_done = asyncio.create_task(done_evt.wait())
            try:
                completed, _ = await asyncio.wait(
                    {wait_done, sub_task},
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                if not wait_done.done():
                    wait_done.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await wait_done

            # 若订阅异常断开但未超时，降级为 1s 间隔短连接轮询兜底
            if sub_task in completed and not done_evt.is_set():
                while time.monotonic() < deadline:
                    polled = await _fetch_run_fresh(run_id)
                    if polled is not None and (
                        polled.status in _TERMINAL_STATUSES
                        or polled.status == "needs_input"
                    ):
                        return polled
                    await asyncio.sleep(
                        min(1.0, max(0.05, deadline - time.monotonic()))
                    )
    finally:
        if not sub_task.done():
            sub_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sub_task

    final_run = await _fetch_run_fresh(run_id)
    return final_run if final_run is not None else fallback_run


def format_openai_completion(
    run: Run, *, model_id: str, prompt_text: str = ""
) -> dict[str, Any]:
    """将平台 Run 格式化为标准 OpenAI ChatCompletion JSON。"""
    answer = extract_run_answer(run)
    prompt_tokens = max(1, len(prompt_text) // 4)
    completion_tokens = max(1, len(answer) // 4)
    finish_reason = "stop" if run.status == "completed" else "length"
    return {
        "id": f"chatcmpl-{run.id}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model_id,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": answer},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
        "x_workbench": {
            "run_id": run.id,
            "request_id": run.request_id,
            "status": run.status,
            "cost_cents": run.cost_cents,
        },
    }


async def stream_openai_completion(run: Run, *, model_id: str) -> AsyncIterator[str]:
    """生成标准 OpenAI SSE 流（chunk + 终态 [DONE]）。"""
    created = int(time.time())
    completion_id = f"chatcmpl-{run.id}"
    answer = extract_run_answer(run)
    # 按段落/定长切片流式输出，确保客户端兼容增量消费
    chunk_size = 120
    first = True
    for i in range(0, max(1, len(answer)), chunk_size):
        piece = answer[i : i + chunk_size]
        delta: dict[str, Any] = {"content": piece}
        if first:
            delta["role"] = "assistant"
            first = False
        payload = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model_id,
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        }
        yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
    final_payload = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model_id,
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "x_workbench": {
            "run_id": run.id,
            "request_id": run.request_id,
            "status": run.status,
        },
    }
    yield f"data: {json.dumps(final_payload, ensure_ascii=False)}\n\n"
    yield "data: [DONE]\n\n"


async def stream_openai_live_completion(
    run: Run,
    *,
    model_id: str,
    wait_timeout_seconds: float = 30.0,
) -> AsyncIterator[str]:
    """真正基于 Redis Pub/Sub 的实时 OpenAI SSE 流式输出（不阻塞 DB 连接池）。

    - 已终态、异步模式（wait_timeout_seconds <= 0）或测试环境直接复用 `stream_openai_completion`；
    - 活跃执行中时实时订阅 `run:{run.id}`，将 `llm_delta(channel=content)` 即时下发给客户端；
    - 若未收到任何增量但已进入终态（如极速完成/编排父 Run），补发最终答案避免空响应。
    """
    if (
        wait_timeout_seconds <= 0
        or os.getenv("TESTING") == "1"
        or run.status in _TERMINAL_STATUSES
        or run.status == "needs_input"
    ):
        async for chunk in stream_openai_completion(run, model_id=model_id):
            yield chunk
        return

    from app.core.events import subscribe_run_events

    created = int(time.time())
    completion_id = f"chatcmpl-{run.id}"
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=512)
    ready_evt = asyncio.Event()
    terminal_event_types = frozenset(
        {"run_completed", "run_failed", "run_cancelled", "run_timeout", "needs_input"}
    )

    async def _on_event(payload: dict[str, Any]) -> None:
        ev_type = payload.get("type")
        if ev_type == "llm_delta" and payload.get("channel", "content") == "content":
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(payload)
        elif ev_type in terminal_event_types or (
            ev_type == "status_change"
            and payload.get("status") in (_TERMINAL_STATUSES | {"needs_input"})
        ):
            await queue.put(payload)

    async def _on_ready() -> None:
        ready_evt.set()

    sub_task = asyncio.create_task(
        subscribe_run_events(run.id, _on_event, on_ready=_on_ready)
    )
    emitted_any = False
    first = True
    deadline = time.monotonic() + wait_timeout_seconds
    final_run: Run = run

    try:
        try:
            await asyncio.wait_for(
                ready_evt.wait(), timeout=min(2.0, wait_timeout_seconds)
            )
        except TimeoutError:
            pass

        # 订阅就绪后检查是否已在订阅前完成
        checked = await _fetch_run_fresh(run.id)
        if checked is not None:
            final_run = checked
            if checked.status in _TERMINAL_STATUSES or checked.status == "needs_input":
                async for chunk in stream_openai_completion(checked, model_id=model_id):
                    yield chunk
                return

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                event = await asyncio.wait_for(queue.get(), timeout=min(1.0, remaining))
            except TimeoutError:
                if sub_task.done():
                    break
                continue
            if event is None:
                break
            ev_type = event.get("type")
            if ev_type == "llm_delta":
                delta_text = str(event.get("delta") or "")
                if not delta_text:
                    continue
                delta: dict[str, Any] = {"content": delta_text}
                if first:
                    delta["role"] = "assistant"
                    first = False
                emitted_any = True
                payload = {
                    "id": completion_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model_id,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                }
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            elif ev_type in terminal_event_types or ev_type == "status_change":
                break
    finally:
        if not sub_task.done():
            sub_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await sub_task

    refreshed = await _fetch_run_fresh(run.id)
    if refreshed is not None:
        final_run = refreshed

    if not emitted_any:
        async for chunk in stream_openai_completion(final_run, model_id=model_id):
            yield chunk
        return

    final_payload = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model_id,
        "choices": [
            {
                "index": 0,
                "delta": {},
                "finish_reason": "stop"
                if final_run.status == "completed"
                else "length",
            }
        ],
        "x_workbench": {
            "run_id": final_run.id,
            "request_id": final_run.request_id,
            "status": final_run.status,
        },
    }
    yield f"data: {json.dumps(final_payload, ensure_ascii=False)}\n\n"
    yield "data: [DONE]\n\n"


# ======================== A2A Protocol Server ========================


def build_agent_card(endpoint: PublishedEndpoint, *, base_url: str) -> dict[str, Any]:
    """构造符合 A2A（Agent-to-Agent）规范的 Agent Card（`.well-known/agent.json`）。"""
    origin = base_url.rstrip("/")
    return {
        "name": endpoint.name,
        "description": endpoint.description
        or f"Agent Workbench {endpoint.target_type}: {endpoint.slug}",
        "url": f"{origin}/api/v1/a2a/{endpoint.slug}/rpc",
        "version": __version__,
        "protocolVersion": "0.2.0",
        "provider": {
            "organization": "Multi-Agent Workspace",
            "url": origin,
        },
        "capabilities": {
            "streaming": endpoint.enable_openai,
            "pushNotifications": False,
            "stateTransitionHistory": True,
        },
        "authentication": {
            "schemes": ["Bearer", "ApiKey"] if endpoint.require_auth else [],
        },
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": [
            {
                "id": endpoint.slug,
                "name": endpoint.name,
                "description": endpoint.description
                or f"Execute {endpoint.target_type} workflow ({endpoint.strategy or 'default'})",
                "tags": [endpoint.target_type, endpoint.strategy or "default"],
            }
        ],
    }


def build_platform_agent_card(
    endpoints: list[PublishedEndpoint], *, base_url: str
) -> dict[str, Any]:
    """构造平台根级 `/.well-known/agent.json` 发现卡，汇总全部已开启 A2A 的发布端点。"""
    origin = base_url.rstrip("/")
    return {
        "name": "Multi-Agent Workspace",
        "description": "Self-hosted multi-agent orchestration platform supporting OpenAI-compatible and A2A protocols.",
        "url": f"{origin}/api/v1/a2a",
        "version": __version__,
        "protocolVersion": "0.2.0",
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "stateTransitionHistory": True,
        },
        "authentication": {"schemes": ["Bearer", "ApiKey"]},
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": [
            {
                "id": ep.slug,
                "name": ep.name,
                "description": ep.description or ep.name,
                "cardUrl": f"{origin}/api/v1/a2a/{ep.slug}/.well-known/agent.json",
                "rpcUrl": f"{origin}/api/v1/a2a/{ep.slug}/rpc",
            }
            for ep in endpoints
        ],
    }


def _a2a_state(run_status: str) -> str:
    return {
        "queued": "submitted",
        "running": "working",
        "retrying": "working",
        "needs_input": "input-required",
        "completed": "completed",
        "failed": "failed",
        "timeout": "failed",
        "cancelled": "canceled",
    }.get(run_status, "working")


def run_to_a2a_task(run: Run) -> dict[str, Any]:
    """把平台 Run 映射为标准 A2A Task 对象。"""
    answer = extract_run_answer(run)
    task: dict[str, Any] = {
        "id": run.id,
        "sessionId": run.request_id,
        "status": {
            "state": _a2a_state(run.status),
            "timestamp": (run.updated_at or datetime.now(UTC)).isoformat(),
        },
        "metadata": {
            "workbench_run_status": run.status,
            "request_id": run.request_id,
            "cost_cents": run.cost_cents,
        },
    }
    if run.status in {"completed", "failed", "timeout", "needs_input"}:
        task["artifacts"] = [
            {
                "name": "response",
                "parts": [{"type": "text", "text": answer}],
            }
        ]
    return task


def _extract_a2a_message_text(params: dict[str, Any]) -> str:
    msg = params.get("message")
    if isinstance(msg, dict):
        parts = msg.get("parts")
        if isinstance(parts, list):
            texts: list[str] = []
            for p in parts:
                if isinstance(p, dict) and p.get("text"):
                    texts.append(str(p["text"]))
                elif isinstance(p, dict) and p.get("data") is not None:
                    texts.append(json.dumps(p["data"], ensure_ascii=False))
            if texts:
                return "\n".join(texts)
        if msg.get("content"):
            return str(msg["content"])
    if params.get("input"):
        return str(params["input"])
    return ""


async def handle_a2a_rpc(
    db: AsyncSession,
    *,
    endpoint: PublishedEndpoint,
    rpc_id: str | int | None,
    method: str,
    params: dict[str, Any],
    caller_user_id: str | None,
    api_key: ApiKey | None,
) -> dict[str, Any]:
    """执行标准 A2A JSON-RPC 2.0 方法：`tasks/send`、`tasks/get`、`tasks/cancel`。"""
    if not endpoint.enable_a2a or not endpoint.enabled:
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "error": {"code": -32003, "message": "该端点未开启 A2A 服务或已停用"},
        }

    if method in {"tasks/send", "message/send"}:
        text = _extract_a2a_message_text(params).strip()
        if not text:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32602, "message": "缺少 message.parts 文本内容"},
            }
        title = f"[A2A:{endpoint.slug}] {text.splitlines()[0][:150]}"
        wait_s = float(params.get("wait_timeout_seconds") or 0.0)
        run = await invoke_published_endpoint(
            db,
            endpoint=endpoint,
            title=title,
            description=text,
            caller_user_id=caller_user_id,
            api_key=api_key,
            source_channel="a2a",
            wait_timeout_seconds=min(max(wait_s, 0.0), 120.0),
        )
        return {"jsonrpc": "2.0", "id": rpc_id, "result": run_to_a2a_task(run)}

    if method == "tasks/get":
        task_id = str(params.get("id") or "").strip()
        if not task_id:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32602, "message": "缺少任务 id"},
            }
        try:
            uuid.UUID(task_id)
        except ValueError:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32001, "message": "Task 不存在"},
            }
        fetched_run = await db.get(Run, task_id)
        if (
            fetched_run is None
            or fetched_run.owner_id != endpoint.owner_id
            or not isinstance(fetched_run.result, dict)
            or fetched_run.result.get("published_endpoint_id") != endpoint.id
        ):
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32001, "message": "Task 不存在"},
            }
        await _enrich_parent_run_answer(db, fetched_run)
        return {"jsonrpc": "2.0", "id": rpc_id, "result": run_to_a2a_task(fetched_run)}

    if method == "tasks/cancel":
        task_id = str(params.get("id") or "").strip()
        if not task_id:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32602, "message": "缺少任务 id"},
            }
        try:
            uuid.UUID(task_id)
        except ValueError:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32001, "message": "Task 不存在"},
            }
        cancel_run = await db.get(Run, task_id)
        if (
            cancel_run is None
            or cancel_run.owner_id != endpoint.owner_id
            or not isinstance(cancel_run.result, dict)
            or cancel_run.result.get("published_endpoint_id") != endpoint.id
        ):
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32001, "message": "Task 不存在"},
            }
        if cancel_run.status not in _TERMINAL_STATUSES:
            transition(
                cancel_run,
                RunStatus.CANCELLED,
                force=(cancel_run.status == RunStatus.RETRYING.value),
            )
            await write_audit(
                db,
                user_id=caller_user_id or endpoint.owner_id,
                action="a2a_task_cancel",
                target_type="run",
                target_id=cancel_run.id,
                detail={"slug": endpoint.slug},
            )
            await db.commit()
            try:
                run_events.mark_run_cancelled(cancel_run.id)
                run_events.status_change(cancel_run.id, "cancelled")
            except Exception as exc:  # noqa: BLE001
                logger.warning("a2a_cancel_event_failed: %s", exc)
        return {"jsonrpc": "2.0", "id": rpc_id, "result": run_to_a2a_task(cancel_run)}

    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32601, "message": f"不支持的 A2A 方法：{method}"},
    }


def parse_openai_request_to_prompt(
    payload: OpenAIChatCompletionRequest,
) -> tuple[str, str]:
    return extract_prompt_from_messages(payload.messages)
