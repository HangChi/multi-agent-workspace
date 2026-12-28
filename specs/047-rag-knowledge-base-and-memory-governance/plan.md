# Implementation Plan: 047 RAG 知识库规模化与长期记忆治理

## 架构设计

1. **数据库层（迁移 `0042_rag_knowledge_base_and_memory_governance`）**：
   - 新增表：`knowledge_bases`、`knowledge_documents`、`knowledge_chunks`、`knowledge_base_mounts`、`run_memory_hits`。
   - 迁移脚本通过 PostgreSQL `DO $$ BEGIN CREATE EXTENSION IF NOT EXISTS vector; EXCEPTION WHEN OTHERS THEN NULL; END $$;` 安全探测 `pgvector`；若扩展可用则自动在 `knowledge_chunks` 添加 `embedding_vec vector(1536)` 列及 HNSW 余弦索引；同时保留 `embedding_json` 保证所有 PostgreSQL 16 环境 100% 兼容。
   - 更新 `deploy/docker-compose.yml` 的 PostgreSQL 镜像为 `pgvector/pgvector:pg16`。
   - 扩展 `memory_entries`：`confidence`、`status`、`superseded_by_id`、`access_count`、`last_accessed_at`、`expires_at`、`embedding_json`。

2. **检索与重排管线**：
   - `embedding_service.py`：保留进程内 L1 LRU，新增持久化切片向量批量读写、pgvector HNSW 查询探测以及可选外部 Reranker HTTP 客户端（经 `net_guard` SSRF 校验，失败开放回退至 RRF）。
   - `knowledge_base_service.py` + `project_context_service.py`：统一增量分块同步（基于 `content_hash` 去重，不重复向量化未修改切片）、混合检索（BM25 + 持久化向量 + 可选 Reranker）与 Hit Testing。

3. **长期记忆治理引擎**：
   - `memory_service.py`：实现 `reconcile_memory_on_write`（重复合并 + 矛盾覆盖）、`compute_memory_decay_weight`（置信度 × 90 天半衰期衰减 × 过期过滤）、`record_run_memory_hits` 与 `sweep_expired_memories`。

4. **前端工作台**：
   - 新增 `/settings/knowledge` 知识库工作台（创建知识库、文件上传/粘贴文本、切片预览、Hit Testing 召回命中测试、项目/Agent 挂载）。
   - 增强 `ProjectContextDialog` 支持上传文档文件、命中测试与记忆置信度/状态展示。
   - Run 详情页新增 `记忆溯源` 面板（`RunMemoryHitsPanel`）展示本次执行实际引用的用户/项目长期记忆与命中分值。
