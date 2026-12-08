# 任务清单：前端 stdio MCP 服务器注册管理与上下游制品/前置依赖产出自动接力

**输入**：`specs/032-stdio-mcp-and-upstream-chaining/spec.md`  
**分支**：`feat/032-stdio-mcp-and-upstream-chaining`

## Phase 1：分支与规格初始化

- [x] T001 创建特性分支 `feat/032-stdio-mcp-and-upstream-chaining` 并编写 `spec.md` 与 `tasks.md`

## Phase 2：测试先行（Red-Green TDD 红灯阶段）

- [x] T002 [P] 在 `backend/tests/unit/test_upstream_chaining.py` 编写上游阶段制品加载/同名去重/缺失降级、沙箱 `/workspace/upstream` 按需只读挂载、提示词清单预览及前置依赖需求产出摘要（单 Agent / `pipeline` / `fan_out` / 截断预算）的红灯测试
- [x] T003 [P] 在 `frontend/src/components/admin/__tests__/ExternalToolServersStdio.test.tsx` 编写 `ExternalToolServers` 的 `HTTP` / `stdio` 注册表单切换、白名单命令与敏感环境变量拦截、`createExternalServer` 提交、零工具服务器展示及 `validateExternalServer` 重新探测的红灯测试

## Phase 3：后端上下游制品挂载与前置依赖结论接力实现

- [x] T004 在 `backend/app/services/artifact_service.py` 新增 `UpstreamArtifactRef`、`LoadedUpstreamArtifact`、`load_upstream_artifacts` 与 `load_upstream_artifacts_async`
- [x] T005 在 `backend/app/executors/sandbox_client.py`、`backend/app/executors/sandbox.py` 与 `backend/app/executors/catalog.py` 新增 `UPSTREAM_DIR = "/workspace/upstream"` 按需只读 `tmpfs` 卷挂载与 `set_upstream_files` 支持
- [x] T006 在 `backend/app/tasks/execute_run.py` 实现前置依赖需求产出提取 `_load_dependency_context_summary` 与工作流上游阶段制品接力 `_load_upstream_stage_artifacts` / `_build_upstream_artifacts_section`，并在 `_execute` 中自动注入沙箱与提示词

## Phase 4：前端 stdio / HTTP MCP 服务器可视化注册与重新探测界面实现

- [x] T007 在 `frontend/src/api/external.ts` 新增 `CreateExternalServerPayload`、`createExternalServer`、`validateExternalServer` 并补齐 `ExternalServer` 验证摘要字段类型
- [x] T008 新增 `frontend/src/components/admin/externalMcpUtils.ts`（白名单命令校验、敏感 `env_keys` 校验、参数解析辅助）并在 `frontend/src/components/admin/ExternalToolServers.tsx` 实现注册弹层、`HTTP / stdio` 切换、无工具服务器状态行展示与一键重新探测按钮
- [x] T009 同步更新 `README.md` 中关于 `024` MCP `stdio` 前端注册表单的说明

## Phase 5：全量门禁验证与提交

- [x] T010 运行后端 `ruff format --check`、`ruff check`、`mypy app`、`pytest` 单元测试并确认全绿
- [x] T011 运行前端 `eslint --max-warnings=0`、`format:check`、`typecheck`、`vitest`、`vite build` 并确认全绿，更新规格与任务状态并提交代码
