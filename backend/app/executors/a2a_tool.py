"""外部 A2A（Agent-to-Agent）智能体调用工具执行器（044）。

当用户注册并启用了至少一个外部 A2A Agent 时，Worker 自动向 ReActRunner 注入
`call_a2a_agent` 工具，使平台内 Agent 可以把子任务通过标准 A2A JSON-RPC 2.0
协议委派给外部异构 Agent（如 LangGraph / CrewAI / 外部团队智能体）并回收结果。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.executors.base import ToolExecutor
from app.models.open_ecosystem import ExternalA2AAgent
from app.services import external_a2a_service

CALL_A2A_AGENT_TOOL = "call_a2a_agent"


class A2AAgentExecutor(ToolExecutor):
    """通过标准 A2A 协议调用已注册的外部智能体。"""

    name = CALL_A2A_AGENT_TOOL

    def __init__(self, agents: Sequence[ExternalA2AAgent]) -> None:
        self._agents: dict[str, ExternalA2AAgent] = {a.name: a for a in agents}

    def schema(self) -> dict[str, Any]:
        names = list(self._agents.keys())
        roster = "; ".join(
            f"{a.name}（{a.description or a.base_url}）" for a in self._agents.values()
        )
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "通过标准 A2A（Agent-to-Agent）协议将子任务委派给已注册的外部智能体并获取回复。"
                    f"当前可用外部智能体：{roster}"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "agent_name": {
                            "type": "string",
                            "enum": names,
                            "description": "要调用的外部 A2A Agent 名称",
                        },
                        "message": {
                            "type": "string",
                            "description": "发送给外部智能体的明确任务指令与上下文",
                        },
                    },
                    "required": ["agent_name", "message"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        agent_name = str(arguments.get("agent_name") or "").strip()
        message = str(arguments.get("message") or "").strip()
        if not agent_name or agent_name not in self._agents:
            return {
                "ok": False,
                "error": f"未找到名为「{agent_name}」的已启用外部 A2A Agent",
            }
        if not message:
            return {"ok": False, "error": "发送给外部 A2A Agent 的任务消息不能为空"}

        target = self._agents[agent_name]
        try:
            outcome = await external_a2a_service.invoke_external_a2a(
                target, message=message
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"调用外部 A2A Agent 失败：{exc}"}

        if not outcome.get("ok"):
            return {
                "ok": False,
                "error": str(outcome.get("error") or "外部 A2A Agent 返回错误"),
            }
        return {
            "ok": True,
            "agent": agent_name,
            "task_id": outcome.get("task_id"),
            "state": outcome.get("state"),
            "output": outcome.get("output"),
        }
