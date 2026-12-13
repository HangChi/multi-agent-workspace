"""需求评论讨论流 Schema（034 #9）。"""

from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class CommentCreate(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    mentioned_user_ids: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("body")
    @classmethod
    def _strip_body(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("评论内容不能为空白")
        return stripped


class CommentOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    request_id: str
    author_id: str
    author_email: str
    body: str
    mentioned_user_ids: list[str] = Field(default_factory=list)
    created_at: datetime


class CommentList(BaseModel):
    items: list[CommentOut]
    total: int
