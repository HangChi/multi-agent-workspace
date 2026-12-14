"""P0 审计问题专项回归测试（E-01 / E-02 / E-03 / F-01 / O-01 / O-02 / O-03）。

本模块不依赖外部 PostgreSQL / Docker 守护进程，可在受限沙箱与 CI 单测阶段独立运行。
"""

from __future__ import annotations

import os
import stat
import subprocess
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.api.v1 import runs as runs_api
from app.models.request import Request
from app.models.run import Run
from app.services import reaper_service, request_service
from app.tasks import execute_run as er

REPO_ROOT = Path(__file__).resolve().parents[3]


def _make_run(
    run_id: str,
    *,
    request_id: str = "req-1",
    owner_id: str = "user-1",
    assignee_type: str = "agent",
    assignee_id: str = "agent-1",
    strategy: str = "direct",
    status: str = "queued",
    parent_run_id: str | None = None,
    sequence: int | None = None,
    attempt: int = 1,
    created_at: datetime | None = None,
    updated_at: datetime | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    error: str | None = None,
) -> Run:
    now = datetime.now(UTC)
    run = Run(
        id=run_id,
        request_id=request_id,
        owner_id=owner_id,
        assignee_type=assignee_type,
        assignee_id=assignee_id,
        strategy=strategy,
        status=status,
        parent_run_id=parent_run_id,
        sequence=sequence,
        attempt=attempt,
        cost_cents=0,
        error=error,
    )
    run.created_at = created_at or now
    run.updated_at = updated_at or run.created_at
    run.started_at = started_at
    run.finished_at = finished_at
    return run


class _ScalarResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def scalars(self) -> _ScalarResult:
        return self

    def all(self) -> list[Any]:
        return list(self._items)

    def first(self) -> Any | None:
        return self._items[0] if self._items else None


# ---------- E-01：需求重派后的终态收敛 ----------


def test_select_latest_batch_ignores_superseded_failed_runs_after_reassignment() -> (
    None
):
    """旧批次失败、画布重派的新批次完成后，应仅按最新批次收敛为 completed。"""
    t1 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    t2 = t1 + timedelta(minutes=15)

    old_parent = _make_run(
        "old-parent",
        assignee_type="group",
        strategy="pipeline",
        status="failed",
        created_at=t1,
    )
    old_stage = _make_run(
        "old-stage-1",
        strategy="pipeline",
        status="failed",
        parent_run_id="old-parent",
        sequence=1,
        created_at=t1,
    )
    new_root = _make_run(
        "new-direct", strategy="direct", status="completed", created_at=t2
    )

    statuses = request_service.select_latest_batch_statuses(
        [old_parent, old_stage, new_root]
    )
    assert statuses == ["completed"]


def test_select_latest_batch_preserves_same_timestamp_multi_root_failure() -> None:
    """同一批次并列创建的多个顶层 Run 若一成一败，仍按 失败 > 取消 > 完成 收敛。"""
    t1 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    r1 = _make_run("r1", status="completed", created_at=t1)
    r2 = _make_run("r2", status="failed", created_at=t1)

    assert request_service.select_latest_batch_statuses([r1, r2]) == [
        "completed",
        "failed",
    ]


async def test_settle_request_status_settles_reassigned_request_to_completed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """settle_request_status 端到端：旧失败 Run 不再把重派成功的需求拖回 failed。"""
    t1 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    t2 = t1 + timedelta(minutes=5)
    req = Request(
        id="req-1",
        owner_id="user-1",
        title="重派需求",
        description="desc",
        priority="normal",
        status="running",
    )
    runs = [
        _make_run("old-failed", status="failed", created_at=t1),
        _make_run("new-ok", status="completed", created_at=t2),
    ]

    class _FakeDB:
        def __init__(self) -> None:
            self.calls = 0

        async def execute(self, _stmt: Any) -> _ScalarResult:
            self.calls += 1
            if self.calls == 1:
                return _ScalarResult([req])
            return _ScalarResult(runs)

    async def _noop_notify(*_a: Any, **_kw: Any) -> None:
        return None

    import app.services.notification_service as notif_mod

    monkeypatch.setattr(notif_mod, "create_notification", _noop_notify)
    monkeypatch.setattr(request_service, "_notify_ready_dependents", _noop_notify)

    settled = await request_service.settle_request_status(_FakeDB(), "req-1")  # type: ignore[arg-type]
    assert settled == "completed"
    assert req.status == "completed"


# ---------- E-02：僵尸回收器保护等待前序阶段与刚重试的 Run ----------


def test_is_waiting_on_upstream_stage_protects_pipeline_and_map_reduce() -> None:
    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    queued_before = now - timedelta(minutes=30)
    created = now - timedelta(minutes=90)

    # 1) Pipeline stage 1 仍在 needs_input（长达 90 分钟）→ stage 2 正在合法等待，不可回收
    s1_waiting = _make_run(
        "s1",
        strategy="pipeline",
        status="needs_input",
        parent_run_id="p1",
        sequence=1,
        created_at=created,
    )
    s2 = _make_run(
        "s2",
        strategy="pipeline",
        status="queued",
        parent_run_id="p1",
        sequence=2,
        created_at=created,
    )
    assert (
        reaper_service.is_waiting_on_upstream_stage(
            s2, {"p1": [s1_waiting, s2]}, queued_before
        )
        is True
    )

    # 2) Pipeline stage 1 在 5 分钟前刚完成 → stage 2 入队仅 5 分钟，不可回收
    s1_recent = _make_run(
        "s1",
        strategy="pipeline",
        status="completed",
        parent_run_id="p1",
        sequence=1,
        created_at=created,
        finished_at=now - timedelta(minutes=5),
    )
    assert (
        reaper_service.is_waiting_on_upstream_stage(
            s2, {"p1": [s1_recent, s2]}, queued_before
        )
        is True
    )

    # 3) Pipeline stage 1 在 45 分钟前已完成但 stage 2 仍 queued → 真正丢消息僵尸，允许回收
    s1_old = _make_run(
        "s1",
        strategy="pipeline",
        status="completed",
        parent_run_id="p1",
        sequence=1,
        created_at=created,
        finished_at=now - timedelta(minutes=45),
    )
    assert (
        reaper_service.is_waiting_on_upstream_stage(
            s2, {"p1": [s1_old, s2]}, queued_before
        )
        is False
    )

    # 4) Map-Reduce reducer 在任一 mapper 未完成时受保护；全部 mapper 45 分钟前完成后才允许回收
    m1 = _make_run(
        "m1",
        strategy="map_reduce",
        status="completed",
        parent_run_id="mr",
        sequence=1,
        created_at=created,
        finished_at=now - timedelta(minutes=50),
    )
    m2_running = _make_run(
        "m2",
        strategy="map_reduce",
        status="running",
        parent_run_id="mr",
        sequence=1,
        created_at=created,
    )
    reducer = _make_run(
        "red",
        strategy="map_reduce",
        status="queued",
        parent_run_id="mr",
        sequence=2,
        created_at=created,
    )
    assert (
        reaper_service.is_waiting_on_upstream_stage(
            reducer, {"mr": [m1, m2_running, reducer]}, queued_before
        )
        is True
    )
    m2_old_done = _make_run(
        "m2",
        strategy="map_reduce",
        status="completed",
        parent_run_id="mr",
        sequence=1,
        created_at=created,
        finished_at=now - timedelta(minutes=40),
    )
    assert (
        reaper_service.is_waiting_on_upstream_stage(
            reducer, {"mr": [m1, m2_old_done, reducer]}, queued_before
        )
        is False
    )


async def test_cascade_reaped_orchestration_cancels_downstream_and_fails_parent() -> (
    None
):
    """当 pipeline 活跃阶段被 reaper 回收为 failed 时，下游 queued 阶段自动取消且父 Run 收敛为 failed。"""
    parent = _make_run(
        "p1", assignee_type="group", strategy="pipeline", status="queued"
    )
    s1 = _make_run(
        "s1",
        strategy="pipeline",
        status="failed",
        parent_run_id="p1",
        sequence=1,
        error="运行超时未结束，已由系统自动回收",
    )
    s2 = _make_run(
        "s2", strategy="pipeline", status="queued", parent_run_id="p1", sequence=2
    )

    class _FakeDB:
        def __init__(self) -> None:
            self.calls = 0

        async def execute(self, _stmt: Any) -> _ScalarResult:
            self.calls += 1
            if self.calls == 1:
                return _ScalarResult([parent])
            return _ScalarResult([s1, s2])

    await reaper_service._cascade_reaped_orchestration(_FakeDB(), [s1])  # type: ignore[arg-type]
    assert s2.status == "cancelled"
    assert parent.status == "failed"
    assert "pipeline 中断" in (parent.error or "")


# ---------- E-03：Pipeline 阶段手动重试与父 Run 二次收敛 ----------


async def test_restore_orchestration_parent_on_pipeline_retry_resets_parent_and_downstream() -> (
    None
):
    """重试 pipeline 中间失败阶段时，父 Run 复位为 queued，下游因级联取消的阶段重装回 queued。"""
    parent = _make_run(
        "p-pipe",
        assignee_type="group",
        strategy="pipeline",
        status="failed",
        error="pipeline 中断：boom",
        finished_at=datetime.now(UTC),
    )
    s2 = _make_run(
        "s2", strategy="pipeline", status="queued", parent_run_id="p-pipe", sequence=2
    )
    s3 = _make_run(
        "s3",
        strategy="pipeline",
        status="cancelled",
        parent_run_id="p-pipe",
        sequence=3,
        attempt=1,
        finished_at=datetime.now(UTC),
    )

    class _FakeDB:
        async def get(self, _model: Any, key: str) -> Any:
            return parent if key == "p-pipe" else None

        async def execute(self, _stmt: Any) -> _ScalarResult:
            return _ScalarResult([s3])

    restored = await runs_api._restore_orchestration_parent_on_retry(_FakeDB(), s2)  # type: ignore[arg-type]

    assert restored == ["s3"]
    assert parent.status == "queued"
    assert parent.error is None
    assert parent.finished_at is None
    assert s3.status == "queued"
    assert s3.attempt == 2
    assert s3.finished_at is None


async def test_finalize_parent_accepts_running_and_queued_but_ignores_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_finalize_parent 兼容 queued 与 running 父状态，且对人工 cancelled 保持幂等跳过。"""
    published: list[tuple[str, str]] = []
    monkeypatch.setattr(
        er.run_events,
        "run_completed",
        lambda rid, _res: published.append(("completed", rid)),
    )

    stages = [
        _make_run(
            "s1",
            strategy="pipeline",
            status="completed",
            parent_run_id="p1",
            sequence=1,
        ),
        _make_run(
            "s2",
            strategy="pipeline",
            status="completed",
            parent_run_id="p1",
            sequence=2,
        ),
    ]

    class _ParentDB:
        def __init__(self, row: Run) -> None:
            self._row = row

        async def execute(self, _stmt: Any) -> _ScalarResult:
            return _ScalarResult([self._row])

        async def commit(self) -> None:
            return None

    for initial_status in ("queued", "running"):
        parent = _make_run(
            f"p-{initial_status}",
            assignee_type="group",
            strategy="pipeline",
            status=initial_status,
        )
        await er._finalize_parent(
            _ParentDB(parent), parent.id, failed=False, error=None, stages=stages
        )
        assert parent.status == "completed"

    cancelled_parent = _make_run(
        "p-cancelled", assignee_type="group", strategy="pipeline", status="cancelled"
    )

    class _CancelledDB:
        async def execute(self, _stmt: Any) -> _ScalarResult:
            return _ScalarResult([cancelled_parent])

        async def commit(self) -> None:
            raise AssertionError("终态 cancelled 父 Run 不应再次提交")

    await er._finalize_parent(
        _CancelledDB(), "p-cancelled", failed=False, error=None, stages=stages
    )
    assert cancelled_parent.status == "cancelled"
    assert published == [("completed", "p-queued"), ("completed", "p-running")]


# ---------- F-01：cancel_run 推送 run_cancelled 实时事件 ----------


async def test_cancel_run_publishes_run_cancelled_for_target_and_descendants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _make_run("run-parent", status="needs_input")
    cancelled_events: list[str] = []

    async def _fake_owned(*_a: Any, **_kw: Any) -> Run:
        return target

    async def _fake_cancel_descendants(_db: Any, _rid: str) -> list[str]:
        return ["run-child-1", "run-child-2"]

    async def _noop(*_a: Any, **_kw: Any) -> None:
        return None

    class _FakeDB:
        async def commit(self) -> None:
            return None

    monkeypatch.setattr(runs_api, "_get_owned_run", _fake_owned)
    monkeypatch.setattr(runs_api, "_cancel_descendants", _fake_cancel_descendants)
    monkeypatch.setattr(runs_api, "write_audit", _noop)
    monkeypatch.setattr(runs_api, "settle_request_status", _noop)
    monkeypatch.setattr(runs_api.run_events, "run_cancelled", cancelled_events.append)

    user = SimpleNamespace(id="user-1", role="member")
    resp = await runs_api.cancel_run("run-parent", user, user, _FakeDB())  # type: ignore[arg-type]

    assert resp == {"status": "cancelled", "cancelled_runs": 3}
    assert cancelled_events == ["run-parent", "run-child-1", "run-child-2"]


# ---------- O-01：生产镜像包含 npx / node / uvx / uv 运行时 ----------


def test_backend_dockerfile_runtime_stage_includes_stdio_mcp_launchers() -> None:
    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    _, runtime_stage = dockerfile.split("FROM python:3.15-slim AS runtime", maxsplit=1)
    before_user_app, _ = runtime_stage.split("USER app", maxsplit=1)

    assert "/uv /uvx /usr/local/bin/" in before_user_app
    assert "nodejs" in before_user_app
    assert "npm" in before_user_app
    assert "ca-certificates" in before_user_app
    assert "HOME=/opt/aw" in before_user_app


# ---------- O-02：deploy.sh 在 die() / 健康门禁失败时触发回滚 ----------


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def test_deploy_script_triggers_rollback_on_healthcheck_failure_and_skips_before_swap(
    tmp_path: Path,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    app_dir = tmp_path / "app"
    (app_dir / "deploy" / "dns-proxy").mkdir(parents=True)
    (app_dir / "deploy" / "docker-compose.yml").write_text(
        "services: {}\n", encoding="utf-8"
    )
    (app_dir / "deploy" / ".env").write_text("DUMMY=1\n", encoding="utf-8")

    docker_log = tmp_path / "docker.log"
    _write_executable(
        bin_dir / "docker",
        f"""#!/usr/bin/env bash
echo "$*" >> "{docker_log}"
if [ "$1" = "compose" ]; then
  shift
  for arg in "$@"; do
    if [ "$arg" = "version" ] || [ "$arg" = "config" ]; then
      exit 0
    fi
  done
  exit 0
fi
if [ "$1" = "inspect" ]; then
  target="${{@: -1}}"
  fmt="$3"
  if [ "$target" = "aw-migrate" ]; then
    if [[ "$fmt" == *"Status"* ]]; then echo "exited"; exit 0; fi
    if [[ "$fmt" == *"ExitCode"* ]]; then echo "${{FAKE_MIGRATE_EXIT:-0}}"; exit 0; fi
  fi
  if [[ "$fmt" == *"Config.Image"* ]]; then
    echo "aw-api:latest"
    exit 0
  fi
  exit 0
fi
if [ "$1" = "image" ] && [ "$2" = "inspect" ]; then
  exit 0
fi
exit 0
""",
    )
    _write_executable(
        bin_dir / "curl",
        """#!/usr/bin/env bash
exit 1
""",
    )

    base_env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "APP_DIR": str(app_dir),
        "COMPOSE_FILE": str(app_dir / "deploy" / "docker-compose.yml"),
        "SERVICES": "api worker",
        "SKIP_BUILD": "1",
        "HEALTH_TIMEOUT": "0",
    }

    # 场景 1：服务已替换（services_started=1），健康检查超时调 die() → 必须触发回滚
    res_fail = subprocess.run(
        ["/bin/bash", str(REPO_ROOT / "deploy" / "deploy.sh")],
        env=base_env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert res_fail.returncode != 0
    assert "开始回滚" in res_fail.stdout
    logged = docker_log.read_text(encoding="utf-8")
    assert "tag aw-api:previous aw-api:latest" in logged
    assert "up -d --no-build --pull never --no-deps api worker" in logged

    # 场景 2：迁移阶段失败（services_started=0）→ 触发 EXIT trap 但按约定跳过容器回滚
    docker_log.write_text("", encoding="utf-8")
    env_migrate_fail = {**base_env, "FAKE_MIGRATE_EXIT": "1"}
    res_mig = subprocess.run(
        ["/bin/bash", str(REPO_ROOT / "deploy" / "deploy.sh")],
        env=env_migrate_fail,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert res_mig.returncode != 0
    assert "尚未替换服务，跳过回滚" in res_mig.stdout
    assert "--no-build --pull never" not in docker_log.read_text(encoding="utf-8")


# ---------- O-03：pg_basebackup 清理旧备份与归档 WAL + archive_timeout 可配置 ----------


def test_pg_basebackup_prunes_old_backups_and_invokes_pg_archivecleanup(
    tmp_path: Path,
) -> None:
    compose_text = (REPO_ROOT / "deploy" / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    assert "archive_timeout=${POSTGRES_ARCHIVE_TIMEOUT:-300}" in compose_text

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    docker_log = tmp_path / "pg_docker.log"

    def _create_wal_tar(tar_path: Path, wal_seg: str) -> None:
        seg_file = tmp_path / wal_seg
        seg_file.write_bytes(b"wal")
        with tarfile.open(tar_path, "w:gz") as tf:
            tf.add(seg_file, arcname=wal_seg)
        seg_file.unlink()

    def _create_base_tar(tar_path: Path) -> None:
        dummy = tmp_path / "PG_VERSION"
        dummy.write_text("16\n", encoding="utf-8")
        with tarfile.open(tar_path, "w:gz") as tf:
            tf.add(dummy, arcname="PG_VERSION")
        dummy.unlink()

    # 预置两份历史备份（20260101 与 20260102），配合本次新备份形成 3 份，设 KEEP_BASE_BACKUPS=2
    for idx, (stamp, seg) in enumerate(
        [
            ("20260101-020000", "000000010000000000000010"),
            ("20260102-020000", "000000010000000000000020"),
        ],
        start=1,
    ):
        b_tar = backup_dir / f"base-{stamp}.tar.gz"
        w_tar = backup_dir / f"base-{stamp}-wal.tar.gz"
        manifest = backup_dir / f"base-{stamp}.manifest"
        _create_base_tar(b_tar)
        _create_wal_tar(w_tar, seg)
        manifest.write_text(f"recovery_lsn=0/{idx}0000000\n", encoding="utf-8")
        mtime = 1_700_000_000 + idx * 86400
        os.utime(b_tar, (mtime, mtime))
        os.utime(w_tar, (mtime, mtime))
        os.utime(manifest, (mtime, mtime))

    staged_base = tmp_path / "staged_base.tar.gz"
    staged_wal = tmp_path / "staged_wal.tar.gz"
    _create_base_tar(staged_base)
    _create_wal_tar(staged_wal, "000000010000000000000030")

    _write_executable(
        bin_dir / "docker",
        f"""#!/usr/bin/env bash
echo "$*" >> "{docker_log}"
if [ "$1" = "ps" ]; then
  echo "aw-postgres"
  exit 0
fi
if [ "$1" = "cp" ]; then
  src="$2"
  dst="$3"
  if [[ "$src" == *"base.tar.gz" ]]; then
    cp "{staged_base}" "$dst"
  else
    cp "{staged_wal}" "$dst"
  fi
  exit 0
fi
if [ "$1" = "exec" ]; then
  if [[ "$*" == *"printenv POSTGRES_PASSWORD"* ]]; then
    echo "secret"
    exit 0
  fi
  if [[ "$*" == *"show archive_mode"* ]]; then
    echo "on"
    exit 0
  fi
  if [[ "$*" == *"pg_basebackup"* ]]; then
    echo "write-ahead log end point: 0/30000028"
    exit 0
  fi
  if [[ "$*" == *"pg_current_wal_lsn"* ]]; then
    echo "0/30000090"
    exit 0
  fi
  if [[ "$*" == *"alembic_version"* ]]; then
    echo "0024_head"
    exit 0
  fi
  exit 0
fi
exit 0
""",
    )

    res = subprocess.run(
        ["/bin/bash", str(REPO_ROOT / "deploy" / "backup" / "pg_basebackup.sh")],
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "BACKUP_DIR": str(backup_dir),
            "KEEP_BASE_BACKUPS": "2",
        },
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert res.returncode == 0, res.stderr + res.stdout
    # 最老的 20260101 备份已被淘汰，保留 20260102 + 本次新备份
    assert not (backup_dir / "base-20260101-020000.tar.gz").exists()
    assert (backup_dir / "base-20260102-020000.tar.gz").exists()

    logged = docker_log.read_text(encoding="utf-8")
    assert "pg_archivecleanup /wal-archive 000000010000000000000020" in logged
