# Implementation Plan: 融入团队日常工作流（052）

**Branch**: `feat/052-workbench-mcp-im-and-kb-sync` | **Date**: 2026-12-28 | **Spec**: [spec.md](spec.md)

## Technical Context

- **Backend**: Python 3.12+ / FastAPI / SQLAlchemy 2.0 (async) / Alembic / Celery Beat / Pydantic v2 / pytest
- **Frontend**: React 18 / TypeScript / Vite / TailwindCSS / TanStack Query / Vitest
- **Constraints**: 严格复用既有 `ApiKey` 作用域/月配额、`net_guard` SSRF 防护、`CredentialCipher` Fernet 密钥环、`document_parser` 解析能力与审计体系。

## Architecture & Module Plan

### 1. 工作台反向 MCP Server（US1 / FR-001 ~ FR-003）
- **`backend/app/services/workbench_mcp_service.py`**：
  - 声明 8 个核心工具元数据与 JSON Schema（`list_requests`、`create_request`、`list_agents_and_groups`、`assign_request`、`get_run_status`、`get_run_code_diff`、`search_knowledge`、`followup_run`）。
  - 实现 JSON-RPC 2.0 调度器 `handle_mcp_jsonrpc(db, user, api_key, payload)`：支持 `initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`；每个工具调用前强制校验 `viewer` 禁写、API Key 作用域与配额，写操作记录审计日志。
- **`backend/app/api/v1/workbench_mcp.py`**：
  - `POST /api/v1/mcp`：对外标准 Streamable HTTP MCP JSON-RPC 2.0 端点。
  - `GET /api/v1/mcp/manifest`：返回接入端点地址、工具清单与标准客户端配置 JSON 模板。
  - 在 `backend/app/main.py` 注册 `workbench_mcp_router`。
- **前端**：新增 `frontend/src/components/integrations/McpServerPanel.tsx` 并接入 `IntegrationsPage.tsx`。

### 2. 企业微信 / 钉钉双向交互与 IM 线程追问（US2 / FR-004 ~ FR-005）
- **模型与迁移**：
  - `backend/app/models/open_ecosystem.py`：`ImBotIntegration` 平台约束放宽为 `('feishu', 'slack', 'wecom', 'dingtalk')`；新增 `ImThreadBinding`（`(integration_id, thread_key)` 唯一映射至最近 `request_id` / `run_id`）。
- **服务与 API**：
  - `backend/app/schemas/open_ecosystem.py`：`ImPlatform = Literal["feishu", "slack", "wecom", "dingtalk"]`。
  - `backend/app/services/im_integration_service.py`：
    - 新增企业微信 SHA-1 验签（`verify_wecom_signature`）与钉钉 HMAC-SHA256 Base64 验签（`verify_dingtalk_signature`）；
    - 新增 `handle_wecom_callback` 与 `handle_dingtalk_callback`（URL 校验、审批按钮直通、`@机器人` 建单）；
    - 新增统一线程路由 `_handle_im_thread_message`：若绑定 Run 为 `needs_input` 则投递补充回复恢复执行，若为 `completed` 则触发多轮追问（经配额校验），否则新建需求并更新 `ImThreadBinding`。
  - `backend/app/api/v1/im_integrations.py`：新增 `GET|POST /integrations/im/wecom/{callback_token}` 与 `POST /integrations/im/dingtalk/{callback_token}`。
- **前端**：更新 `frontend/src/api/integrations.ts` 与 `frontend/src/components/integrations/ImBotsPanel.tsx`。

### 3. 全局知识库外部文档源增量同步（US3 / FR-006 ~ FR-009）
- **模型与迁移**：
  - `backend/app/models/knowledge_base.py`：新增 `KnowledgeSyncSource`；`KnowledgeDocument` 新增 `sync_source_id` 与 `external_key`。
  - `backend/alembic/versions/0045_workbench_mcp_im_and_kb_sync.py`：统一承载 052 表结构升级与降级。
- **服务、定时任务与 API**：
  - `backend/app/schemas/knowledge_base.py`：新增 `KnowledgeSyncSourceCreate` / `Update` / `Out` / `SyncRunResult`。
  - `backend/app/services/knowledge_sync_service.py`：实现同步源 CRUD、`sync_source_now(db, kb_id, source_id, user_id)`（URL 经 `validate_and_pin_url` + `pinned_http_request` 拉取并复用 `document_parser.extract_knowledge_detail`；`git_repo` 复用 `ProjectGitRepo` 受界读取指定路径前缀文档；按 `content_hash` 实现新增/更新/跳过三态增量入库）及 `scan_due_sync_sources(db)`。
  - `backend/app/api/v1/knowledge_bases.py`：新增同步源管理与手动触发端点。
  - `backend/app/tasks/index_knowledge.py` & `celery_app.py`：接入每小时定时扫描任务 `scan_due_kb_sync_sources`。
- **前端**：更新 `frontend/src/api/knowledgeBases.ts` 与 `frontend/src/pages/KnowledgeBasePage.tsx`（新增「数据源同步」页签）。
