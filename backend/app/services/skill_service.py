"""Agent Skills（`SKILL.md`）解析、资源校验与渐进式加载服务（046）。

遵循 `agentskills.io` 规范：
- 技能包由 `SKILL.md`（可选 YAML frontmatter `name`/`description`/`tags` + Markdown SOP 正文）、
  可选 `scripts/` 辅助脚本与 `references/` 参考文档组成；
- 启动时只向系统提示词注入极轻量的元数据目录（Discovery）；
- Agent 命中任务后，按需调用 `load_skill` 与 `read_skill_resource` 渐进式加载正文与资源。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

import yaml
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.models.skills_and_openapi import AgentSkill
from app.schemas.skills_and_openapi import AgentSkillCreate, AgentSkillUpdate

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n(.*))?\Z", re.DOTALL)
_SAFE_FILENAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}$")
_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_MAX_RESOURCE_FILES = 20
_MAX_RESOURCE_CHARS = 32_000


@dataclass(frozen=True)
class ParsedSkillMarkdown:
    name: str | None
    description: str | None
    tags: list[str]
    body: str


def parse_skill_markdown(raw_md: str) -> ParsedSkillMarkdown:
    """解析带可选 YAML frontmatter 的 `SKILL.md`。"""
    text = (raw_md or "").strip()
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return ParsedSkillMarkdown(name=None, description=None, tags=[], body=text)

    fm_raw, body = match.group(1), (match.group(2) or "").strip()
    try:
        meta = yaml.safe_load(fm_raw)
    except yaml.YAMLError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}

    name = str(meta.get("name") or "").strip() or None
    description = str(meta.get("description") or "").strip() or None
    raw_tags = meta.get("tags")
    tags: list[str] = []
    if isinstance(raw_tags, list):
        tags = [str(t).strip()[:40] for t in raw_tags if str(t).strip()][:12]
    elif isinstance(raw_tags, str):
        tags = [t.strip()[:40] for t in raw_tags.split(",") if t.strip()][:12]
    return ParsedSkillMarkdown(
        name=name, description=description, tags=tags, body=body or text
    )


def slugify_skill(raw: str) -> str:
    base = _SLUG_RE.sub("-", (raw or "").strip().lower()).strip("-_")
    if len(base) < 2:
        base = "skill"
    return base[:80]


def validate_resource_map(
    resources: dict[str, str] | None, *, label: str
) -> dict[str, str]:
    """校验 `scripts/` 或 `references/` 映射，严格拦截路径穿越与超大内容。"""
    if not resources:
        return {}
    if len(resources) > _MAX_RESOURCE_FILES:
        raise AppError(
            "INVALID_INPUT", f"{label} 最多包含 {_MAX_RESOURCE_FILES} 个文件"
        )
    cleaned: dict[str, str] = {}
    for raw_name, content in resources.items():
        fname = (raw_name or "").strip()
        if not fname or ".." in fname or "/" in fname or "\\" in fname:
            raise AppError(
                "INVALID_INPUT", f"{label} 文件名不合法（禁止路径穿越）：{raw_name!r}"
            )
        if not _SAFE_FILENAME_RE.match(fname):
            raise AppError("INVALID_INPUT", f"{label} 文件名格式非法：{fname!r}")
        body = str(content or "")
        if len(body) > _MAX_RESOURCE_CHARS:
            raise AppError(
                "INVALID_INPUT",
                f"{label} 文件「{fname}」超出单文件 {_MAX_RESOURCE_CHARS} 字符上限",
            )
        cleaned[fname] = body
    return cleaned


def format_skills_discovery_catalog(skills: Sequence[AgentSkill]) -> str:
    """生成注入系统提示词的极轻量技能发现目录（仅含 slug/name/description）。"""
    enabled = [s for s in skills if s.enabled]
    if not enabled:
        return ""
    lines = [
        "## 可用技能包（Agent Skills · 渐进式加载）",
        "以下为当前可用的专业 SOP 技能目录。遇到匹配任务时，请先调用 `load_skill` 工具读取完整 `SKILL.md` 指引，需要脚本或参考资料时再调用 `read_skill_resource`：",
    ]
    for sk in enabled[:40]:
        tag_str = f" [{' / '.join(sk.tags[:4])}]" if sk.tags else ""
        lines.append(f"- `{sk.slug}`（{sk.name}）{tag_str}：{sk.description}")
    return "\n".join(lines)


async def list_visible_skills(
    db: AsyncSession, *, user_id: str, enabled_only: bool = False
) -> list[AgentSkill]:
    """查询用户可见的技能包：本人创建 ∪ 团队共享（`visibility='team'`）。"""
    stmt = select(AgentSkill).where(
        or_(AgentSkill.owner_id == user_id, AgentSkill.visibility == "team")
    )
    if enabled_only:
        stmt = stmt.where(AgentSkill.enabled.is_(True))
    stmt = stmt.order_by(AgentSkill.updated_at.desc(), AgentSkill.id.desc())
    return list((await db.execute(stmt)).scalars().all())


async def get_owned_skill(
    db: AsyncSession, *, skill_id: str, owner_id: str
) -> AgentSkill:
    row = await db.get(AgentSkill, skill_id)
    if row is None or row.owner_id != owner_id:
        raise_for_missing("agent_skill")
    return row


async def create_skill(
    db: AsyncSession, *, owner_id: str, payload: AgentSkillCreate
) -> AgentSkill:
    parsed = parse_skill_markdown(payload.skill_md)
    name = (payload.name or parsed.name or "").strip()
    if not name:
        raise AppError(
            "INVALID_INPUT", "请在表单或 SKILL.md frontmatter 中提供技能名称"
        )
    description = (payload.description or parsed.description or name).strip()[:500]
    slug = (payload.slug or slugify_skill(name)).strip()
    dup = (
        await db.execute(
            select(AgentSkill).where(
                AgentSkill.owner_id == owner_id, AgentSkill.slug == slug
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise AppError("CONFLICT", f"技能标识「{slug}」已存在")

    scripts = validate_resource_map(payload.scripts, label="scripts")
    references = validate_resource_map(payload.references, label="references")
    tags = list(dict.fromkeys([*(payload.tags or []), *parsed.tags]))[:12]

    row = AgentSkill(
        owner_id=owner_id,
        slug=slug,
        name=name[:120],
        description=description,
        visibility=payload.visibility,
        skill_md=payload.skill_md.strip(),
        scripts_json=scripts,
        references_json=references,
        tags=tags,
        enabled=payload.enabled,
    )
    db.add(row)
    await db.flush()
    return row


async def update_skill(
    db: AsyncSession, *, skill_id: str, owner_id: str, payload: AgentSkillUpdate
) -> AgentSkill:
    row = await get_owned_skill(db, skill_id=skill_id, owner_id=owner_id)
    if payload.skill_md is not None:
        row.skill_md = payload.skill_md.strip()
        parsed = parse_skill_markdown(row.skill_md)
        if payload.name is None and parsed.name:
            row.name = parsed.name[:120]
        if payload.description is None and parsed.description:
            row.description = parsed.description[:500]
    if payload.name is not None:
        row.name = payload.name.strip()[:120]
    if payload.description is not None:
        row.description = payload.description.strip()[:500]
    if payload.visibility is not None:
        row.visibility = payload.visibility
    if payload.scripts is not None:
        row.scripts_json = validate_resource_map(payload.scripts, label="scripts")
    if payload.references is not None:
        row.references_json = validate_resource_map(
            payload.references, label="references"
        )
    if payload.tags is not None:
        row.tags = [t.strip()[:40] for t in payload.tags if t.strip()][:12]
    if payload.enabled is not None:
        row.enabled = payload.enabled
    await db.flush()
    return row


async def delete_skill(db: AsyncSession, *, skill_id: str, owner_id: str) -> None:
    row = await get_owned_skill(db, skill_id=skill_id, owner_id=owner_id)
    await db.delete(row)
    await db.flush()
