# Tasks: 030-followup-and-artifact-preview

- [x] **T001** 编写后端红灯单测（多轮追问上下文重建与 `turns` 累积、制品受界预览分类/截断/XSS 防护/缺失容错）
- [x] **T002** 编写前端红灯单测（已完成 Run 多轮历史展示与追问提交、产出制品点击在线预览 CSV/图片/Markdown）
- [x] **T003** 实现后端追问续跑链路（`POST /runs/{id}/followup`、`ReActRunner` 历史轮次注入与结果归档、`execute_run` 续跑与路由复用）
- [x] **T004** 实现后端制品受界预览服务与接口（`artifact_service.read_artifact_preview_async` + `GET /runs/{id}/artifacts/{artifact_id}/preview`）
- [x] **T005** 实现前端 API 对接、`ArtifactPreviewPanel` 通用预览组件（支持图片/Markdown/CSV 表格/JSON/代码）及 `RunDetailPage` / `ExecutionCard` 集成与多轮追问交互
- [x] **T006** 全量运行 `ruff`、`mypy`、`eslint`、`prettier`、`tsc`、`vitest`、`vite build` 门禁并提交代码
