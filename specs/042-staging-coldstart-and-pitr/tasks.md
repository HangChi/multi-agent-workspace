# Tasks: 042 隔离预发栈空库冷启动、Caddy 校验与中间点原位 PITR 演练

- [X] T001 编写 `specs/042-staging-coldstart-and-pitr/{spec.md,plan.md,tasks.md}` 并提交规格文档
- [X] T002 [US1] 更新 `backend/Dockerfile`（打包 `scripts/`）、参数化 `deploy/docker-compose.yml` 容器前缀与端口、新增 `deploy/.env.staging.example`
- [X] T003 [US1] 编写 `deploy/verify/s24_staging_coldstart_smoke.py`（含 Caddyfile 官方校验、空库冷启动保护、容器内自引导、本地/远端 SSH 双模验收）
- [X] T004 [US2] 编写 `deploy/backup/pitr_point_in_time_drill.sh`（备份 → 哨兵写入与 LSN 锚定 → DELETE 误删与脏写 → 停服务原位换卷按 LSN 恢复提升 → API 就绪与数据回归断言）
- [X] T005 在隔离预发栈 `aw-stage` 上完整跑通空库冷启动 Smoke 与原位中间点 PITR 演练，更新 `specs/028-deploy-smoke/spec.md` 与 `deploy/backup/README.md` 实测记录，提交并合并至 `master`
