"""一等公民结构化人机提问工具：`ask_user`。

替代原先脆弱的纯文本魔术前缀 `__NEEDS_INPUT__`，让 Agent 通过标准 Function Calling
向用户发起带可选候选项、原因说明与自由文本开关的结构化追问，无缝衔接既有
`RunStatus.NEEDS_INPUT` 状态机与 `POST /runs/{id}/reply` 恢复通道。
"""

from __future__ import annotations

from typing import Any

from app.executors.base import ToolExecutor

ASK_USER_TOOL = "ask_user"


def build_pending_question(
    arguments: dict[str, Any], *, step_seq: int
) -> dict[str, Any]:
    """规范化并受界化 `ask_user` 工具参数，生成落库与 WS 推送用的 `pending_question` 结构。"""
    question = str(arguments.get("question") or "").strip()
    if not question:
        question = "请补充更多关键信息以便继续执行任务。"
    question = question[:2000]

    raw_options = arguments.get("options")
    options: list[str] = []
    if isinstance(raw_options, list):
        for item in raw_options[:8]:
            cleaned = str(item or "").strip()
            if cleaned and cleaned not in options:
                options.append(cleaned[:120])

    allow_free_text = (
        bool(arguments["allow_free_text"])
        if "allow_free_text" in arguments and arguments["allow_free_text"] is not None
        else True
    )
    reason = str(arguments.get("reason") or "").strip()[:500] or None

    return {
        "question": question,
        "options": options,
        "allow_free_text": allow_free_text,
        "reason": reason,
        "step_seq": step_seq,
    }


class AskUserExecutor(ToolExecutor):
    """结构化人机交互工具定义（实际挂起状态迁移由 ReActRunner 统一收口）。"""

    name = ASK_USER_TOOL

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "当缺少关键业务参数、存在多种方案需用户拍板、或需要人工补充信息时调用本工具。"
                    "系统会暂停当前运行并向用户展示你的结构化问题与候选项，待用户回复后自动续跑。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "question": {
                            "type": "string",
                            "description": "向用户提出的具体、清晰的问题",
                        },
                        "options": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选的快捷候选项列表（最多 8 项，供前端渲染按钮）",
                        },
                        "allow_free_text": {
                            "type": "boolean",
                            "description": "是否允许用户输入自定义文本回复（默认 true）",
                        },
                        "reason": {
                            "type": "string",
                            "description": "可选：说明为何需要该信息以及对后续步骤的影响",
                        },
                    },
                    "required": ["question"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        # 正常 ReActRunner 路径会在执行前拦截并挂起为 NEEDS_INPUT；此处仅作兜底返回
        return {
            "status": "needs_input",
            **build_pending_question(arguments, step_seq=0),
        }
