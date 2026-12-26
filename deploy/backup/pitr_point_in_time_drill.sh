#!/usr/bin/env bash
# 精确中间点（LSN）误删找回 + 停服务原位换卷 PITR 恢复演练（042）。
#
# 闭合 028 与 deploy/backup/README.md 中的两项未验缺口：
# 1. 不再只测 `recovery_target = 'immediate'`，而是真实制造：
#      基础备份 → 插入哨兵记录 PITR-SENTINEL-<stamp> → 记录删除前 TARGET_LSN 并归档 WAL
#      → 人为 DELETE 哨兵记录并写入灾难后脏记录 PITR-POST-DISASTER-<stamp> → 归档 WAL；
# 2. 不再只在旁路容器跑完即弃，而是完整走一遍真实主机故障恢复 5 步：
#      停止预发栈 api/worker/beat/postgres → 清空并重铺原位 pgdata 命名卷
#      → 写入 restore_command + recovery_target_lsn + recovery.signal
#      → 重新启动原 postgres 实例直至重放完成自动 promote（pg_is_in_recovery()=f）
#      → 重新拉起 api/worker/beat 通过 /api/v1/health/ready 门禁
#      → 断言被删哨兵记录恢复为 1 条、灾难后脏记录回滚为 0 条！
#
# 安全红线：默认仅允许作用于隔离预发栈（PROJECT=aw-stage），拒绝触碰开发栈 aw 或其它容器。
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
PROJECT="${PROJECT:-aw-stage}"
PREFIX="${AW_CONTAINER_PREFIX:-aw-stage}"
COMPOSE_FILE="${COMPOSE_FILE:-${APP_DIR}/deploy/docker-compose.yml}"
ENV_FILE="${ENV_FILE:-${APP_DIR}/deploy/.env.staging.example}"
PG_CONTAINER="${PG_CONTAINER:-${PREFIX}-postgres}"
PG_USER="${POSTGRES_USER:-aw}"
PG_DB="${POSTGRES_DB:-agent_workbench}"
PGDATA_VOLUME="${PGDATA_VOLUME:-${PROJECT}_pgdata}"
WAL_VOLUME="${WAL_VOLUME:-${PROJECT}_pgwal}"
FRONTEND_PORT="${FRONTEND_PORT:-18080}"
BACKUP_DIR="${BACKUP_DIR:-$(mktemp -d /tmp/aw-pitr-042-XXXXXX)}"
KEEP_BACKUP_DIR="${KEEP_BACKUP_DIR:-0}"

log() { printf '[pitr-042 %s] %s\n' "$(date +%H:%M:%S)" "$*"; }
die() { printf '[pitr-042] FAIL: %s\n' "$*" >&2; exit 1; }

if [ "$PROJECT" = "aw" ] || [ "$PG_CONTAINER" = "aw-postgres" ] || [ "$PG_CONTAINER" = "wikimind-postgres" ]; then
  if [ "${ALLOW_NON_STAGING:-0}" != "1" ]; then
    die "安全拦截：原位换卷演练默认禁止操作 $PROJECT / $PG_CONTAINER！请使用隔离预发栈 PROJECT=aw-stage。"
  fi
fi

cleanup_tmp() {
  if [ "$KEEP_BACKUP_DIR" != "1" ] && [[ "$BACKUP_DIR" == /tmp/aw-pitr-042-* ]]; then
    rm -rf "$BACKUP_DIR" || true
  fi
}
trap cleanup_tmp EXIT

compose() {
  docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

if ! docker ps --format '{{.Names}}' | grep -qx "$PG_CONTAINER"; then
  die "目标容器 $PG_CONTAINER 未运行，请先启动 $PROJECT 预发栈"
fi

PG_PASSWORD="$(docker exec "$PG_CONTAINER" printenv POSTGRES_PASSWORD 2>/dev/null || true)"
[ -n "$PG_PASSWORD" ] || die "无法从 $PG_CONTAINER 读取 POSTGRES_PASSWORD"

psql_exec() {
  docker exec -e PGPASSWORD="$PG_PASSWORD" "$PG_CONTAINER" \
    psql -h 127.0.0.1 -U "$PG_USER" -d "$PG_DB" -v ON_ERROR_STOP=1 -tAc "$1"
}

wait_wal_archived() {
  local seg="$1"
  for _ in $(seq 1 30); do
    if docker exec "$PG_CONTAINER" test -f "/wal-archive/${seg}"; then
      return 0
    fi
    sleep 1
  done
  die "等待 WAL 段 ${seg} 归档超时"
}

# ---------- 1. 生成基础备份 ----------
log "Step 1/6: 执行基础备份 -> ${BACKUP_DIR}"
PG_CONTAINER="$PG_CONTAINER" POSTGRES_USER="$PG_USER" POSTGRES_DB="$PG_DB" BACKUP_DIR="$BACKUP_DIR" \
  "${APP_DIR}/deploy/backup/pg_basebackup.sh"

LATEST_BASE="$(ls -1t "${BACKUP_DIR}"/base-*.tar.gz 2>/dev/null | grep -v -- '-wal.tar.gz' | head -1 || true)"
[ -n "$LATEST_BASE" ] || die "未找到基础备份产物"
WAL_TAR="${LATEST_BASE%.tar.gz}-wal.tar.gz"
MANIFEST="${LATEST_BASE%.tar.gz}.manifest"
EXPECTED_REV="$(grep '^alembic_version=' "$MANIFEST" | cut -d= -f2 | tr -d '[:space:]')"

# ---------- 2. 写入哨兵业务数据并锚定删除前 LSN ----------
STAMP="$(date +%Y%m%d%H%M%S)"
SENTINEL_CODE="PITR-SENTINEL-${STAMP}"
POST_DISASTER_CODE="PITR-POST-DISASTER-${STAMP}"

log "Step 2/6: 写入关键业务记录 ${SENTINEL_CODE} 并记录删除前恢复锚点 LSN"
psql_exec "INSERT INTO invite_codes (id, code, role, max_uses, used_count) VALUES (gen_random_uuid(), '${SENTINEL_CODE}', 'member', 5, 0);" >/dev/null
TARGET_LSN="$(psql_exec "SELECT pg_current_wal_lsn();" | tr -d '[:space:]')"
TARGET_TIME="$(psql_exec "SELECT clock_timestamp()::text;" | tr -d '\n')"
PRE_WAL_SEG="$(psql_exec "SELECT pg_walfile_name(pg_switch_wal());" | tr -d '[:space:]')"
wait_wal_archived "$PRE_WAL_SEG"
log "锚点已归档：TARGET_LSN=${TARGET_LSN} (${TARGET_TIME}), WAL=${PRE_WAL_SEG}"

# ---------- 3. 模拟人为误删 + 灾难后脏写入并归档 ----------
log "Step 3/6: 模拟人为 DELETE 误删 ${SENTINEL_CODE} 并写入后续脏记录 ${POST_DISASTER_CODE}"
psql_exec "DELETE FROM invite_codes WHERE code = '${SENTINEL_CODE}';" >/dev/null
psql_exec "INSERT INTO invite_codes (id, code, role, max_uses, used_count) VALUES (gen_random_uuid(), '${POST_DISASTER_CODE}', 'viewer', 1, 0);" >/dev/null
POST_WAL_SEG="$(psql_exec "SELECT pg_walfile_name(pg_switch_wal());" | tr -d '[:space:]')"
wait_wal_archived "$POST_WAL_SEG"

BEFORE_SENTINEL="$(psql_exec "SELECT count(*) FROM invite_codes WHERE code = '${SENTINEL_CODE}';" | tr -d '[:space:]')"
BEFORE_DIRTY="$(psql_exec "SELECT count(*) FROM invite_codes WHERE code = '${POST_DISASTER_CODE}';" | tr -d '[:space:]')"
log "灾难后现场核验：sentinel=${BEFORE_SENTINEL}（期望 0），post_disaster=${BEFORE_DIRTY}（期望 1），WAL=${POST_WAL_SEG}"
[ "$BEFORE_SENTINEL" = "0" ] || die "删除哨兵记录未生效"
[ "$BEFORE_DIRTY" = "1" ] || die "灾难后脏记录未写入"

# ---------- 4. 停止应用与数据库，原位重铺 pgdata 数据卷 ----------
log "Step 4/6: 停止 ${PROJECT} 应用层与 postgres，原位重铺数据卷 ${PGDATA_VOLUME}"
compose stop api worker beat postgres >/dev/null

docker run --rm \
  -v "${PGDATA_VOLUME}:/pgdata" \
  -v "${BACKUP_DIR}:/backup:ro" \
  -e BASE_TAR="$(basename "$LATEST_BASE")" \
  -e WAL_TAR="$(basename "$WAL_TAR")" \
  -e TARGET_LSN="$TARGET_LSN" \
  postgres:16-alpine /bin/sh -c '
    set -eu
    find /pgdata -mindepth 1 -maxdepth 1 -exec rm -rf {} +
    tar xzf "/backup/${BASE_TAR}" -C /pgdata
    tar xzf "/backup/${WAL_TAR}" -C /pgdata
    cat >> /pgdata/postgresql.auto.conf <<EOF
restore_command = '"'"'cp /wal-archive/%f %p'"'"'
recovery_target_lsn = '"'"'${TARGET_LSN}'"'"'
recovery_target_inclusive = true
recovery_target_action = '"'"'promote'"'"'
EOF
    touch /pgdata/recovery.signal
    chmod 0700 /pgdata
    chown -R postgres:postgres /pgdata
  '

# ---------- 5. 重启原位 postgres 等待重放至 TARGET_LSN 并自动 promote ----------
log "Step 5/6: 启动原位 ${PG_CONTAINER}，等待 WAL 重放至 ${TARGET_LSN} 并 promote 为主库"
compose up -d postgres >/dev/null

PROMOTED=0
for _ in $(seq 1 45); do
  IN_REC="$(psql_exec "SELECT pg_is_in_recovery();" 2>/dev/null | tr -d '[:space:]' || true)"
  if [ "$IN_REC" = "f" ]; then
    PROMOTED=1
    break
  fi
  sleep 2
done

if [ "$PROMOTED" != "1" ]; then
  docker logs --tail 40 "$PG_CONTAINER" >&2 || true
  die "原位 PITR 恢复超时或未能自动 promote 为读写主库"
fi

# ---------- 6. 重新拉起 api/worker/beat 并验证全栈与数据回归 ----------
log "Step 6/6: 重新拉起 api / worker / beat 并校验 /api/v1/health/ready 与数据精确回归"
compose up -d api worker beat >/dev/null

HEALTH_OK=0
for _ in $(seq 1 45); do
  if curl -fsS --noproxy 127.0.0.1 --max-time 3 "http://127.0.0.1:${FRONTEND_PORT}/api/v1/health/ready" >/dev/null 2>&1; then
    HEALTH_OK=1
    break
  fi
  sleep 2
done
[ "$HEALTH_OK" = "1" ] || die "PITR 恢复后 /api/v1/health/ready 未在期限内恢复 200"

AFTER_SENTINEL="$(psql_exec "SELECT count(*) FROM invite_codes WHERE code = '${SENTINEL_CODE}';" | tr -d '[:space:]')"
AFTER_DIRTY="$(psql_exec "SELECT count(*) FROM invite_codes WHERE code = '${POST_DISASTER_CODE}';" | tr -d '[:space:]')"
AFTER_REV="$(psql_exec "SELECT version_num FROM alembic_version;" | tr -d '[:space:]')"

log "恢复后核验：alembic=${AFTER_REV}, sentinel=${AFTER_SENTINEL}（期望 1）, post_disaster=${AFTER_DIRTY}（期望 0）"

[ "$AFTER_REV" = "$EXPECTED_REV" ] || die "Alembic 版本不一致：期望 ${EXPECTED_REV}，实际 ${AFTER_REV}"
[ "$AFTER_SENTINEL" = "1" ] || die "被误删的业务记录 ${SENTINEL_CODE} 未找回！"
[ "$AFTER_DIRTY" = "0" ] || die "目标时间点之后的脏写 ${POST_DISASTER_CODE} 未被回滚！"

log "PASS：原位换卷 + 中间点 LSN (${TARGET_LSN}) 精确 PITR 演练成功，被删数据已完整找回且应用层已恢复对外服务！"
