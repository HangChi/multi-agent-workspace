# Feature Specification: 隔离预发栈空库冷启动、Caddy 校验与中间点原位 PITR 演练（042）

**Feature Branch**: `feat/042-staging-coldstart-and-pitr`  
**Created**: 2026-12-25  
**Status**: Implemented  
**Supersedes / Closes Gaps In**: `specs/028-deploy-smoke/spec.md`

## 背景与目标

`028-deploy-smoke` 留下了三项明确挂账的部署与灾备验证缺口：
1. **空库冷启动未验证**：`deploy/docker-compose.yml` 此前写死容器名 `aw-*` 与宿主机端口 `5432/6379/9000/9001`，且 `backend/Dockerfile` 未打包 `scripts/{bootstrap.py,seed_agent_templates.py}`，无法在不污染既有开发栈或同机其他服务（如占用 `5432` 的外部库）的前提下验证 `down -v` 从零建库、迁移、容器内引导初始化与核心业务链路。
2. **Caddy 生产反代配置未做官方语法校验**：`deploy/Caddyfile` 尚未通过真实 `caddy validate` 校验。
3. **PITR 仅验证 `immediate` 一致点，未验证「中间时间点误删找回 + 停服务原位替换数据卷重接管」**：`pitr_restore_drill.sh` 仅在旁路临时容器中恢复到基础备份结束点，未验证「备份后写入业务记录 → 记录 LSN 并归档 WAL → 误删数据并写入脏数据 → 停服务原位替换 `pgdata` 恢复至删除前 LSN → 重新提升为主库拉起全栈并确认被删数据回归、误删后脏数据消除」。

同时支持通过 `--base` + `--ssh` 参数无缝复用同一套 `s24_staging_coldstart_smoke.py` 对任意远端物理/云主机执行上线验收。

## User Stories & Acceptance Criteria

### User Story 1 - 隔离预发栈从零空库冷启动与容器内自引导 (Priority: P1)

运维在全新服务器或同机隔离预发环境（`-p aw-stage`，独立端口与独立卷）从零拉起 `APP_ENV=production` 全栈，无需宿主机 Python 环境即可完成管理员与内置模板引导并通过业务验收。

**Acceptance Scenarios**:
1. **Given** `deploy/docker-compose.yml` 默认值保持 `aw-*` 与 `8080/5432/6379/9000` 100% 向后兼容，**When** 以 `PROJECT=aw-stage` 及独立端口执行 `down -v` + `up -d --build`，**Then** 全新空卷自动完成 `alembic upgrade head`（到达最新 head `0035_org_governance_and_schedule`），`api`/`worker`/`beat`/`frontend`/`dns-proxy` 全部健康，且不影响宿主机既有 `5432` 服务或 `aw` 开发卷。
2. **Given** 全新空库冷启动就绪且 `deploy/Caddyfile` 通过 `caddy validate`，**When** 在 `aw-stage-api` 容器内执行 `python scripts/bootstrap.py` 与 `python scripts/seed_agent_templates.py` 并运行 `s24_staging_coldstart_smoke.py`，**Then** 健康检查、迁移版本、Celery 任务注册、客户端配置、组织治理/排期、项目角色（`s15`）、邀请码审批（`s22`）及外部通知投递（`s14`）全部通过。

---

### User Story 2 - 精确中间 LSN 误删找回与原位换卷 PITR 实测 (Priority: P1)

运维在预发栈实测模拟「基础备份后新增关键数据 → 随后发生人为 `DELETE` 误删与后续脏写 → 停应用与数据库 → 原位替换 `pgdata` 数据卷按 `recovery_target_lsn` 精确恢复并重新提升接管流量」。

**Acceptance Scenarios**:
1. **Given** `aw-stage-postgres` 开启 `archive_mode=on` 并完成 `pg_basebackup.sh` 基础备份，**When** 插入哨兵记录 `PITR-SENTINEL-*`、记录删除前 `TARGET_LSN` 并归档 WAL，随后 `DELETE` 该哨兵记录并插入灾难后记录 `PITR-POST-DISASTER-*` 再归档 WAL，**Then** 恢复前库内哨兵记录数为 `0`、灾难后记录数为 `1`。
2. **Given** 执行 `deploy/backup/pitr_point_in_time_drill.sh` 停止 `aw-stage` 应用与数据库、清空并重铺 `aw-stage_pgdata`、配置 `recovery_target_lsn = TARGET_LSN` 启动提升并重拉 `api`/`worker`/`beat`，**Then** `pg_is_in_recovery()` 为 `false`、`/api/v1/health/ready` 返回 `200`、被删哨兵记录数恢复为 `1`、误删后脏记录数为 `0`。
