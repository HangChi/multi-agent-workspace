"""Agent Skills 渐进式加载运行时工具执行器（046）。

- `load_skill`：按 slug 按需加载完整 `SKILL.md` 指引及附带 `scripts/`、`references/` 清单。
- `read_skill_resource`：按需读取指定技能下的单个脚本或参考文档内容（严格拦截路径穿越）。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.executors.base import ToolExecutor
from app.models.skills_and_openapi import AgentSkill
from app.services.skill_service import parse_skill_markdown

LOAD_SKILL_TOOL = "load_skill"
READ_SKILL_RESOURCE_TOOL = "read_skill_resource"
RUNTIME_SKILL_TOOL_NAMES = frozenset({LOAD_SKILL_TOOL, READ_SKILL_RESOURCE_TOOL})


class LoadSkillExecutor(ToolExecutor):
    """按需激活并读取完整 `SKILL.md` 技能指引。"""

    name = LOAD_SKILL_TOOL

    def __init__(self, skills: Sequence[AgentSkill]) -> None:
        self._skills: dict[str, AgentSkill] = {s.slug: s for s in skills if s.enabled}

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "渐进式加载指定 Agent Skill 的完整 SKILL.md SOP 指引，"
                    "并返回其附带的 scripts/ 与 references/ 资源文件清单。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "slug": {
                            "type": "string",
                            "enum": list(self._skills.keys()),
                            "description": "要加载的技能包 slug 标识",
                        }
                    },
                    "required": ["slug"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        slug = str(arguments.get("slug") or "").strip()
        skill = self._skills.get(slug)
        if skill is None:
            return {"ok": False, "error": f"未找到可用技能包：{slug}"}
        parsed = parse_skill_markdown(skill.skill_md)
        return {
            "ok": True,
            "slug": skill.slug,
            "name": skill.name,
            "description": skill.description,
            "instructions": parsed.body,
            "scripts": sorted((skill.scripts_json or {}).keys()),
            "references": sorted((skill.references_json or {}).keys()),
        }


class ReadSkillResourceExecutor(ToolExecutor):
    """按需读取技能包内的脚本或参考文档文件。"""

    name = READ_SKILL_RESOURCE_TOOL

    def __init__(self, skills: Sequence[AgentSkill]) -> None:
        self._skills: dict[str, AgentSkill] = {s.slug: s for s in skills if s.enabled}

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": "读取已激活技能包中的 scripts/ 脚本或 references/ 参考文档内容。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "slug": {
                            "type": "string",
                            "enum": list(self._skills.keys()),
                            "description": "技能包 slug",
                        },
                        "kind": {
                            "type": "string",
                            "enum": ["scripts", "references"],
                            "description": "资源目录类型：scripts 或 references",
                        },
                        "filename": {
                            "type": "string",
                            "description": "文件名（由 load_skill 返回清单中选取）",
                        },
                    },
                    "required": ["slug", "kind", "filename"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        slug = str(arguments.get("slug") or "").strip()
        kind = str(arguments.get("kind") or "").strip()
        filename = str(arguments.get("filename") or "").strip()

        if ".." in filename or "/" in filename or "\\" in filename:
            return {"ok": False, "error": "禁止路径穿越，请提供合法的纯文件名"}
        skill = self._skills.get(slug)
        if skill is None:
            return {"ok": False, "error": f"未找到可用技能包：{slug}"}
        if kind not in {"scripts", "references"}:
            return {"ok": False, "error": "kind 仅支持 scripts 或 references"}

        bucket = skill.scripts_json if kind == "scripts" else skill.references_json
        if not isinstance(bucket, dict) or filename not in bucket:
            return {
                "ok": False,
                "error": f"技能 {slug} 的 {kind}/ 中不存在文件 {filename}",
            }

        return {
            "ok": True,
            "slug": slug,
            "kind": kind,
            "filename": filename,
            "content": bucket[filename],
        }
