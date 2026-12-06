# Feature Specification: 已完成 Run 多轮追问续跑与制品页内在线预览（030）

**Status**: Implemented（2026-12-06）

## 问题陈述

1. **已完成运行无法继续对话微调（#4）**：此前 `Run` 一旦进入 `completed` 终态即完全冻结，`POST /runs/{id}/reply` 仅服务 `needs_input` 挂起态。当业务成员对 Agent 初版结论、代码或报表想追加一句「按季度拆细」「再画一张同比折线图」时，只能重新建单重跑，既丢失已有上下文又重复消耗前序推理成本。
2. **产出制品必须盲下到本地才能查看（#9）**：沙箱产出的 Markdown 报告、CSV/TSV 数据表、JSON 结果、Python/SQL 脚本及 PNG/JPEG/WebP 图表在运行详情页与沙箱执行卡里只有「下载」按钮；并且对象存储预签名直链受跨源 CORS 与内外网 Host 签名差异限制，前端无法直接 `fetch` 预览。

## 用户故事

- **US1（多轮追问续跑）**：作为业务成员，我在运行完成后可以在运行详情页直接输入追问或修改意见并继续执行；Agent 会带着前序轮次的完整对话历史（含上一轮最终回答与历史追问）及原始需求附件，从当前步骤序号往后续写步骤、累加成本，并在结果区保留历轮对话时间线。
- **US2（制品页内在线预览）**：作为业务成员，我在运行详情页「产出制品」或沙箱卡片「执行制品」中点击「预览」，即可在页内直接渲染图片（PNG/JPEG/WebP/GIF）、排版 Markdown、表格化预览 CSV/TSV、格式化查看 JSON 与代码文本，无需跳转下载且不受对象存储 CORS 限制。

## 功能需求（FR）

- **FR-001（已完成运行追问续跑接口）**：新增 `POST /api/v1/runs/{run_id}/followup`（归属与项目写权限校验一致）：
  - 仅允许 `status == "completed"` 且非 `fan_out`/`pipeline` 编排占位父 Run 发起追问；非法状态或编排占位父 Run 返回 `409 CONFLICT`；
  - 自动将首轮回答（若尚未归档进 `result.turns`）与本次用户追问追加至 `run.result["turns"]`，保留历史步骤、历史制品与累计成本（`cost_micros`），将 `run` 状态推进至 `running`（关联已完成需求同步拉回 `running`），记录 `run_followup` 审计并入队执行。
- **FR-002（多轮上下文重建与路由保持）**：Worker 执行追问续跑时：
  - 将 `run.result["turns"]` 中的历史 `assistant` / `user` 轮次按序注入 `ReActRunner` 初始消息序列（位于原始需求之后），新一轮完成后自动把最新回答追加回 `result.turns` 并更新 `result.answer`；
  - `router` 智能路由运行在续跑时优先复用首次选定的成员 Agent，保持同一对话主体与工具快照一致。
- **FR-003（鉴权受界制品预览接口）**：新增 `GET /api/v1/runs/{run_id}/artifacts/{artifact_id}/preview`：
  - 严格复用 `_get_owned_run` 与跨 Run 归属校验（未授权或跨 Run 返回 `404`）；
  - 文本类制品（Markdown / CSV / TSV / JSON / 代码与纯文本）在服务端最多读取前 `256 KiB` UTF-8 内容返回并标注 `truncated`，防止大文件撑爆内存与带宽；
  - 光栅图片制品（`image/png`、`image/jpeg`、`image/webp`、`image/gif`，≤ 8MB）返回安全 `data:` URI；SVG/HTML 一律按纯文本源码预览（不作为可执行富媒体注入 DOM，杜绝存储型 XSS）；其他二进制格式或超大图片返回 `kind="unsupported"` 引导下载。
- **FR-004（前端追问工作台与内联制品预览器）**：
  - `RunDetailPage` 在可追问的 `completed` 运行下展示多轮对话历史（历轮回答 + 用户追问气泡）与底部「继续追问」输入栏（支持 Enter 快捷提交、提交后自动切回实时流视图跟踪新步骤）；
  - 抽离通用 `ArtifactPreviewPanel` 组件并在 `RunDetailPage` 与 `ExecutionCard` 两处制品列表接入「预览 / 收起预览」切换，支持图片自适应展示、Markdown 安全渲染、CSV/TSV 表格视图（含行列统计）、JSON 格式化与纯文本复制。

## 成功标准（SC）

- **SC-001**：既有 `state_machine` 与 `POST /runs/{id}/reply`（仅 `needs_input`）契约 100% 保持不变；`POST /runs/{id}/followup` 支持连续 2 轮及以上追问，历史步骤序号单调递增、不删旧步骤与旧制品。
- **SC-002**：制品预览完全经由带鉴权的后端受界接口获取，不向浏览器暴露未授权对象、不受 MinIO CORS 阻塞，超长文本（> 256 KiB）100% 截断保护并明确提示。
- **SC-003**：SVG/HTML 制品预览零脚本执行风险（无 `dangerouslySetInnerHTML`）。
- **SC-004**：前后端静态检查、类型检查、单元测试与前端生产构建 100% 通过。
