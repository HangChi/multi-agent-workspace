"""需求评论讨论流与 `@同事` 提及解析服务（034 #9）。"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.models.request import Request
from app.models.request_comment import RequestComment
from app.models.user import User
from app.services import notification_service, project_member_service, request_service

# 匹配 `@alice@company.com` 或 `@alice`（前置需为行首或非邮箱字符，避免误把普通邮箱中的 `@domain` 当成提及）
_MENTION_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])@([A-Za-z0-9._%+-]+(?:@[A-Za-z0-9.-]+\.[A-Za-z]{2,})?)"
)


def extract_mention_tokens(body: str) -> list[str]:
    """从评论正文中提取 `@完整邮箱` 或 `@前缀` 候选（小写去重保序）。"""
    seen: set[str] = set()
    tokens: list[str] = []
    for match in _MENTION_RE.finditer(body or ""):
        token = match.group(1).rstrip(".,;:!?)]}").strip().lower()
        if token and token not in seen:
            seen.add(token)
            tokens.append(token)
    return tokens


def match_mentioned_user_ids(
    *,
    body_tokens: Sequence[str],
    explicit_ids: Sequence[str],
    active_users: Sequence[Any],
    author_id: str,
) -> list[str]:
    """将正文 `@token` 与前端显式选中的用户合并为在职同事 ID 列表（排除作者本人、去重保序）。"""
    by_id: dict[str, Any] = {}
    by_email: dict[str, str] = {}
    by_local: dict[str, list[str]] = {}
    for u in active_users:
        if getattr(u, "status", "active") != "active":
            continue
        uid = str(u.id)
        email = str(u.email).strip().lower()
        by_id[uid] = u
        by_email[email] = uid
        local = email.split("@", 1)[0]
        by_local.setdefault(local, []).append(uid)

    resolved: list[str] = []
    seen: set[str] = set()

    def _add(uid: str | None) -> None:
        if not uid or uid == author_id or uid not in by_id or uid in seen:
            return
        seen.add(uid)
        resolved.append(uid)

    for token in body_tokens:
        lowered = token.lower()
        if "@" in lowered:
            _add(by_email.get(lowered))
        else:
            matches = by_local.get(lowered, [])
            if len(matches) == 1:
                _add(matches[0])

    for uid in explicit_ids:
        _add(str(uid))

    return resolved


async def list_comments(
    db: AsyncSession, *, request_id: str, user_id: str
) -> list[dict[str, Any]]:
    """查询某需求下的全部评论（按时间正序，批量填充作者邮箱）。"""
    await request_service.get_request(
        db, request_id, user_id, allow_member=True, require_write=False
    )
    rows = list(
        (
            await db.execute(
                select(RequestComment)
                .where(RequestComment.request_id == request_id)
                .order_by(RequestComment.created_at.asc(), RequestComment.id.asc())
            )
        )
        .scalars()
        .all()
    )
    emails = await request_service.assignee_emails(db, [r.author_id for r in rows])
    return [
        {
            "id": r.id,
            "request_id": r.request_id,
            "author_id": r.author_id,
            "author_email": emails.get(r.author_id, "未知成员"),
            "body": r.body,
            "mentioned_user_ids": list(r.mentioned_user_ids or []),
            "created_at": r.created_at,
        }
        for r in rows
    ]


async def filter_visible_mention_targets(
    db: AsyncSession, req: Request, candidate_user_ids: Sequence[str]
) -> list[str]:
    """仅保留对当前需求拥有读权限（创建者 / 当前接收人 / 所属项目参与者）的提及接收人，防止私密需求标题与摘要越权外泄（S-05）。"""
    visible: list[str] = []
    project_id = getattr(req, "project_id", None)
    for uid in candidate_user_ids:
        if request_service.is_participant(req, uid):
            visible.append(uid)
            continue
        if project_id and await project_member_service.is_participant(
            db, project_id, uid
        ):
            visible.append(uid)
    return visible


async def create_comment(
    db: AsyncSession,
    *,
    request_id: str,
    author: User,
    body: str,
    explicit_mentioned_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """发表评论并向具备需求可见性的被 `@提及` 在职同事发送实时通知（项目 viewer 返回 403）。"""
    req = await request_service.get_request(
        db, request_id, author.id, allow_member=True, require_write=True
    )
    tokens = extract_mention_tokens(body)
    mentioned_ids: list[str] = []
    if tokens or explicit_mentioned_ids:
        # S-05：仅查询轻量标识与邮箱列，避免全表加载 User 完整 ORM（含 password_hash）
        active_users = list(
            (
                await db.execute(
                    select(User.id, User.email, User.status).where(
                        User.status == "active"
                    )
                )
            ).all()
        )
        matched = match_mentioned_user_ids(
            body_tokens=tokens,
            explicit_ids=explicit_mentioned_ids,
            active_users=active_users,
            author_id=author.id,
        )
        mentioned_ids = await filter_visible_mention_targets(db, req, matched)

    comment = RequestComment(
        request_id=req.id,
        author_id=author.id,
        body=body,
        mentioned_user_ids=mentioned_ids,
    )
    db.add(comment)
    await db.flush()

    title_snapshot = f"{author.email} 在「{req.title[:80]}」的评论中提到了你"[:200]
    for target_uid in mentioned_ids:
        await notification_service.create_notification(
            db,
            user_id=target_uid,
            type_="request_comment_mentioned",
            title=title_snapshot,
            request_id=req.id,
            payload={
                "comment_id": comment.id,
                "author_email": author.email,
                "request_title": req.title[:120],
                "excerpt": body[:160],
            },
        )

    return {
        "id": comment.id,
        "request_id": comment.request_id,
        "author_id": comment.author_id,
        "author_email": author.email,
        "body": comment.body,
        "mentioned_user_ids": mentioned_ids,
        "created_at": comment.created_at,
    }


async def delete_comment(
    db: AsyncSession, *, request_id: str, comment_id: str, user: User
) -> None:
    """删除评论：评论作者本人、需求创建者或管理员可删；其他参与者 403（S-04）。"""
    if user.role == "admin":
        req = await db.get(Request, request_id)
        if req is None:
            raise_for_missing("request")
    else:
        req = await request_service.get_request(
            db, request_id, user.id, allow_member=True, require_write=True
        )
    comment = await db.get(RequestComment, comment_id)
    if comment is None or comment.request_id != req.id:
        raise_for_missing("comment")
    if (
        comment.author_id != user.id
        and req.owner_id != user.id
        and user.role != "admin"
    ):
        raise AppError("FORBIDDEN", "仅评论作者、需求创建者或管理员可删除该评论")
    await db.delete(comment)
    await db.flush()
