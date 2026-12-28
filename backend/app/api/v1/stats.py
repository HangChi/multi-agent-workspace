"""统计端点（T078）：GET /stats/overview 仪表盘数据。

对齐 tasks.md T078：
- 所有登录用户（admin/member/viewer）可查看自己的统计
- 数据按用户隔离（owner_id = 当前用户）
- 返回 running/queued/completed_today/failed_today/success_rate_7d/
  cost_today_cents/cost_trend_7d
"""

from fastapi import APIRouter, Query
from fastapi.responses import Response

from app.api.deps import DB, CurrentUser
from app.core.audit import write_audit
from app.services import retention_service, stats_service

router = APIRouter(prefix="/stats", tags=["stats"])


@router.get("/overview")
async def stats_overview(user: CurrentUser, db: DB):
    """仪表盘总览：当前用户的工作负载与成本统计。"""
    return await stats_service.overview(db, user.id, cache=True)


@router.get("/billing")
async def stats_billing(
    user: CurrentUser,
    db: DB,
    month: str | None = Query(
        default=None, max_length=10, description="账单月份 YYYY-MM（默认当月 UTC）"
    ),
):
    """多维成本配额与账单报表（034 #11 / 054 含缓存节省汇总）：admin 查全组织，普通用户查个人可见范围。"""
    return await stats_service.billing_report(
        db, user_id=user.id, is_admin=user.role == "admin", month=month
    )


@router.get("/billing/export")
async def export_billing_report(
    user: CurrentUser,
    db: DB,
    month: str | None = Query(
        default=None, max_length=10, description="账单月份 YYYY-MM（默认当月 UTC）"
    ),
):
    """054：导出指定月份多维账单报表为防公式注入 CSV。"""
    report = await stats_service.billing_report(
        db, user_id=user.id, is_admin=user.role == "admin", month=month
    )
    rows: list[dict] = []
    for p in report.get("by_project", []):
        rows.append(
            {
                "dimension": "project",
                "name": p.get("project_name") or "未归属",
                "run_count": p.get("run_count", 0),
                "cost_cents": p.get("cost_cents", 0),
                "budget_cents": p.get("budget_cents"),
            }
        )
    for d in report.get("by_department", []):
        rows.append(
            {
                "dimension": "department",
                "name": d.get("department_name") or "未归属部门",
                "run_count": d.get("run_count", 0),
                "cost_cents": d.get("cost_cents", 0),
                "budget_cents": d.get("budget_cents"),
            }
        )
    for m in report.get("by_model", []):
        rows.append(
            {
                "dimension": "model",
                "name": m.get("model") or "其他",
                "run_count": m.get("run_count", 0),
                "cost_cents": m.get("cost_cents", 0),
                "budget_cents": None,
            }
        )
    csv_text = retention_service.export_billing_csv(
        month=str(report.get("month") or ""), rows=rows
    )
    await write_audit(
        db,
        user_id=user.id,
        action="billing_report_export",
        target_type="billing",
        target_id=str(report.get("month") or ""),
        detail={"rows": len(rows), "scope": report.get("scope")},
    )
    await db.commit()
    month_tag = str(report.get("month") or "current")
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="billing_{month_tag}.csv"'
        },
    )
