"""声明式 OpenAPI 操作运行时执行器（046）。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.executors.base import ToolExecutor
from app.models.skills_and_openapi import OpenAPIToolset
from app.services import openapi_tool_service


class OpenAPIOperationExecutor(ToolExecutor):
    """将单条 OpenAPI 操作包装为标准 `ToolExecutor`，供 ReActRunner 直接调用。"""

    def __init__(self, toolset: OpenAPIToolset, operation: dict[str, Any]) -> None:
        self._toolset = toolset
        self._operation = operation
        self.name = str(operation["tool_name"])

    def schema(self) -> dict[str, Any]:
        props: dict[str, Any] = {}
        required: list[str] = []
        for p in self._operation.get("parameters") or []:
            pname = str(p["name"])
            ptype = str(p.get("type") or "string")
            if ptype not in {
                "string",
                "integer",
                "number",
                "boolean",
                "array",
                "object",
            }:
                ptype = "string"
            props[pname] = {
                "type": ptype,
                "description": str(
                    p.get("description") or f"{p.get('in', 'query')} 参数"
                ),
            }
            if p.get("required"):
                required.append(pname)

        if self._operation.get("has_request_body"):
            body_schema = self._operation.get("request_body_schema")
            props["body"] = (
                body_schema
                if isinstance(body_schema, dict) and body_schema.get("type")
                else {"type": "object", "description": "JSON 请求体"}
            )

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    f"[OpenAPI:{self._toolset.name}] "
                    f"{self._operation['method']} {self._operation['path']} — "
                    f"{self._operation['summary']}"
                ),
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": required,
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return await openapi_tool_service.invoke_openapi_operation(
            self._toolset, self._operation, arguments
        )


def build_openapi_executors(
    toolsets: Sequence[OpenAPIToolset],
) -> dict[str, ToolExecutor]:
    """把用户已启用的 OpenAPI 工具集展开为 `{tool_name: OpenAPIOperationExecutor}`。"""
    executors: dict[str, ToolExecutor] = {}
    for ts in toolsets:
        if not ts.enabled:
            continue
        for op in ts.operations_json or []:
            if isinstance(op, dict) and op.get("tool_name"):
                ex = OpenAPIOperationExecutor(ts, op)
                executors[ex.name] = ex
    return executors
