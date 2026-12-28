# Implementation Plan: 人机验收与交付体验深化（051）

**Branch**: `feat/051-review-diff-conflict-and-preview` | **Date**: 2026-12-28 | **Spec**: [spec.md](spec.md)

## Technical Context

- **Backend**: Python 3.12+ / FastAPI / SQLAlchemy 2.0 (async) / Alembic / Pydantic v2 / pytest
- **Frontend**: React 18 / TypeScript / Vite / TailwindCSS / TanStack Query / Vitest
- **Constraints**: 严守宪法原则（SDD + TDD、零外网 CDN 依赖、零 XSS / 零宿主机泄露、保持既有 030/048 测试零回归）。

## Constitution Check

- [x] **I. SDD + TDD**：先完成 `spec.md`、`plan.md`、`tasks.md`，先写失败测试再实现功能。
- [x] **III. 完整系统**：补齐 Alembic 迁移（`0044`）、权限归属校验、审计留证与前后端完整测试。
- [x] **安全边界**：HTML/SVG 页内渲染走 `sandbox=""` 零权限 `iframe` + 源码静态净化双防线，后端维持不吐出可执行 `image/svg+xml` data URI 约束；行级批注上限 50 条/每条 ≤2000 字符；非相关人返回 404，只读角色写操作返回 403。

## Architecture & Module Plan

### 1. Diff 行级内联批注与一键按批注续修（US1 / FR-001 ~ FR-003）
- **数据模型与迁移**：
  - `backend/app/models/coding_workflow.py`：`RunCodeChange` 新增 `inline_comments_json: Mapped[list[dict]]`（`JSON`，默认 `[]`）。
  - `backend/alembic/versions/0044_diff_inline_comments.py`：在 `run_code_changes` 表新增 `inline_comments_json` 非空列（默认 `'[]'`）。
- **Schema（`backend/app/schemas/coding_workflow.py`）**：
  - `DiffInlineComment`（`id`, `file_path`, `line_number`, `side`: `'add'|'del'|'context'`, `line_content`, `body`, `resolved`, `author_id`, `author_email`, `created_at`）
  - `DiffInlineCommentCreate`（`file_path`, `line_number >= 1`, `side`, `line_content`, `body` 1..2000）
  - `DiffInlineCommentPatch`（`resolved: bool`）
  - `ApplyReviewFollowupIn`（`extra_instruction: str = ""`）与 `ApplyReviewFollowupOut`（`run_id`, `status`, `turns`, `comment_count`, `prompt_preview`）
  - `RunCodeChangeOut` 新增 `inline_comments_json: list[DiffInlineComment]`。
- **服务层（`backend/app/services/git_workflow_service.py`）**：
  - `add_inline_comment`（校验 50 条上限、规范化路径与字段）
  - `update_inline_comment`（切换 `resolved` 状态）
  - `delete_inline_comment`
  - `build_review_followup_prompt(change, extra_instruction)`：将所有未解决行级批注按文件路径与行号分组拼装成结构化修复清单（含代码行上下文与修改要求）。
- **API（`backend/app/api/v1/coding_workflow.py`）**：
  - `POST /runs/{run_id}/code-diff/comments`：新增行级批注（写审计 `run_code_comment_add`）
  - `PATCH /runs/{run_id}/code-diff/comments/{comment_id}`：标记批注已解决/重新打开
  - `DELETE /runs/{run_id}/code-diff/comments/{comment_id}`：删除批注
  - `POST /runs/{run_id}/code-diff/apply-followup`：校验至少 1 条未解决批注或 `extra_instruction`，标记 `review_status='changes_requested'`，复用 `prepare_followup_turns` + `assert_execution_quotas` + `_enqueue` 触发跟进运行并写审计 `run_code_review_followup`。

### 2. 同项目并发分支文件冲突感知与预警（US2 / FR-004 ~ FR-005）
- **Schema**：
  - `FileConflictPeer`（`run_id`, `request_id`, `request_title`, `head_branch`, `review_status`, `pr_status`, `pr_url`, `overlapping_files`, `updated_at`）
  - `RunCodeConflictReport`（`run_id`, `project_id`, `has_conflicts`, `total_overlapping_files`, `peers`）
  - `ProjectCodeConflictPair` 与 `ProjectCodeConflictsOut`（项目级全部活跃冲突对）。
- **服务层（`backend/app/services/git_workflow_service.py`）**：
  - 纯函数 `compute_file_overlap(files_a, files_b) -> list[str]`（路径规范化 + 排序交集）
  - `detect_run_code_conflicts(db, run_id)`：仅查同 `project_id`、近 30 天内、`pr_status NOT IN ('merged', 'closed')`、非本 `run_id` 的 `RunCodeChange`，关联 `Run` + `Request` 返回标题与分支信息；项目为空时返回空列表。
  - `detect_project_code_conflicts(db, project_id, user_id)`：校验项目可见性，返回项目内所有存在文件重叠的活跃分支对。
- **API（`backend/app/api/v1/coding_workflow.py`）**：
  - `GET /runs/{run_id}/code-diff/conflicts`
  - `GET /projects/{project_id}/code-conflicts`

### 3. 交互式制品安全预览与多截图回放时间轴（US3 / FR-006 ~ FR-009）
- **后端（`backend/app/services/artifact_service.py`）**：
  - 保留 `.svg` / `.html` / `.htm` 返回 `kind="text"`（100% 兼容 030 安全边界与 `test_followup_and_artifact_preview.py`，绝不返回可执行 `image/svg+xml` data URI）。
  - 新增 `.mmd` / `.mermaid` → `kind="mermaid"`（按受界文本读取，256KB 上限）。
  - 新增 `.pdf` / `application/pdf` → `kind="pdf"`（受界读取前 8MB，复用 050 `document_parser.extract_document_detail` 返回规范化中文文本摘要或加密/扫描件清晰提示）。
- **前端**：
  - `frontend/src/components/run/artifactPreviewUtils.ts`：
    - `isPreviewableArtifact` 扩展支持 `.mmd`、`.mermaid`、`.pdf` 及 `application/pdf`；
    - 新增 `detectInteractiveMode(filename, kind)`（识别 `html` / `svg` / `mermaid` / `pdf`）；
    - 新增 `sanitizeIsolatedHtml(raw)` 与 `sanitizeIsolatedSvg(raw)`（移除 `<script>`、`<iframe>`、`on*` 事件属性与 `javascript:` 链接，再套入 `sandbox=""` 零权限 `iframe` 双保险）；
    - 新增纯离线 `renderOfflineMermaidSvg(source)`（解析常见 `flowchart`/`graph`/`sequenceDiagram`/`stateDiagram` 节点与有向边，零外部 CDN 生成清爽 SVG；无法识别的高级语法返回 `null` 优雅降级为源码视图）。
  - `frontend/src/components/run/ArtifactPreviewPanel.tsx`：支持 HTML/SVG 隔离 `iframe` 渲染（视图/源码双切）、Mermaid 离线渲染（图表/源码双切）与 PDF 页内文档预览。
  - `frontend/src/components/run/detail/RunArtifactList.tsx`：当制品中包含 ≥2 张光栅图片（`.png/.jpg/.jpeg/.webp/.gif`）时，顶部展示「截图回放时间轴」（支持前后翻页、序号指示、缩略标签切换与当前帧预览）。
  - `frontend/src/components/run/detail/RunCodeDiffPanel.tsx`：
    - 升级 Diff 渲染器：按 `diff --git` 与 `@@` 解析文件路径和精准行号，每行支持点击 `+` 添加行级批注、行下方内联展示批注卡片（支持标记已解决与删除）；
    - 顶部自动拉取并展示同项目文件冲突预警横幅（含重叠文件标签与直达对端 Run 链接）；
    - 提供「按批注让 Agent 续修」一键按钮（附可选补充说明），触发后刷新或回调通知运行详情进入运行态。
  - `frontend/src/i18n/index.ts`：同步补充 051 新增中/英双语词条。
