"""P2 审计问题专项回归测试。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.executors import llm as llm_module
from app.executors.llm import LiteLLMClient, LLMClientError, is_multimodal_rejection
from app.tasks import execute_run as er

# ---------- E-06：execute_run 内部入队函数捕获 Kombu / Redis 非内建异常 ----------


def test_execute_run_enqueue_helpers_swallow_kombu_and_redis_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E-06：Kombu OperationalError / redis.exceptions.ConnectionError 不继承内建 OSError，必须降级为告警而非穿透打崩 Worker。"""

    class _FakeKombuOperationalError(Exception):
        pass

    calls: list[tuple[str, dict[str, Any]]] = []

    def _boom_send_task(name: str, **kwargs: Any) -> None:
        calls.append((name, kwargs))
        raise _FakeKombuOperationalError("broker connection reset")

    monkeypatch.setattr(er.celery_app, "send_task", _boom_send_task)

    # 两个入队辅助均不得向外抛异常
    er._enqueue(["run-stage-2"])
    er._enqueue_with_delay("run-retry-1", 4.5)

    assert len(calls) == 2
    assert calls[0][1]["args"] == ["run-stage-2"]
    assert calls[1][1]["countdown"] == 4.5


# ---------- E-07：多模态视觉回退仅在明确不支持视觉/图片块时触发，普通 400 不误剥离图片 ----------


def test_is_multimodal_rejection_distinguishes_vision_errors_from_generic_400() -> None:
    assert is_multimodal_rejection(
        RuntimeError(
            "BadRequestError: Invalid content type image_url for text-only model"
        )
    )
    assert is_multimodal_rejection(
        RuntimeError("400 model qwen-text does not support image input")
    )

    # 上下文超长、内容安全拦截、工具 schema 400 等绝不能误判为多模态不支持
    assert not is_multimodal_rejection(
        RuntimeError(
            "BadRequestError: 400 This model's maximum context length is 32768 tokens"
        )
    )
    assert not is_multimodal_rejection(
        RuntimeError("BadRequestError: 400 content_filter blocked due to safety policy")
    )
    assert not is_multimodal_rejection(
        RuntimeError(
            "BadRequestError: 400 Invalid schema for tools[0].function.parameters"
        )
    )
    assert not is_multimodal_rejection(TimeoutError("gateway timed out"))


async def test_generic_400_with_image_attachment_does_not_double_invoke_without_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E-07：携带图片时遇到上下文超长等普通 400 错误，直接上报错误，绝不静默剥离图片重发二次请求。"""
    invocations = 0

    async def _context_too_long(**_kwargs: Any) -> Any:
        nonlocal invocations
        invocations += 1
        raise RuntimeError(
            "BadRequestError: 400 maximum context length exceeded (40000 > 32768)"
        )

    monkeypatch.setattr(llm_module.litellm, "acompletion", _context_too_long)
    client = LiteLLMClient(model="gpt-4o", api_key="sk-test")

    with pytest.raises(LLMClientError, match="maximum context length"):
        await client.chat(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "分析这张大图"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/png;base64,AAAA"},
                        },
                    ],
                }
            ]
        )
    assert invocations == 1


async def test_true_multimodal_fallback_marks_flag_on_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    async def _vision_unsupported(**kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("400 BadRequestError: model does not support image_url")
        assert kwargs["messages"][0]["content"] == "请总结文字"
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message={"content": "纯文本结论", "tool_calls": None})
            ],
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )

    monkeypatch.setattr(llm_module.litellm, "acompletion", _vision_unsupported)
    client = LiteLLMClient(model="deepseek-chat", api_key="sk-test")
    resp = await client.chat(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "请总结文字"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,AAAA"},
                    },
                ],
            }
        ]
    )
    assert calls == 2
    assert resp.multimodal_fallback is True
    assert resp.content == "纯文本结论"
