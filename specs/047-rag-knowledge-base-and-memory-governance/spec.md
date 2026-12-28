# Feature Specification: RAG 知识库规模化与长期记忆治理（047）

**Feature Branch**: `047-rag-knowledge-base-and-memory-governance`
**Created**: 2026-12-28
**Status**: Implemented

## 1. 背景与目标

对标 Dify RAG Pipeline、Mem0 与 Letta，解决当前系统在知识库与长期记忆方面的三大基础设施瓶颈：
1. **向量持久化（pgvector + DB 分块索引）替代进程内 LRU 缓存**：消除单 Worker 进程重启清零、多副本不共享以及项目知识库 `MAX_DOCS_PER_PROJECT = 30` 的硬瓶颈。
2. **知识库产品化增强**：支持直接上传 PDF / Docx / Markdown / Excel / CSV / TXT 自动解析分块；引入跨项目/团队级全局知识库（可挂载到多个项目或 Agent）、切片预览、召回命中测试（Hit Testing）与可选 Reranker 重排。
3. **长期记忆冲突消解与治理**：写入时自动去重、合并或覆盖矛盾事实（`superseded`），支持置信度（`confidence`）与过期/时间衰减（`expires_at` / half-life decay），并记录每次 Run 实际引用的记忆溯源（`run_memory_hits`）。

## 2. 功能需求

- **FR-001 持久化分块与向量存储**：新增 `knowledge_chunks` 表存储文档切片、内容哈希（增量更新跳过未变更切片）、向量 `embedding_json`；当 PostgreSQL 启用 `pgvector` 扩展时同步写入 `embedding_vec vector(1536)` 并使用 HNSW 索引加速，无扩展时无损降级为 DB 持久化向量计算。
- **FR-002 全局知识库与挂载**：新增 `knowledge_bases`、`knowledge_documents`、`knowledge_base_mounts` 表，支持 `private` / `team` 可见范围，允许挂载到任意有权限的 Project 或 Agent；Run 执行时自动合并项目文档与已挂载全局知识库文档。
- **FR-003 多格式文件上传解析**：复用并增强 `document_parser.py`，为项目知识库与全局知识库提供 `multipart/form-data` 文件上传接口，自动提取 PDF / Docx / XLSX / Markdown / TXT / CSV 文本并分块入库；项目文档上限提升至 200 篇。
- **FR-004 切片预览、召回命中测试与可选 Reranker**：提供文档切片列表接口与 Hit Testing 接口，返回 BM25 词法分、向量相似度分、Reranker 重排分及综合得分；支持 OpenAI/Cohere/Jina 兼容 `/rerank` HTTP 接口（带 SSRF 校验，失败开放降级为本地 RRF）。
- **FR-005 记忆写入冲突消解与衰减**：扩展 `memory_entries` 增加 `confidence`、`status`（`active`/`superseded`/`expired`）、`superseded_by_id`、`access_count`、`last_accessed_at`、`expires_at`、`embedding_json`。写入时检测重复（合并并提升置信度）或矛盾事实（自动将旧条目标记为 `superseded` 并指向新条目）；召回时综合相似度、置信度、置顶与时间衰减，并过滤已过期/已覆盖条目。
- **FR-006 Run 记忆命中可视化溯源**：新增 `run_memory_hits` 表与 `GET /api/v1/runs/{run_id}/memory-hits` 接口，记录每次 Run 在提示词注入或 `memory_search` 工具调用中引用的记忆条目、得分与置信度，并在 Run 详情页展示「记忆溯源」标签页。
