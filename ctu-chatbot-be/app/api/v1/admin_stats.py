from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.db.session import get_db
from app.services.llm.proxy import gemini_quota
from app.services.usage import MAX_RANGE_DAYS, Granularity, compute_stats, stats_csv

router = APIRouter(prefix="/admin/stats", tags=["admin"], dependencies=[Depends(require_admin)])


@router.get("/gemini-quota")
def gemini_quota_usage() -> dict:
    """Số request thật do proxy đếm (gồm cả các vòng gọi tool), theo từng model của route /gemini."""
    quota = gemini_quota()
    if quota is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="QUOTA_UNAVAILABLE")
    route, day_reset_at = quota

    def window(used: int, per_project: int, remaining: int | None) -> dict:
        return {"requests": used, "capacity": per_project * route.key_count or None, "remaining": remaining}

    return {
        "key_count": route.key_count,
        "models": [{
            "model": item.model, "ready_keys": item.ready_keys,
            "minute": window(item.requests_minute, item.rpm_per_project, item.remaining_minute),
            "day": window(item.requests_today, item.rpd_per_project, item.remaining_today),
        } for item in route.quotas],
        "day_reset_at": day_reset_at.astimezone(timezone.utc).isoformat(),
    }


def _stats(db: Session, date_from: date | None, date_to: date | None, granularity: Granularity, days: int | None) -> dict:
    try:
        return compute_stats(db, date_from, date_to, granularity, days=days)
    except ValueError:
        raise HTTPException(422, detail="INVALID_RANGE") from None


@router.get("")
def get_stats(
    date_from: date | None = Query(None, alias="from"),
    date_to: date | None = Query(None, alias="to"),
    granularity: Granularity = "auto",
    days: int | None = Query(None, ge=1, le=MAX_RANGE_DAYS, description="N ngày gần nhất (dùng khi không có `from`)"),
    db: Session = Depends(get_db),
) -> dict:
    """Số liệu cho dashboard trong khoảng [from, to] (mặc định 30 ngày gần nhất), gom theo ngày/tuần/tháng, kèm kỳ liền
    trước để so sánh, DAU/WAU/MAU, giờ cao điểm, tần suất sử dụng và người dùng nhiều nhất."""
    return _stats(db, date_from, date_to, granularity, days)


@router.get("/export.csv")
def export_csv(
    date_from: date | None = Query(None, alias="from"),
    date_to: date | None = Query(None, alias="to"),
    granularity: Granularity = "auto",
    days: int | None = Query(None, ge=1, le=MAX_RANGE_DAYS),
    db: Session = Depends(get_db),
) -> Response:
    stats = _stats(db, date_from, date_to, granularity, days)
    name = f"thong-ke_{stats['range']['from']}_{stats['range']['to']}.csv"
    return Response(
        stats_csv(stats),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )
