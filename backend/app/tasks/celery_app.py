"""Celery 应用：broker=Redis，JSON 序列化，结果后端。"""

import redis
from celery import Celery
from celery.schedules import crontab
from celery.signals import worker_process_init, worker_process_shutdown

from app.core.config import settings
from app.core.log_setup import configure_logging

# Worker/Beat 进程不加载 main.py，需自行初始化 structlog（脱敏 + JSON + 上下文）
configure_logging()

celery_app = Celery(
    "agent-workbench",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    # 防止 Celery result backend 在 Redis db 2 无限堆积撑爆内存
    result_expires=3600,
    task_track_started=True,
    task_acks_late=True,
    # Worker 被杀时把任务退回队列（配合 acks_late；execute_run 有 Redis 锁防重复执行）
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    # 队列隔离：重型长耗时 execute_run 走默认队列，轻量定时/维护/通知/批量巡检走 system 队列，
    # 彻底消除高并发 Run 填满槽位时饿死 Beat 调度与僵尸回收的队头阻塞。
    task_default_queue=settings.celery_queue_name,
    task_routes={
        "app.tasks.execute_run.*": {"queue": settings.celery_queue_name},
        "app.tasks.maintenance.*": {"queue": settings.celery_system_queue_name},
        "app.tasks.schedule.*": {"queue": settings.celery_system_queue_name},
        "app.tasks.deliver_notification.*": {
            "queue": settings.celery_system_queue_name
        },
        "app.tasks.batch_runner.*": {"queue": settings.celery_system_queue_name},
        "app.tasks.auto_start_request.*": {
            "queue": settings.celery_system_queue_name
        },
        "app.tasks.index_knowledge.*": {"queue": settings.celery_system_queue_name},
        "app.tasks.validate_external_server.*": {
            "queue": settings.celery_system_queue_name
        },
        "app.tasks.evals.*": {"queue": settings.celery_system_queue_name},
    },
    # 任务硬上限：Agent 的 max_run_seconds 默认 1800，这里留一倍余量。
    # 没有它时，任何卡死的任务（如 LLM 挂起）会永久占住一个 Worker 槽位。
    # 软上限先抛 SoftTimeLimitExceeded 给任务一次收尾机会，硬上限强杀；
    # task_reject_on_worker_lost + 执行锁保证杀掉的 Run 不会被重复消费。
    task_soft_time_limit=3300,
    task_time_limit=3600,
    # Redis 作为 broker 时，消息可见性超时必须 ≥ 最长任务时长，
    # 否则长任务会被判定「未被确认」并重新投递（默认 1h，与硬上限对齐）。
    broker_transport_options={"visibility_timeout": 3600},
    timezone="Asia/Shanghai",
)

# 周期任务（Beat）：回收僵尸 Run，并每日清除超过 90 天的沙箱脚本和输出。
celery_app.conf.beat_schedule = {
    "reap-stale-runs": {
        "task": "app.tasks.maintenance.reap_stale_runs",
        "schedule": crontab(minute="*/5"),
    },
    "reap-orphan-sandbox-resources": {
        "task": "app.tasks.maintenance.reap_orphan_sandbox_resources",
        "schedule": crontab(minute="*/5"),
    },
    "probe-llm-providers": {
        "task": "app.tasks.maintenance.probe_llm_providers",
        "schedule": crontab(minute="*/5"),
    },
    "purge-expired-sandbox-data": {
        "task": "app.tasks.maintenance.purge_expired_sandbox_data",
        "schedule": crontab(hour=3, minute=0),
    },
    # 定时调度扫描（004）：每分钟一次。宽限期 90s 恰好覆盖这一周期，
    # 单次抖动不会被误记成"错过"。
    "scan-due-schedules": {
        "task": "app.tasks.schedule.scan_due_schedules",
        "schedule": crontab(minute="*"),
    },
    # 调度触发历史清理（004）：与沙箱清理同批，每天 03:00 后各跑各的。
    "prune-schedule-history": {
        "task": "app.tasks.maintenance.prune_schedule_history",
        "schedule": crontab(hour=3, minute=30),
    },
    # 047：长期记忆到期衰减治理（每小时自动归档已过 expires_at 的记忆）
    "sweep-expired-memories": {
        "task": "app.tasks.index_knowledge.sweep_expired_memories",
        "schedule": crontab(minute=15),
    },
    # 052：知识库外部文档源增量定时同步（每小时扫描到期同步源）
    "scan-due-kb-sync-sources": {
        "task": "app.tasks.index_knowledge.scan_due_kb_sync_sources",
        "schedule": crontab(minute=35),
    },
    # 053：批量任务运行器兜底推进（每分钟同步终态并补位派发）
    "sweep-active-batch-jobs": {
        "task": "app.tasks.batch_runner.sweep_active_batch_jobs",
        "schedule": crontab(minute="*"),
    },
    # 054：数据保留归档策略每日清理（仅 auto_cleanup_enabled=True 时生效）
    "run-data-retention-cleanup": {
        "task": "app.tasks.maintenance.run_data_retention_cleanup",
        "schedule": crontab(hour=4, minute=0),
    },
    # 高并发优化：将 Redis 缓冲的 API Key 使用计数批量刷回数据库，消除认证路径热行写锁
    "flush-api-key-usage": {
        "task": "app.tasks.maintenance.flush_api_key_usage",
        "schedule": crontab(minute="*"),
    },
}


# 自动发现 app/tasks 下的任务模块。
# 注意：autodiscover_tasks 只会导入 packages 参数本身（related_name="tasks"），
# 不会递归扫描子模块，因此必须在 __init__.py 为空时显式导入任务模块。
@worker_process_init.connect
def _init_sentry_in_worker(**_kwargs: object) -> None:
    """每个 worker 子进程单独初始化 Sentry（DSN 为空时是空操作）。

    不能只在外层进程 init：prefork 模式下 SDK 的后台传输线程与网络连接
    不会随 fork 复制，子进程里抛的异常会静默丢掉。Sentry 官方对 celery
    的要求也是挂在 worker_process_init 上。
    """
    from app.core.sentry import init_sentry

    init_sentry()


@worker_process_init.connect
def _start_metrics_publisher(**_kwargs: object) -> None:
    """每个 worker 子进程启动时，把本进程指标周期性发布到 Redis。

    为什么需要：LLM 调用数、沙箱执行数、Run 终态数都发生在 Worker 进程里，
    而 `/metrics` 由 API 提供。不发布的话这些指标在抓取端永远是 0，
    对应的告警也就永远不会响。
    """
    from app.core import metrics
    from app.core.config import settings

    def client_factory() -> redis.Redis:
        return redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_timeout=2.0,
            socket_connect_timeout=2.0,
        )

    metrics.start_background_publisher(client_factory)


@worker_process_shutdown.connect
def _close_stdio_pool(**_kwargs: object) -> None:
    """子进程退出前关掉常驻的 stdio MCP 进程，避免留下孤儿 npx。

    `close_all` 的 docstring 早就承诺「worker 退出时调用」，但一直没有接线，
    于是每次优雅重启都会攒下一批没人管的 `npx`。这里用**同步**版本：信号
    处理器被调用时可能已经没有可用的事件循环（任务里的循环早关了），
    而池里的条目也很可能绑在那些已关闭的循环上——异步 `close()` 会直接抛
    `Event loop is closed`。
    """
    import structlog

    log = structlog.get_logger(__name__)
    try:
        from app.executors.stdio_pool import close_all_sync, pool_size

        size = pool_size()
        close_all_sync()
        if size:
            log.info("stdio_pool_closed_on_shutdown", entries=size)
    except Exception:  # 退出路径上的清理失败不该影响进程终止
        log.warning("stdio_pool_close_failed", exc_info=True)


celery_app.autodiscover_tasks(["app.tasks"])

# 显式导入任务模块，确保 Worker 注册（兜底 autodiscover 不递归的局限）
from app.tasks import (  # noqa: F401  (must be after celery_app is defined)
    auto_start_request,
    batch_runner,
    deliver_notification,
    evals,
    execute_run,
    index_knowledge,
    maintenance,
    schedule,
    validate_external_server,
)
