# Feature Specification: 动态业务页视觉回归基线、全局文档收口与远端 GitHub Actions E2E 实测（043）

**Feature Branch**: `feat/043-e2e-visual-and-remote-ci`  
**Created**: 2026-12-26  
**Status**: Implemented  
**Extends**: `specs/025-visual-baseline/spec.md` & `.github/workflows/e2e.yml`

## 背景与目标

收口最后两项工程与质量保障挂账项，并完成全仓文档一致性同步：
1. **扩展动态数据业务页视觉回归基线**：
   - `025-visual-baseline` 仅覆盖登录页、看板空态与模板页空态 3 张静态空态图（且随 `029`–`040` 单色视觉迭代与通知角标累积需刷新隔离）。
   - 本特性为视觉回归引入独立纯净的空态账号与确定性业务种子账号，配合 DOM 动态元素归一化（消除动态相对时间、当期日期、随机邮箱缩写与光标闪烁），新增 **4 张含真实业务数据的动态核心页面基线**（经典看板多卡片与依赖阻塞态、项目管理列表态、039 项目排期甘特图与关键路径弹窗、运营仪表盘总览），合计 **7 张全覆盖视觉基线**。
2. **打通并实测远端 GitHub Actions `.github/workflows/e2e.yml`**：
   - 修复 `e2e.yml` 此前从未在远端运行过的四处潜在阻塞点：`deploy/.env.example` 中 `DATABASE_URL`/`REDIS_URL` 指向 `localhost` 而非 Compose 服务名 `postgres`/`redis`、缺少 `pillow` 视觉比对依赖、Linux Runner 缺少 `fonts-noto-cjk` 中文字体、以及 `actions/upload-artifact` 版本对齐至 `@v7`；同时在 CI 中注入内置 Agent 模板种子。
   - 推送 `master` 至远端并通过 `gh workflow run e2e.yml` 触发真实 GitHub Actions 运行直至全绿通过。
3. **全局文档与审计台账收口**：
   - 同步更新 `README.md`、`docs/README.md`、`docs/audit-followup-2026-11-20.md`、`docs/code-audit-2026-11-21.md` 与 `e2e/README.md`，挂载 `040`–`043` 规格索引并清理已闭环的历史「未接入前端 Sentry / 多 Worker 未聚合 / P4 P5 未修 / 仅覆盖 3 个空态页 / e2e.yml 未远端实测」表述。

## User Stories & Acceptance Criteria

### User Story 1 - 隔离空态与确定性动态业务页视觉基线 (Priority: P1)

前端或全栈改动后执行 `pytest e2e`，不仅校验空壳页面不走样，还能自动校验承载真实需求卡片、依赖徽章、项目操作栏、甘特排期横道与仪表盘指标卡的动态业务页面布局不退化。

**Acceptance Scenarios**:
1. **Given** 套件中其他用例向共享账号 `owner`/`mate` 发送通知或新建随机项目，**When** 运行 `test_visual.py` 全部 7 条视觉基线用例，**Then** 专用空态账号与专用业务种子账号不受前置用例污染，7 张截图（`login.png`、`board-empty.png`、`templates-empty.png`、`board-populated.png`、`projects-populated.png`、`project-schedule-modal.png`、`dashboard-populated.png`）全部在 ≤2% 像素容差内通过且 `0 skipped`。

---

### User Story 2 - 远端 GitHub Actions E2E 工作流实测通过与全局文档对齐 (Priority: P1)

仓库推送到 GitHub 后，`.github/workflows/e2e.yml` 在全新 `ubuntu-latest` Runner 上从零构建拉起全栈并跑通全部常驻 E2E 与视觉回归用例。

**Acceptance Scenarios**:
1. **Given** 代码合入 `master` 并推送至 `origin`，**When** 触发 `gh workflow run e2e.yml`，**Then** 远端 Runner 成功构建并启动 Compose 全栈、完成迁移与种子注入、通过全部 E2E 功能与视觉基线测试并正常收栈，工作流状态为 `completed / success`。
2. **Given** `040`–`043` 全部合入，**When** 检视 `README.md`、`docs/README.md`、两份审计报告与 `e2e/README.md`，**Then** 所有特性编号（`001`–`043`）、架构限制说明与实测结论均与真实代码一致。
