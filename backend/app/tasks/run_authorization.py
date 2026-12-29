"""Run 执行期工具实时权限复核模块（从 execute_run.py 拆出，独立可审计）。

职责：
- 识别公开匿名发布端点（`published_endpoint_public`）并阻断高敏宿主能力；
- 每次工具调用前复核 Run 授权快照与 DB 最新状态（防止运行期间管理员已撤销的工具继续被调）。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.executors.a2a_tool import CALL_A2A_AGENT_TOOL
from app.executors.ask_user_tool import ASK_USER_TOOL
from app.executors.catalog import CATALOG
from app.executors.delegate_tool import DELEGATE_SPECIALIST_TOOL
from app.executors.knowledge import PROJECT_KNOWLEDGE_TOOL_NAME
from app.executors.memory_tools import RUNTIME_MEMORY_TOOL_NAMES
from app.executors.notification_tool import SEND_NOTIFICATION_TOOL
from app.executors.skill_tools import RUNTIME_SKILL_TOOL_NAMES
from app.executors.sql_tool import SQL_QUERY_TOOL
from app.executors.workspace_file_tools import RUNTIME_WORKSPACE_FILE_TOOL_NAMES
from app.models.agent import Agent
from app.models.run import Run
from app.models.tool import Tool
from app.services.tool_service import filter_grants

# 公开匿名发布端点严禁放行的宿主侧敏感能力
PUBLIC_ENDPOINT_BLOCKED_TOOLS: frozenset[str] = frozenset(
    {CALL_A2A_AGENT_TOOL, SQL_QUERY_TOOL, SEND_NOTIFICATION_TOOL}
)

# 由运行时根据上下文按需动态注入的一等公民只读/受控能力
RUNTIME_ALWAYS_ALLOWED_TOOLS: frozenset[str] = frozenset(
    {
        PROJECT_KNOWLEDGE_TOOL_NAME,
        DELEGATE_SPECIALIST_TOOL,
        CALL_A2A_AGENT_TOOL,
        ASK_USER_TOOL,
        SQL_QUERY_TOOL,
        SEND_NOTIFICATION_TOOL,
        *RUNTIME_MEMORY_TOOL_NAMES,
        *RUNTIME_SKILL_TOOL_NAMES,
        *RUNTIME_WORKSPACE_FILE_TOOL_NAMES,
    }
)


def _is_public_published_endpoint_run(run: Run) -> bool:
    return isinstance(run.result, dict) and bool(
        run.result.get("published_endpoint_public")
    )


async def _authorize_tool_now(
    db: AsyncSession,
    *,
    name: str,
    agent: Agent | None,
    run: Run,
    external_executors: dict[str, Any],
) -> bool:
    """**每一次调用前**复核工具此刻是否还有效。

    两条放行规则：
    - 外部工具直接放行：它自己的 `authorize_call` 会在每次 execute 前复核当前状态；
    - 其余内置工具要同时满足：在本次 Run 的授权快照里，且当前 DB 中仍未撤销或禁用。
    """
    if _is_public_published_endpoint_run(run) and (
        name in PUBLIC_ENDPOINT_BLOCKED_TOOLS or name.startswith("openapi_")
    ):
        return False
    if name in RUNTIME_ALWAYS_ALLOWED_TOOLS or name.startswith("openapi_"):
        return True
    if name in external_executors:
        return True
    if agent is None or name not in (run.tool_grants_snapshot or []):
        return False
    current_grants = (
        await db.execute(select(Agent.tools).where(Agent.id == agent.id))
    ).scalar_one_or_none() or []
    if name not in current_grants:
        return False
    tool_enabled = (
        await db.execute(
            select(Tool.name).where(
                Tool.name == name,
                Tool.enabled.is_(True),
                Tool.name.in_(CATALOG),
            )
        )
    ).scalar_one_or_none()
    return tool_enabled is not None and name in filter_grants(
        current_grants, [tool_enabled]
    )
