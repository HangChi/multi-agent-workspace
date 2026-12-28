# Research Notes: 052 融入团队日常工作流

## R-01: 反向 MCP Server 协议形态与鉴权复用
- **Decision**: 在 `/api/v1/mcp` 提供无状态 Streamable HTTP JSON-RPC 2.0 端点（协议版本 `2025-03-26` / `2024-11-05` 兼容），认证直接复用 `Authorization: Bearer aw_live_...` 或 `X-API-Key`。
- **Rationale**: Cursor、Claude Desktop、VS Code Copilot 等主流客户端均原生支持 Streamable HTTP MCP + Bearer Header，零额外进程或连接状态维护，同时天然复用平台既有的 API Key 作用域、独立月配额、吊销与审计体系。

## R-02: IM 线程追问的安全路由边界
- **Decision**: 持久化 `im_thread_bindings(integration_id, thread_key -> request_id, run_id)`，以 `(integration_id, thread_key)` 复合唯一键隔离不同机器人配置；收到同线程消息时仅在 `run.status in {'needs_input', 'completed'}` 时走回复/追问，其余状态安全回退新建需求并覆盖最新绑定。
- **Rationale**: 既满足群聊/线程内自然连续追问体验，又避免向已失败/已取消/运行中的 Run 强行灌入消息破坏状态机不变量。

## R-03: 知识库增量同步与幂等去重
- **Decision**: 在 `KnowledgeDocument` 上挂 `sync_source_id` + `external_key`（URL 源为规范化 URL，Git 源为仓库内相对路径），同步时先比对 `content_hash`：哈希一致直接跳过（零写库与零向量重算），哈希变化原地更新文档内容并调用既有 `sync_kb_doc_chunks` 重建切片。
- **Rationale**: 复用 047 既有持久化分块管线，保证重复同步零重复文档、零额外 Embedding 费用。
