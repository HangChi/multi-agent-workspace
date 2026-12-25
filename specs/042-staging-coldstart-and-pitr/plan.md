# Implementation Plan: 042 隔离预发栈空库冷启动、Caddy 校验与中间点原位 PITR 演练

**Branch**: `feat/042-staging-coldstart-and-pitr` | **Date**: 2026-12-25 | **Spec**: [spec.md](file:///Users/songhangchi/Project/Multi-Agent%20Workspace/specs/042-staging-coldstart-and-pitr/spec.md)

## Technical Context

- **Container & Proxy**: Docker Compose v2, PostgreSQL 16 (`wal_level=replica`, `archive_mode=on`, `pg_basebackup`), Caddy 2 (`caddy:2-alpine`), MinIO self-built release image, Redis 7, FastAPI + Celery
- **Target Files**:
  - `backend/Dockerfile`：补充 `COPY scripts ./scripts`，支持无宿主机 Python 环境时直接在容器内执行空库 `bootstrap.py` 与 `seed_agent_templates.py`。
  - `deploy/docker-compose.yml`：参数化 `AW_CONTAINER_PREFIX`（默认 `aw`）及宿主机绑定端口（`AW_PG_PORT`、`AW_REDIS_PORT`、`AW_MINIO_API_PORT`、`AW_MINIO_CONSOLE_PORT`、`AW_MOCK_LLM_PORT`、`AW_PROMETHEUS_PORT`、`AW_GRAFANA_PORT`），补充 `FRONTEND_SENTRY_DSN` 透传，100% 保持默认 `aw` 行为不变。
  - `deploy/.env.staging.example`：开箱即用的 `APP_ENV=production` 隔离预发栈配置模板（Compose 内部服务名寻址 + 非冲突宿主机回环端口 `18080/25432/26379/19000/19001`）。
  - `deploy/verify/s24_staging_coldstart_smoke.py`：支持本机隔离预发栈 `--cold-start`（带防误删 `aw` 开发卷保护）与远端目标服务器 `--base` + `--ssh` 验收，含 `Caddyfile` 官方镜像语法校验、空库引导与全链路业务回归。
  - `deploy/backup/pitr_point_in_time_drill.sh`：中间点精确 `recovery_target_lsn` 误删找回 + 停服务原位替换 `pgdata` 数据卷恢复重接管演练脚本（带防误触 `aw-postgres` 保护）。
  - `specs/028-deploy-smoke/spec.md` & `deploy/backup/README.md`：更新实测记录与闭环状态。

## Verification Plan

1. 使用 `caddy:2-alpine` 实测校验 `deploy/Caddyfile`。
2. 在独立 `-p aw-stage` 预发栈上执行 `s24_staging_coldstart_smoke.py --cold-start`，记录从零建卷、迁移到 `0035`、容器内 `bootstrap` + `seed_agent_templates` 及业务验收实测结果。
3. 在运行中的 `aw-stage` 上执行 `deploy/backup/pitr_point_in_time_drill.sh`，实测「写入哨兵 → 归档 WAL → DELETE 误删 + 脏写 → 停服务原位替换 `pgdata` 恢复至删除前 LSN → 重新提升拉起全栈 → 断言被删数据找回且脏写回滚」。
