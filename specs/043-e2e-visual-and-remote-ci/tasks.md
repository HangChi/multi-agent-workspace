# Tasks: 043 动态业务页视觉回归基线、全局文档收口与远端 E2E 实测

- [X] T001 编写 `specs/043-e2e-visual-and-remote-ci/{spec.md,plan.md,tasks.md}` 并提交规格文档
- [X] T002 [US1] 升级 `e2e/tests/test_visual.py`（隔离空态与确定性业务种子账号、DOM 动态字段归一化、7 张静态+动态业务页基线生成与双轮零 skip 验证）
- [X] T003 [US2] 修复 `.github/workflows/e2e.yml`（Compose 内部主机名、`fonts-noto-cjk`、`pillow`、内置模板种子、`upload-artifact@v7`）
- [X] T004 [US2] 同步更新 `README.md`、`docs/README.md`、`docs/audit-followup-2026-11-20.md`、`docs/code-audit-2026-11-21.md` 与 `e2e/README.md`
- [X] T005 运行前后端全量 CI 门禁，合入 `master`，推送 `origin/master` 并触发远端 GitHub Actions `e2e.yml` 实测验证全绿
