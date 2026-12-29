"""ask_user 结构化人机协同后端回复校验与清理单元测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api.errors import AppError
from app.api.v1.runs import prepare_reply_submission


def test_prepare_reply_submission_plain_needs_input() -> None:
    run = SimpleNamespace(status="needs_input", result={"resume_messages": []})
    msg, updated_result, selected = prepare_reply_submission(run, "  补充说明  ")
    assert msg == "补充说明"
    assert updated_result is None
    assert selected is None


def test_prepare_reply_submission_structured_option_and_free_text_allowed() -> None:
    run = SimpleNamespace(
        status="needs_input",
        result={
            "resume_messages": [{"role": "assistant", "content": "q"}],
            "pending_question": {
                "question": "选择目标部署环境",
                "options": ["staging", "production"],
                "allow_free_text": True,
                "reason": "不同环境权限隔离",
                "step_seq": 3,
            },
        },
    )
    # 选中预设项
    msg, updated, selected = prepare_reply_submission(run, "staging")
    assert msg == "staging"
    assert selected == "staging"
    assert updated is not None
    assert "pending_question" not in updated
    assert "resume_messages" in updated

    # 允许自定义文本时可填自由输入
    msg2, updated2, selected2 = prepare_reply_submission(run, "先部署到预发再灰度")
    assert msg2 == "先部署到预发再灰度"
    assert selected2 is None
    assert updated2 is not None and "pending_question" not in updated2


def test_prepare_reply_submission_strict_choice_only_enforced() -> None:
    run = SimpleNamespace(
        status="needs_input",
        result={
            "pending_question": {
                "question": "是否覆盖生产配置？",
                "options": ["确认覆盖", "取消操作"],
                "allow_free_text": False,
                "step_seq": 4,
            }
        },
    )
    with pytest.raises(AppError) as exc_info:
        prepare_reply_submission(run, "随便写一段")
    assert exc_info.value.code == "CONFLICT"

    msg, updated, selected = prepare_reply_submission(run, " 确认覆盖 ")
    assert msg == "确认覆盖"
    assert selected == "确认覆盖"
    assert updated == {}


def test_prepare_reply_submission_guards_status_approval_and_blank() -> None:
    with pytest.raises(AppError):
        prepare_reply_submission(SimpleNamespace(status="running", result={}), "ok")

    with pytest.raises(AppError):
        prepare_reply_submission(
            SimpleNamespace(
                status="needs_input",
                result={"pending_approval": {"tool": "run_shell"}},
            ),
            "ok",
        )

    with pytest.raises(AppError):
        prepare_reply_submission(
            SimpleNamespace(status="needs_input", result={}), "   "
        )
