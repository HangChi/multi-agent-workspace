"""047 集成测试（PostgreSQL 端到端）：全局知识库上传/分块/挂载/召回测试、记忆冲突覆盖与 Run 记忆溯源。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge_base import RunMemoryHit
from app.models.run import Run
from app.services import memory_service


@pytest.mark.asyncio
async def test_047_knowledge_base_upload_hittest_mount_and_memory_governance(
    client: AsyncClient,
    db_session: AsyncSession,
    make_user_and_headers,
) -> None:
    user, headers = await make_user_and_headers(role="member")

    # 1. 创建全局知识库并上传 Markdown 文件
    kb_resp = await client.post(
        "/api/v1/knowledge-bases",
        headers=headers,
        json={
            "name": "平台架构规范库",
            "description": "团队级 RAG 规范文档",
            "visibility": "team",
            "chunk_size": 1000,
            "chunk_overlap": 100,
        },
    )
    assert kb_resp.status_code == 201, kb_resp.text
    kb_id = kb_resp.json()["id"]

    upload_resp = await client.post(
        f"/api/v1/knowledge-bases/{kb_id}/documents/upload",
        headers=headers,
        files={
            "file": (
                "rag-guide.md",
                "# 向量检索规范\n\nPostgreSQL 16 使用 pgvector HNSW 索引做持久化分块检索。".encode(),
                "text/markdown",
            )
        },
    )
    assert upload_resp.status_code == 201, upload_resp.text
    doc_id = upload_resp.json()["id"]
    assert upload_resp.json()["chunk_count"] >= 1

    # 2. 查看持久化切片并执行 Hit Testing
    chunks_resp = await client.get(
        f"/api/v1/knowledge-bases/{kb_id}/documents/{doc_id}/chunks",
        headers=headers,
    )
    assert chunks_resp.status_code == 200
    assert chunks_resp.json()["total"] >= 1

    hit_resp = await client.post(
        f"/api/v1/knowledge-bases/{kb_id}/hit-test",
        headers=headers,
        json={"query": "pgvector HNSW 索引", "top_k": 3},
    )
    assert hit_resp.status_code == 200
    assert len(hit_resp.json()["matches"]) >= 1

    # 3. 创建项目并挂载该知识库 + 项目文件上传与命中测试
    proj_resp = await client.post(
        "/api/v1/projects",
        headers=headers,
        json={"name": "047 RAG 集成项目"},
    )
    assert proj_resp.status_code == 201
    proj_id = proj_resp.json()["id"]

    mount_resp = await client.post(
        f"/api/v1/knowledge-bases/{kb_id}/mounts",
        headers=headers,
        json={"target_type": "project", "target_id": proj_id},
    )
    assert mount_resp.status_code == 201

    proj_hit = await client.post(
        f"/api/v1/projects/{proj_id}/knowledge/hit-test",
        headers=headers,
        json={"query": "pgvector HNSW", "top_k": 5},
    )
    assert proj_hit.status_code == 200
    assert len(proj_hit.json()["matches"]) >= 1

    # 4. 长期记忆写入去重合并与矛盾覆盖
    m1 = await client.post(
        f"/api/v1/projects/{proj_id}/memories",
        headers=headers,
        json={
            "category": "decision",
            "title": "默认检索引擎",
            "content": "默认使用内存 LRU 缓存",
            "confidence": 0.8,
        },
    )
    assert m1.status_code == 201
    assert m1.json()["reconcile_action"] == "created"
    m1_id = m1.json()["id"]

    # 写入相同主题但结论冲突 -> superseded
    m2 = await client.post(
        f"/api/v1/projects/{proj_id}/memories",
        headers=headers,
        json={
            "category": "decision",
            "title": "默认检索引擎",
            "content": "已升级为 PostgreSQL pgvector 持久化 HNSW 索引",
            "confidence": 0.95,
        },
    )
    assert m2.status_code == 201
    assert m2.json()["reconcile_action"] == "superseded"
    assert m2.json()["superseded_memory_id"] == m1_id

    # 默认列表仅返回有效记忆
    active_list = await client.get(
        f"/api/v1/projects/{proj_id}/memories", headers=headers
    )
    assert active_list.status_code == 200
    assert active_list.json()["total"] == 1
    assert active_list.json()["items"][0]["id"] == m2.json()["id"]

    # 过期清理 sweep
    await client.post(
        f"/api/v1/projects/{proj_id}/memories",
        headers=headers,
        json={
            "category": "fact",
            "title": "临时压测开关",
            "content": "仅今日有效",
            "expires_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
        },
    )
    sweep_resp = await client.post(
        f"/api/v1/projects/{proj_id}/memories/sweep", headers=headers
    )
    assert sweep_resp.status_code == 200
    assert sweep_resp.json()["expired_count"] >= 1

    # 5. Run 记忆溯源记录与查询
    req_resp = await client.post(
        "/api/v1/requests",
        headers=headers,
        json={
            "title": "测试记忆溯源",
            "description": "验证 run_memory_hits",
            "project_id": proj_id,
        },
    )
    assert req_resp.status_code == 201
    run = Run(
        request_id=req_resp.json()["id"],
        owner_id=user.id,
        assignee_type="agent",
        assignee_id=user.id,
        status="completed",
    )
    db_session.add(run)
    await db_session.flush()
    await memory_service.record_run_memory_hits(
        db_session,
        run_id=run.id,
        hits=[
            {
                "memory_id": m2.json()["id"],
                "memory_scope": "project",
                "memory_category": "decision",
                "memory_title": "默认检索引擎",
                "memory_excerpt": "已升级为 PostgreSQL pgvector 持久化 HNSW 索引",
                "match_score": 0.92,
                "confidence": 0.95,
                "source_stage": "prompt_inject",
            }
        ],
    )
    await db_session.commit()

    hits_resp = await client.get(f"/api/v1/runs/{run.id}/memory-hits", headers=headers)
    assert hits_resp.status_code == 200
    assert hits_resp.json()["total"] == 1
    assert hits_resp.json()["items"][0]["memory_title"] == "默认检索引擎"
    assert isinstance(RunMemoryHit.__tablename__, str)
