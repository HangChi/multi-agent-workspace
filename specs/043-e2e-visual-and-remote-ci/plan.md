# Implementation Plan: 043 动态业务页视觉回归基线、全局文档收口与远端 E2E 实测

**Branch**: `feat/043-e2e-visual-and-remote-ci` | **Date**: 2026-12-26 | **Spec**: [spec.md](file:///Users/songhangchi/Project/Multi-Agent%20Workspace/specs/043-e2e-visual-and-remote-ci/spec.md)

## Technical Context

- **E2E & Visual**: Python `playwright` (`sync_playwright`), `Pillow` (`ImageChops`), `color_scheme="light"`, deterministic DOM text/timestamp stabilization, platform-aware baseline lookup (`screenshots/linux/<name>` optional override -> `screenshots/<name>`).
- **CI Workflow**: `.github/workflows/e2e.yml` (`ubuntu-latest`, `fonts-noto-cjk`, `pillow>=10.0`, Compose service hostname rewrite for `deploy/.env`, `seed_agent_templates.py`, `actions/upload-artifact@v7`).
- **Target Files**:
  - `e2e/tests/test_visual.py` & `e2e/tests/screenshots/*.png`：刷新 3 张隔离空态基线 + 新增 4 张动态业务页基线（`board-populated.png`、`projects-populated.png`、`project-schedule-modal.png`、`dashboard-populated.png`），比对失败自动导出 `actual` / `diff` 至 `e2e/.artifacts/`。
  - `.github/workflows/e2e.yml`：修正容器内 `postgres`/`redis` 连接串、安装 `fonts-noto-cjk` 与 `pillow`、执行 `seed_agent_templates.py`、升级 `upload-artifact@v7`。
  - `README.md`、`docs/README.md`、`docs/audit-followup-2026-11-20.md`、`docs/code-audit-2026-11-21.md`、`e2e/README.md`：同步 `040`–`043` 闭环状态。

## Verification Plan

1. 在本地隔离预发栈 `aw-stage` 上执行两轮完整 `e2e` 套件：第一轮生成/更新 7 张视觉基线，第二轮确认 **28 passed, 0 skipped, 0 failed**。
2. 执行后端全套门禁（`ruff`、`mypy`、空库 `alembic` 升降级、全量 `pytest --cov=app --cov-fail-under=85`）与前端全套门禁（`lint`、`format:check`、`typecheck`、`vitest`、`vite build`）。
3. 合入 `master`、清理本机临时测试容器（保留外部 `wikimind-postgres` 不动）、执行 `git push origin master` 并通过 `gh workflow run e2e.yml` 监控远端 GitHub Actions E2E 与 CI 工作流实测全绿。
