# Tasks: 047 RAG 知识库规模化与长期记忆治理

- [x] T001 编写 `spec.md`、`plan.md`、`tasks.md`
- [x] T002 扩展 `config.py`（Reranker 与 pgvector 配置）与 `deploy/docker-compose.yml`（`pgvector/pgvector:pg16`）
- [x] T003 新增 `models/knowledge_base.py`，扩展 `models/memory.py`，编写 `0042_rag_knowledge_base_and_memory_governance.py` 迁移
- [x] T004 增强 `document_parser.py` 多格式知识库文本提取与 `embedding_service.py` 持久化向量 / Reranker 能力
- [x] T005 升级 `project_context_service.py`（提升上限至 200、持久化增量分块、文件上传与 Hit Testing）
- [x] T006 实现 `schemas/knowledge_base.py`、`services/knowledge_base_service.py`、`api/v1/knowledge_bases.py` 及 `api/v1/projects.py` 上传/切片/命中测试端点
- [x] T007 升级 `schemas/memory.py`、`services/memory_service.py`、`api/v1/memories.py`（写入冲突消解、置信度衰减、Run 记忆溯源）
- [x] T008 接入 `tasks/execute_run.py` 与 `executors/memory_tools.py`、`executors/knowledge.py`（挂载知识库合并检索 + 记忆溯源记录）
- [x] T009 构建前端 `/settings/knowledge` 页面、升级 `ProjectContextDialog` 并新增 Run 详情「记忆溯源」面板
- [x] T010 编写后端单测/集成测试与前端测试，跑通全量质量门禁并更新 `README.md`
