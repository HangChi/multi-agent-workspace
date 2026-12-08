"""032 上下游阶段制品挂载与前置依赖需求产出自动接力单元测试（TDD）。"""

from __future__ import annotations

import io
import tarfile
from types import SimpleNamespace
from typing import Any

import pytest
from minio.error import S3Error

from app.executors.sandbox import RunPythonExecutor
from app.executors.sandbox_client import InputFile, SandboxRun
from app.models.run import Run
from app.orchestrator.runner import ReActRunner
from app.orchestrator.state_machine import RunStatus
from app.services import artifact_service
from app.tasks import execute_run


class _FakeMinioResponse:
    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)
        self.closed = False
        self.released = False

    def read(self, amt: int = -1) -> bytes:
        return self._buf.read(amt)

    def close(self) -> None:
        self.closed = True

    def release_conn(self) -> None:
        self.released = True


# ---------- 1. 上游阶段制品批量提取、同名去重与缺失降级 ----------


@pytest.mark.asyncio
async def test_load_upstream_artifacts_deduplicates_and_degrades_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不同 Map 分支产出同名文件时确定性去重并保留来源署名；单个对象缺失不中断其余文件。"""

    class _FakeMinio:
        def get_object(self, _bucket: str, key: str) -> _FakeMinioResponse:
            if "missing" in key:
                raise S3Error(
                    code="NoSuchKey",
                    message="The specified key does not exist.",
                    resource=key,
                    request_id="req-up-1",
                    host_id="host-1",
                    response=None,  # type: ignore[arg-type]
                )
            if "branch1" in key:
                return _FakeMinioResponse(b'{"branch": 1, "score": 92}')
            return _FakeMinioResponse(b'{"branch": 2, "score": 88}')

    monkeypatch.setattr(artifact_service, "_minio_client", lambda: _FakeMinio())

    refs = [
        artifact_service.UpstreamArtifactRef(
            artifact_id="art-1",
            object_key="artifacts/run-m1/exec-1/summary.json",
            filename="../summary.json",
            mime_type="application/json",
            size_bytes=26,
            source_label="并行分支 #1（市场调研员）",
        ),
        artifact_service.UpstreamArtifactRef(
            artifact_id="art-2",
            object_key="artifacts/run-m2-branch2/exec-2/summary.json",
            filename="summary.json",
            mime_type="application/json",
            size_bytes=26,
            source_label="并行分支 #2（竞品分析师）",
        ),
        artifact_service.UpstreamArtifactRef(
            artifact_id="art-3",
            object_key="artifacts/run-m3/exec-3/missing.csv",
            filename="missing.csv",
            mime_type="text/csv",
            size_bytes=120,
            source_label="并行分支 #3（财务审计员）",
        ),
    ]
    # 修正第 1 条 key 以命中 branch1 分支数据
    refs[0] = artifact_service.UpstreamArtifactRef(
        artifact_id="art-1",
        object_key="artifacts/run-m1-branch1/exec-1/summary.json",
        filename="../summary.json",
        mime_type="application/json",
        size_bytes=26,
        source_label="并行分支 #1（市场调研员）",
    )

    loaded = await artifact_service.load_upstream_artifacts_async(refs)
    assert len(loaded) == 3

    assert loaded[0].resolved_name == "summary.json"
    assert loaded[0].available is True
    assert loaded[0].source_label == "并行分支 #1（市场调研员）"
    assert loaded[0].data == b'{"branch": 1, "score": 92}'

    assert loaded[1].resolved_name == "summary_2.json"
    assert loaded[1].available is True
    assert loaded[1].source_label == "并行分支 #2（竞品分析师）"
    assert loaded[1].data == b'{"branch": 2, "score": 88}'

    assert loaded[2].resolved_name == "missing.csv"
    assert loaded[2].available is False
    assert loaded[2].data is None
    assert loaded[2].error is not None


# ---------- 2. 沙箱 /workspace/upstream 只读挂载与空态双卷零回归 ----------


def test_sandbox_mounts_readonly_upstream_volume_only_when_present(fake_docker) -> None:
    """有上游制品时挂载只读 /workspace/upstream；无上游制品时不创建额外卷。"""
    from app.executors.sandbox_client import UPSTREAM_DIR

    assert UPSTREAM_DIR == "/workspace/upstream"

    upstream_files = [
        InputFile(name="clean_sales.csv", data=b"region,amount\nCN,1200\n"),
        InputFile(name="summary_2.json", data=b'{"ok":true}'),
    ]
    run = SandboxRun(
        execution_id="exec-up-1",
        language="python",
        code="print(open('/workspace/upstream/clean_sales.csv').read())",
        upstream_files=upstream_files,
    )
    with run:
        run.execute()
        # code + output + upstream 三个卷（无 input_files 时不建 inputs 卷）
        assert len(fake_docker.volumes.created) == 3
        up_vol = fake_docker.volumes.created[2]
        assert up_vol.name == run.upstream_volume_name
        assert up_vol.created_kwargs["driver_opts"]["type"] == "tmpfs"

        user_vols = fake_docker.container.created_kwargs["volumes"]
        assert f"{run.upstream_volume_name}:{UPSTREAM_DIR}:ro" in user_vols

        storage_vols = fake_docker.storage.created_kwargs["volumes"]
        assert storage_vols[run.upstream_volume_name] == {
            "bind": UPSTREAM_DIR,
            "mode": "rw",
        }
        up_archives = [
            payload
            for path, payload in fake_docker.storage.put_archives
            if path == UPSTREAM_DIR
        ]
        assert len(up_archives) == 1
        with tarfile.open(fileobj=io.BytesIO(up_archives[0]), mode="r:") as tar:
            names = [m.name for m in tar.getmembers()]
            assert names == ["clean_sales.csv", "summary_2.json"]

    # 退出上下文后全部卷均已清理
    for vol in fake_docker.volumes.created:
        assert vol.removed == 1


def test_sandbox_executor_forwards_upstream_files(
    fake_docker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SandboxExecutor.set_upstream_files 将上游制品转发给底层 SandboxRun。"""
    from app.executors.sandbox_client import UPSTREAM_DIR

    executor = RunPythonExecutor(execution_id="exec-up-2")
    executor.set_upstream_files([InputFile(name="stage1.txt", data=b"hello upstream")])
    executor.prepare_execution({"code": "print(1)"})
    res = executor._execute_sync("print(1)", timeout_s=10)
    assert res["ok"] is True
    user_vols = fake_docker.container.created_kwargs["volumes"]
    assert any(v.endswith(f":{UPSTREAM_DIR}:ro") for v in user_vols)


# ---------- 3. 上游阶段制品提示词清单与受界文本预览 ----------


def test_build_upstream_artifacts_section_renders_manifest_and_bounded_preview() -> (
    None
):
    """构建 ## 上游阶段产出制品 清单：标明来源、沙箱只读路径，跳过二进制并预览文本文件。"""
    items = [
        artifact_service.LoadedUpstreamArtifact(
            artifact_id="a1",
            object_key="k1",
            original_name="metrics.csv",
            resolved_name="metrics.csv",
            mime="text/csv",
            size=24,
            source_label="第 1 阶段（数据清洗员）",
            available=True,
            data=b"day,uv\n2026-12-01,1024\n",
        ),
        artifact_service.LoadedUpstreamArtifact(
            artifact_id="a2",
            object_key="k2",
            original_name="chart.png",
            resolved_name="chart.png",
            mime="image/png",
            size=6,
            source_label="第 1 阶段（数据清洗员）",
            available=True,
            data=b"\x89PNG\x00\x01",
        ),
        artifact_service.LoadedUpstreamArtifact(
            artifact_id="a3",
            object_key="k3",
            original_name="lost.json",
            resolved_name="lost.json",
            mime="application/json",
            size=50,
            source_label="第 1 阶段（数据清洗员）",
            available=False,
            data=None,
            error="NoSuchKey",
        ),
    ]

    section = execute_run._build_upstream_artifacts_section(items, has_sandbox=True)
    assert "## 上游阶段产出制品" in section
    assert "/workspace/upstream/metrics.csv" in section
    assert "来源：第 1 阶段（数据清洗员）" in section
    assert "day,uv\n2026-12-01,1024" in section
    assert "/workspace/upstream/chart.png" in section
    assert "### 上游制品预览：`chart.png`" not in section
    assert "`lost.json`" in section
    assert "状态：不可用" in section


# ---------- 4. 前置依赖需求产出摘要拼装（单 Agent / pipeline / fan_out / 截断） ----------


def test_format_dependency_context_summary_truncates_and_formats() -> None:
    """前置依赖需求产出格式化为 ## 前置依赖需求产出摘要，并对超长文本按预算截断。"""
    long_answer = "结论A" * 2000  # 6000 字符，超过单条 4000 上限
    summary = execute_run._format_dependency_context_summary(
        [
            ("架构评审单", long_answer),
            ("接口契约确认", "已确认采用 OpenAPI 3.1 JSON Schema。"),
        ]
    )
    assert "## 前置依赖需求产出摘要" in summary
    assert "### 前置需求 1：架构评审单" in summary
    assert "…（已截断）" in summary
    assert "### 前置需求 2：接口契约确认" in summary
    assert "OpenAPI 3.1 JSON Schema" in summary


# ---------- 5. _execute 端到端串联：前置依赖摘要 + 上游制品挂载至下游阶段 ----------


@pytest.mark.asyncio
async def test_execute_injects_dependency_summary_and_mounts_upstream_artifacts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """pipeline 第 2 阶段执行时，同时收到前置依赖需求摘要、上一阶段文本与 /workspace/upstream 只读制品。"""
    captured: dict[str, Any] = {}

    class _FakeLLM:
        async def chat(
            self,
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]] | None = None,
            **kwargs: Any,
        ) -> Any:
            captured["messages"] = messages
            return SimpleNamespace(
                content="下游阶段已综合前置依赖与上游 CSV 完成报告",
                reasoning="",
                tool_calls=[],
                cost_cents=1,
                cost_micros=10_000,
                needs_input=False,
                needs_input_message="",
            )

    req = SimpleNamespace(
        id="req-downstream-1",
        title="生成季度汇总简报",
        description="读取上游清洗结果并结合前置口径出报告",
        expected_output="简报正文",
        attachments=[],
    )
    agent = SimpleNamespace(
        id="agent-stage-2",
        name="报告撰写专家",
        model="gpt-4o",
        max_steps=5,
        max_run_seconds=60,
        cost_limit_cents=100,
        system_prompt="你是严谨的分析师",
        tools=["run_python"],
        status="active",
    )
    run = Run(
        id="run-stage2-0001",
        request_id=req.id,
        owner_id="user-1",
        assignee_type="agent",
        assignee_id=agent.id,
        strategy="pipeline",
        parent_run_id="run-parent-0001",
        sequence=2,
        status=RunStatus.QUEUED.value,
        tool_grants_snapshot=["run_python"],
        user_reply=None,
        current_step=0,
        cost_cents=0,
        cost_micros=0,
    )

    class _FakeDB:
        async def get(self, model: Any, ident: Any) -> Any:
            if ident == req.id:
                return req
            return None

        def add(self, _obj: Any) -> None:
            return None

        async def flush(self) -> None:
            return None

        async def commit(self) -> None:
            return None

        async def scalar(self, *_a: Any, **_kw: Any) -> Any:
            return "running"

    upstream_loaded = [
        artifact_service.LoadedUpstreamArtifact(
            artifact_id="art-up-1",
            object_key="artifacts/run-stage1/exec-1/cleaned.csv",
            original_name="cleaned.csv",
            resolved_name="cleaned.csv",
            mime="text/csv",
            size=23,
            source_label="第 1 阶段（数据清洗员）",
            available=True,
            data=b"dept,cost\nR&D,42000\n",
        )
    ]

    async def _fake_dep_summary(_db: Any, request_id: str) -> str | None:
        assert request_id == req.id
        return execute_run._format_dependency_context_summary(
            [("财务核算口径对齐", "统一按不含税口径统计研发费用。")]
        )

    async def _fake_load_upstream(_db: Any, target_run: Any) -> list[Any]:
        assert target_run.id == run.id
        return upstream_loaded

    async def _fake_prev_output(_db: Any, _run: Any) -> str | None:
        return "已完成数据清洗并导出 cleaned.csv。"

    async def _fake_enabled_specs(_db: Any) -> list[Any]:
        return [SimpleNamespace(name="run_python")]

    async def _fake_ext_executors(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {}

    async def _fake_advance_pipeline(_db: Any, _run: Any) -> None:
        return None

    async def _fake_settle(_db: Any, _req_id: str) -> bool:
        return False

    py_executor = RunPythonExecutor(execution_id="exec-stage2")

    def _fake_build_runner(*_a: Any, **_kw: Any) -> ReActRunner:
        captured["executor"] = py_executor
        return ReActRunner(
            llm=_FakeLLM(),  # type: ignore[arg-type]
            executors={"run_python": py_executor},
            max_steps=4,
            timeout_seconds=60,
            cost_limit_cents=100,
            system_prompt=agent.system_prompt,
        )

    monkeypatch.setattr(
        execute_run,
        "_load_dependency_context_summary",
        _fake_dep_summary,
        raising=False,
    )
    monkeypatch.setattr(
        execute_run,
        "_load_upstream_stage_artifacts",
        _fake_load_upstream,
        raising=False,
    )
    monkeypatch.setattr(execute_run, "_previous_stage_output", _fake_prev_output)
    monkeypatch.setattr(execute_run, "enabled_tool_specs", _fake_enabled_specs)
    monkeypatch.setattr(execute_run, "build_external_executors", _fake_ext_executors)
    monkeypatch.setattr(execute_run, "_build_runner", _fake_build_runner)
    monkeypatch.setattr(execute_run, "_advance_pipeline", _fake_advance_pipeline)
    monkeypatch.setattr(execute_run, "settle_request_status", _fake_settle)
    monkeypatch.setattr(execute_run.run_events, "_publish", lambda *_a, **_k: None)
    monkeypatch.setattr(execute_run.run_events, "run_completed", lambda *_a, **_k: None)

    await execute_run._execute(_FakeDB(), run, agent, last_seq_hint=1)

    # 1) 沙箱执行器已收到上游制品文件
    assert len(py_executor.upstream_files) == 1
    assert py_executor.upstream_files[0].name == "cleaned.csv"
    assert py_executor.upstream_files[0].data == b"dept,cost\nR&D,42000\n"

    # 2) 用户提示词同时包含前置依赖产出摘要、上一阶段文本产出以及上游制品清单和预览
    user_msg = next(m for m in captured["messages"] if m["role"] == "user")
    prompt_text = user_msg["content"]
    assert "## 前置依赖需求产出摘要" in prompt_text
    assert "财务核算口径对齐" in prompt_text
    assert "## 上一阶段产出" in prompt_text
    assert "## 上游阶段产出制品" in prompt_text
    assert "/workspace/upstream/cleaned.csv" in prompt_text
    assert "dept,cost\nR&D,42000" in prompt_text


@pytest.mark.asyncio
async def test_extract_request_latest_output_supports_pipeline_and_fanout() -> None:
    """前置依赖需求为 pipeline / fan_out 组父 Run 时，能够自动回退提取末阶段或各子任务产出。"""

    class _FakeResult:
        def __init__(self, rows: list[Any]) -> None:
            self._rows = rows

        def scalars(self) -> _FakeResult:
            return self

        def first(self) -> Any:
            return self._rows[0] if self._rows else None

        def all(self) -> list[Any]:
            return list(self._rows)

    class _FakeQueryDB:
        def __init__(self, root: Any, children: list[tuple[Any, str | None]]) -> None:
            self._root = root
            self._children = children
            self._calls = 0

        async def execute(self, _stmt: Any) -> _FakeResult:
            self._calls += 1
            if self._calls == 1:
                return _FakeResult([self._root] if self._root else [])
            return _FakeResult(self._children)

    pipeline_parent = SimpleNamespace(
        id="p-pipe",
        strategy="pipeline",
        result={"strategy": "pipeline", "note": "pipeline 各阶段依次完成"},
    )
    stage1 = SimpleNamespace(id="s1", sequence=1, result={"answer": "初稿"})
    stage2 = SimpleNamespace(id="s2", sequence=2, result={"answer": "定稿终版结论"})
    out_pipe = await execute_run._extract_request_latest_output(
        _FakeQueryDB(pipeline_parent, [(stage1, "A1"), (stage2, "A2")]),  # type: ignore[arg-type]
        "req-pipe",
    )
    assert out_pipe == "定稿终版结论"

    fanout_parent = SimpleNamespace(
        id="p-fan",
        strategy="fan_out",
        result={"note": "组父 Run：由子 Run 完成执行"},
    )
    c1 = SimpleNamespace(id="c1", sequence=1, result={"answer": "法务侧无风险"})
    c2 = SimpleNamespace(id="c2", sequence=2, result={"answer": "安全侧通过"})
    out_fan = await execute_run._extract_request_latest_output(
        _FakeQueryDB(fanout_parent, [(c1, "法务专家"), (c2, "安全专家")]),  # type: ignore[arg-type]
        "req-fan",
    )
    assert out_fan == "[法务专家] 法务侧无风险\n\n[安全专家] 安全侧通过"
