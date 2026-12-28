"""长期岗 Agent 周期巡检心跳服务（053）。

在普通定时建单（dispatch）之外，提供“干净上下文周期自检（heartbeat）”模式：
- 零 LLM 成本采集四类内部业务健康信号：
  1. `blocked_requests`：存在未完成前置依赖的阻塞需求
  2. `failed_runs`：近 24 小时失败/超时的运行
  3. `stale_approvals`：停留 `needs_input` 超过阈值的待审批/待输入运行
  4. `branch_conflicts`：同项目并发活跃代码分支修改文件重叠（复用 051 检测器）
- 若开启 `quiet_if_healthy=True` 且无异常且未开启 `always_invoke_agent`，零建单零模型消耗静默结束；
- 发现异常时生成结构化 Markdown 巡检报告，交给既有定时分配与通知闭环。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.messages import raise_for_missing
from app.models.project import Project
from app.models.request import Request
from app.models.request_dependency import RequestDependency
from app.models.run import Run
from app.orchestrator.request_state_machine import OPEN_STATUSES
from app.services import git_workflow_service, project_member_service

ALL_HEARTBEAT_SIGNALS = (
    "blocked_requests",
    "failed_runs",
    "stale_approvals",
    "branch_conflicts",
)


@dataclass(frozen=True)
class HeartbeatFinding:
    signal: str
    severity: str  # info | warning | critical
    title: str
    detail: str


@dataclass
class HeartbeatReport:
    project_name: str
    findings: list[HeartbeatFinding] = field(default_factory=list)
    checked_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @property
    def has_anomalies(self) -> bool:
        return len(self.findings) > 0


def should_stay_silent(
    report: HeartbeatReport,
    *,
    quiet_if_healthy: bool = True,
    always_invoke_agent: bool = False,
) -> bool:
    """判定本次周期巡检是否应零成本静默结束（不建单、不调 LLM）。"""
    if always_invoke_agent:
        return False
    if report.has_anomalies:
        return False
    return quiet_if_healthy


def format_heartbeat_alert_markdown(
    report: HeartbeatReport,
    *,
    custom_checklist: str | None = None,
) -> str:
    """将巡检异常报告拼装为适合 Agent 直接处理的 Markdown 需求描述。"""
    lines: list[str] = [
        f"## 周期巡检心跳报告（{report.project_name}）",
        f"- 巡检时刻（UTC）：{report.checked_at.strftime('%Y-%m-%d %H:%M')}",
        f"- 发现异常数：{len(report.findings)}",
        "",
    ]
    if report.findings:
        lines.append("### 异常清单")
        for idx, finding in enumerate(report.findings, start=1):
            lines.append(
                f"{idx}. **[{finding.severity.upper()} / {finding.signal}] {finding.title}**"
            )
            if finding.detail:
                lines.append(f"   - {finding.detail}")
    else:
        lines.append(
            "### 异常清单\n- 零成本信号探针未发现异常，进入 Agent 深度清单复核。"
        )

    if custom_checklist and custom_checklist.strip():
        lines.extend(["", "### 自定义巡检清单", custom_checklist.strip()])

    lines.extend(
        [
            "",
            "### 处理指引",
            "请核查上述异常项并给出可执行的排查结论与推进建议；若经复核确认无需人工介入，请在结尾标注 `HEARTBEAT_OK`。",
        ]
    )
    return "\n".join(lines)


async def collect_heartbeat_report(
    db: AsyncSession,
    *,
    owner_id: str,
    config: dict[str, Any] | None,
    now: datetime | None = None,
) -> HeartbeatReport:
    """零 LLM 成本采集四类内置业务异常信号。"""
    cfg = config or {}
    now_dt = now or datetime.now(UTC)
    project_id = str(cfg.get("project_id") or "").strip() or None
    signals = cfg.get("check_signals")
    enabled_signals = (
        [str(s) for s in signals if str(s) in ALL_HEARTBEAT_SIGNALS]
        if isinstance(signals, list) and signals
        else list(ALL_HEARTBEAT_SIGNALS)
    )
    stale_minutes = int(cfg.get("stale_approval_minutes") or 60)
    stale_minutes = max(5, min(1440, stale_minutes))

    project_name = "全部关注工作区"
    if project_id:
        project = await db.get(Project, project_id)
        if project is None or project.status == "archived":
            raise_for_missing("project")
        is_part = await project_member_service.is_participant(db, project_id, owner_id)
        if not is_part:
            raise_for_missing("project")
        project_name = project.name

    findings: list[HeartbeatFinding] = []

    # 1. 阻塞未推进需求（存在未完成前置依赖的开放需求）
    if "blocked_requests" in enabled_signals:
        req_stmt = select(Request).where(Request.status.in_(tuple(OPEN_STATUSES)))
        if project_id:
            req_stmt = req_stmt.where(Request.project_id == project_id)
        else:
            req_stmt = req_stmt.where(Request.owner_id == owner_id)
        open_reqs = list((await db.execute(req_stmt.limit(200))).scalars().all())
        if open_reqs:
            open_ids = [r.id for r in open_reqs]
            deps = list(
                (
                    await db.execute(
                        select(RequestDependency).where(
                            RequestDependency.request_id.in_(open_ids)
                        )
                    )
                )
                .scalars()
                .all()
            )
            if deps:
                prereq_ids = list({d.dependency_id for d in deps})
                unfinished_prereqs = set(
                    (
                        await db.execute(
                            select(Request.id).where(
                                Request.id.in_(prereq_ids),
                                Request.status.in_(tuple(OPEN_STATUSES)),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                blocked_req_ids = {
                    d.request_id for d in deps if d.dependency_id in unfinished_prereqs
                }
                if blocked_req_ids:
                    titles = [r.title for r in open_reqs if r.id in blocked_req_ids][:5]
                    findings.append(
                        HeartbeatFinding(
                            signal="blocked_requests",
                            severity="warning",
                            title=f"{len(blocked_req_ids)} 条需求因前置依赖阻塞",
                            detail="涉及需求：" + "、".join(titles),
                        )
                    )

    # 2. 近 24 小时失败/超时运行
    if "failed_runs" in enabled_signals:
        since = now_dt - timedelta(hours=24)
        run_stmt = (
            select(Run, Request.title)
            .join(Request, Run.request_id == Request.id)
            .where(
                Run.parent_run_id.is_(None),
                Run.status.in_(("failed", "timeout")),
                Run.updated_at >= since,
            )
        )
        if project_id:
            run_stmt = run_stmt.where(Request.project_id == project_id)
        else:
            run_stmt = run_stmt.where(Run.owner_id == owner_id)
        failed_rows = list((await db.execute(run_stmt.limit(20))).all())
        if failed_rows:
            sample_titles = [str(row[1]) for row in failed_rows[:5]]
            findings.append(
                HeartbeatFinding(
                    signal="failed_runs",
                    severity="critical",
                    title=f"近 24 小时出现 {len(failed_rows)} 次失败/超时运行",
                    detail="失败需求：" + "、".join(sample_titles),
                )
            )

    # 3. 超期未处理审批/输入运行
    if "stale_approvals" in enabled_signals:
        cutoff = now_dt - timedelta(minutes=stale_minutes)
        appr_stmt = (
            select(Run, Request.title)
            .join(Request, Run.request_id == Request.id)
            .where(
                Run.status == "needs_input",
                Run.updated_at <= cutoff,
            )
        )
        if project_id:
            appr_stmt = appr_stmt.where(Request.project_id == project_id)
        else:
            appr_stmt = appr_stmt.where(Run.owner_id == owner_id)
        stale_rows = list((await db.execute(appr_stmt.limit(20))).all())
        if stale_rows:
            sample_titles = [str(row[1]) for row in stale_rows[:5]]
            findings.append(
                HeartbeatFinding(
                    signal="stale_approvals",
                    severity="warning",
                    title=f"{len(stale_rows)} 条运行已挂起待审批/输入超过 {stale_minutes} 分钟",
                    detail="待处理需求：" + "、".join(sample_titles),
                )
            )

    # 4. 并发活跃分支文件冲突（复用 051 检测器）
    if "branch_conflicts" in enabled_signals and project_id:
        conflict_out = await git_workflow_service.detect_project_code_conflicts(
            db, project_id=project_id, user_id=owner_id
        )
        if conflict_out.pairs:
            sample_files: list[str] = []
            for pair in conflict_out.pairs:
                for path in pair.overlapping_files:
                    if path not in sample_files:
                        sample_files.append(path)
            findings.append(
                HeartbeatFinding(
                    signal="branch_conflicts",
                    severity="critical",
                    title=f"检测到 {len(conflict_out.pairs)} 组并发代码分支文件冲突",
                    detail="冲突文件：" + "、".join(sample_files[:5]),
                )
            )

    return HeartbeatReport(
        project_name=project_name,
        findings=findings,
        checked_at=now_dt,
    )
