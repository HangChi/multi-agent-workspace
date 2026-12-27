"""P2 核心能力单元测试：密钥 Keyring 轮换、模板变量、json_path 确定性路由、Supervisor 解析与记忆排序。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api.errors import AppError
from app.core.secrets import CredentialCipher, EncryptedCredential
from app.executors.delegate_tool import (
    build_supervisor_system_appendix,
    resolve_supervisor_and_specialists,
)
from app.orchestrator.graph_engine import (
    evaluate_json_path_condition,
    extract_structured_json,
    validate_graph_spec,
)
from app.orchestrator.strategies import StrategyResolver
from app.schemas.workflow_graph import (
    GraphEdgeCondition,
    GraphEdgeSpec,
    GraphNodeSpec,
    WorkflowGraphSpec,
)
from app.services.agent_template_service import instantiate, render_template_variables
from app.services.memory_service import (
    format_project_memories_for_query,
    format_user_memories_for_system,
)

# ---------- 1. 多版本密钥 Keyring 平滑轮换 ----------


def test_credential_keyring_encrypts_with_latest_and_decrypts_legacy():
    v1_cipher = CredentialCipher.from_settings("old-secret-key-12345")
    legacy_enc = v1_cipher.encrypt("api-secret-value")
    assert legacy_enc.key_version == "v1"

    # 轮换启用 v2 主密钥并保留 v1 旧密钥：平滑解密 v1，新加密走 v2
    rotated_cipher = CredentialCipher.from_settings(
        "old-secret-key-12345",
        "v2:brand-new-secret-key-67890,v1:old-secret-key-12345",
    )
    assert rotated_cipher.key_version == "v2"
    assert rotated_cipher.supports_version("v1")
    assert rotated_cipher.supports_version("v2")
    assert not rotated_cipher.supports_version("v99")

    assert rotated_cipher.decrypt(legacy_enc) == "api-secret-value"
    new_enc = rotated_cipher.encrypt("next-secret")
    assert new_enc.key_version == "v2"
    assert rotated_cipher.decrypt(new_enc) == "next-secret"

    with pytest.raises(ValueError, match="unavailable"):
        rotated_cipher.decrypt(
            EncryptedCredential(ciphertext=new_enc.ciphertext, key_version="v99")
        )


# ---------- 2. 模板变量安全插值 ----------


def test_template_variables_interpolation_with_defaults_and_safety():
    rendered = render_template_variables(
        "你是 {{language}} 专家，负责 {{repo}} 仓库（保留未定义 {{unknown}} 与 {0.__class__}）。",
        {"language": {"default": "Python"}, "repo": {"default": "core"}},
        {"repo": "agent-workbench"},
    )
    assert rendered == (
        "你是 Python 专家，负责 agent-workbench 仓库（保留未定义 {{unknown}} 与 {0.__class__}）。"
    )

    tpl = SimpleNamespace(
        description="负责 {{domain}} 分析",
        system_prompt="你是 {{domain}} 架构师，输出语言：{{lang}}",
        model="gpt-4o-mini",
        temperature=0.5,
        max_steps=8,
        max_run_seconds=600,
        tools=["calculate"],
        approval_tools=[],
        output_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
        variables_schema={"lang": {"default": "中文"}},
        cost_limit_cents=500,
        egress_mode="default",
    )
    draft, filtered = instantiate(
        tpl,
        payload={"name": "FinArch", "variables": {"domain": "金融风控"}},
        enabled_tools=["calculate"],
    )
    assert filtered == []
    assert draft.system_prompt == "你是 金融风控 架构师，输出语言：中文"
    assert draft.description == "负责 金融风控 分析"
    assert draft.output_schema == {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
    }


# ---------- 3. json_path 确定性结构化条件路由 ----------


def test_json_path_deterministic_condition_and_validation():
    answer_fenced = '审查完成如下：\n```json\n{"review": {"passed": true, "score": 92}, "tags": ["sec", "perf"]}\n```'
    assert extract_structured_json(answer_fenced)["review"]["score"] == 92
    assert evaluate_json_path_condition("review.passed == true", answer_fenced) is True
    assert evaluate_json_path_condition("review.score >= 90", answer_fenced) is True
    assert evaluate_json_path_condition("review.score < 80", answer_fenced) is False
    assert evaluate_json_path_condition("review.passed != false", answer_fenced) is True
    assert (
        evaluate_json_path_condition(
            'status in ["approved", "ship"]',
            "",
            structured_output={"status": "approved"},
        )
        is True
    )

    valid_spec = WorkflowGraphSpec(
        nodes=[
            GraphNodeSpec(
                id="n1",
                agent_id="a1",
                prompt_appendix="请只输出 JSON",
            ),
            GraphNodeSpec(id="n2", agent_id="a2"),
        ],
        edges=[
            GraphEdgeSpec(
                source="n1",
                target="n2",
                condition=GraphEdgeCondition(
                    kind="json_path", value="review.score >= 85"
                ),
            )
        ],
    )
    validated = validate_graph_spec(valid_spec)
    assert validated.nodes[0].prompt_appendix == "请只输出 JSON"

    bad_spec = WorkflowGraphSpec(
        nodes=[
            GraphNodeSpec(id="n1", agent_id="a1"),
            GraphNodeSpec(id="n2", agent_id="a2"),
        ],
        edges=[
            GraphEdgeSpec(
                source="n1",
                target="n2",
                condition=GraphEdgeCondition(kind="json_path", value="not an expr"),
            )
        ],
    )
    with pytest.raises(AppError) as exc:
        validate_graph_spec(bad_spec)
    assert exc.value.code == "INVALID_INPUT"


# ---------- 4. Supervisor 策略解析与成员角色识别 ----------


def test_supervisor_strategy_expansion_and_role_selection():
    ag_worker = SimpleNamespace(
        id="a1",
        name="前端专家",
        description="写 React",
        status="active",
        tools=["run_python"],
    )
    ag_lead = SimpleNamespace(
        id="a2", name="技术总监", description="拆解任务", status="active", tools=[]
    )
    group = SimpleNamespace(
        id="g1",
        members=[
            SimpleNamespace(
                position=1,
                agent=ag_worker,
                role_label="worker",
                prompt_appendix="关注组件复用",
            ),
            SimpleNamespace(
                position=2,
                agent=ag_lead,
                role_label="supervisor",
                prompt_appendix="统筹全局",
            ),
        ],
    )
    targets = StrategyResolver.expand(
        strategy="supervisor", assignee_type="group", assignee_id="g1", group=group
    )
    assert len(targets) == 1
    assert targets[0].assignee_type == "group"

    resolved = resolve_supervisor_and_specialists(group)  # type: ignore[arg-type]
    assert resolved is not None
    sup, specs = resolved
    assert sup.agent.id == "a2"
    assert [s.agent.id for s in specs] == ["a1"]
    appendix = build_supervisor_system_appendix(specs)
    assert "前端专家" in appendix
    assert "delegate_to_specialist" in appendix

    # 单成员组不允许 supervisor 策略
    solo_group = SimpleNamespace(
        id="g2",
        members=[
            SimpleNamespace(
                position=1, agent=ag_lead, role_label="supervisor", prompt_appendix=None
            )
        ],
    )
    with pytest.raises(ValueError, match="至少需要 2 个"):
        StrategyResolver.expand(
            strategy="supervisor",
            assignee_type="group",
            assignee_id="g2",
            group=solo_group,
        )


# ---------- 5. 三层记忆格式化与相关性召回 ----------


def test_memory_formatting_prioritizes_pinned_and_relevant_entries():
    user_entries = [
        SimpleNamespace(
            category="preference",
            title="输出风格",
            content="先给结论，再给表格与代码示例",
            pinned=True,
        )
    ]
    sys_sec = format_user_memories_for_system(user_entries)  # type: ignore[arg-type]
    assert "输出风格" in sys_sec

    proj_entries = [
        SimpleNamespace(
            category="decision",
            title="固定规范",
            content="所有 API 统一返回 404 防枚举",
            pinned=True,
            importance=9,
        ),
        SimpleNamespace(
            category="fact",
            title="旧会议纪要",
            content="讨论了 UI 颜色配色方案" * 40,
            pinned=False,
            importance=3,
        ),
        SimpleNamespace(
            category="pitfall",
            title="Redis 锁释放避坑",
            content="释放分布式锁必须用 Lua CAS 校验持有者 token",
            pinned=False,
            importance=8,
        ),
    ]
    proj_sec = format_project_memories_for_query(
        proj_entries,  # type: ignore[arg-type]
        query="分布式锁释放 Lua CAS",
    )
    assert "固定规范" in proj_sec
    assert "Redis 锁释放避坑" in proj_sec
    assert proj_sec.index("固定规范") < proj_sec.index("Redis 锁释放避坑")
