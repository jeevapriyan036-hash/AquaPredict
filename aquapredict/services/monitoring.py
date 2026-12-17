from collections import defaultdict
from datetime import date, timedelta
from typing import Dict, List, Optional

from sqlalchemy import func

from aquapredict.extensions import db
from aquapredict.models import (
    Alert,
    Block,
    CommonAreaReading,
    Flat,
    Forecast,
    ModelRun,
    Reading,
)
from aquapredict.services.tank import get_tank_plan


def _month_bounds(ref_date: date) -> tuple[date, date]:
    start = ref_date.replace(day=1)
    return start, ref_date


def get_period_completeness(start_date: date, end_date: date, active_flat_count: int) -> dict:
    """
    Compute data completeness without treating missing days as zero.
    """
    if start_date > end_date or active_flat_count <= 0:
        return {"recorded_count": 0, "expected_count": 0, "completeness_pct": 0.0}
    total_days = (end_date - start_date).days + 1
    expected_count = total_days * active_flat_count
    recorded_count = (
        db.session.query(func.count(Reading.id))
        .join(Flat, Reading.flat_id == Flat.id)
        .filter(
            Flat.is_active.is_(True),
            Reading.reading_date >= start_date,
            Reading.reading_date <= end_date,
        )
        .scalar()
        or 0
    )
    pct = round((recorded_count / expected_count) * 100.0, 1) if expected_count > 0 else 0.0
    return {
        "recorded_count": int(recorded_count),
        "expected_count": int(expected_count),
        "completeness_pct": min(100.0, pct),
    }


def get_admin_dashboard_summary(today: Optional[date] = None) -> dict:
    today = today or date.today()
    month_start, month_end = _month_bounds(today)

    active_flats = Flat.query.filter_by(is_active=True).all()
    active_flat_count = len(active_flats)

    # Today's readings (flats + common areas)
    today_flat_sum, today_flat_count = (
        db.session.query(
            func.coalesce(func.sum(Reading.consumption_litres), 0.0),
            func.count(Reading.id),
        )
        .filter(Reading.reading_date == today)
        .first()
    )
    today_common_sum, today_common_count = (
        db.session.query(
            func.coalesce(func.sum(CommonAreaReading.consumption_litres), 0.0),
            func.count(CommonAreaReading.id),
        )
        .filter(CommonAreaReading.reading_date == today)
        .first()
    )
    has_today_reading = (int(today_flat_count) + int(today_common_count)) > 0
    today_total = round(float(today_flat_sum) + float(today_common_sum), 1) if has_today_reading else None

    # This month's use
    month_flat_sum = (
        db.session.query(func.coalesce(func.sum(Reading.consumption_litres), 0.0))
        .filter(Reading.reading_date >= month_start, Reading.reading_date <= month_end)
        .scalar()
        or 0.0
    )
    month_common_sum = (
        db.session.query(func.coalesce(func.sum(CommonAreaReading.consumption_litres), 0.0))
        .filter(CommonAreaReading.reading_date >= month_start, CommonAreaReading.reading_date <= month_end)
        .scalar()
        or 0.0
    )
    month_total = round(float(month_flat_sum) + float(month_common_sum), 1)
    month_completeness = get_period_completeness(month_start, month_end, active_flat_count)

    # Total recorded use across all dates
    all_flat_sum = db.session.query(func.coalesce(func.sum(Reading.consumption_litres), 0.0)).scalar() or 0.0
    all_common_sum = db.session.query(func.coalesce(func.sum(CommonAreaReading.consumption_litres), 0.0)).scalar() or 0.0
    total_recorded = round(float(all_flat_sum) + float(all_common_sum), 1)

    min_date_row = db.session.query(func.min(Reading.reading_date)).scalar()
    max_date_row = db.session.query(func.max(Reading.reading_date)).scalar()
    if min_date_row and max_date_row:
        overall_completeness = get_period_completeness(min_date_row, max_date_row, active_flat_count)
    else:
        overall_completeness = {"recorded_count": 0, "expected_count": 0, "completeness_pct": 0.0}

    # Next 30 days forecast
    latest_run = ModelRun.query.order_by(ModelRun.run_at.desc(), ModelRun.id.desc()).first()
    next_30_forecast = None
    if latest_run:
        forecast_sum = (
            db.session.query(func.sum(Forecast.predicted_litres))
            .filter(
                Forecast.model_run_id == latest_run.id,
                Forecast.target_type == "building",
                Forecast.horizon_day <= 30,
            )
            .scalar()
        )
        if forecast_sum is not None:
            next_30_forecast = round(float(forecast_sum), 1)

    # Tank status
    tank_plan = get_tank_plan(horizon_days=7)

    # Open alerts (new or inspecting)
    open_alerts = (
        Alert.query.filter(Alert.status.in_(["new", "inspecting"]))
        .order_by(Alert.alert_date.desc(), Alert.id.desc())
        .all()
    )

    # Flat comparison table (last 30 days from latest reading date or today)
    anchor_date = max_date_row or today
    comp_start = anchor_date - timedelta(days=29)
    flat_rows = (
        db.session.query(
            Flat.id,
            Flat.flat_number,
            Block.name.label("block_name"),
            Flat.occupants,
            Flat.bedrooms,
            func.count(Reading.id).label("days_recorded"),
            func.coalesce(func.sum(Reading.consumption_litres), 0.0).label("total_litres"),
        )
        .join(Block, Flat.block_id == Block.id)
        .outerjoin(
            Reading,
            db.and_(
                Reading.flat_id == Flat.id,
                Reading.reading_date >= comp_start,
                Reading.reading_date <= anchor_date,
            ),
        )
        .filter(Flat.is_active.is_(True))
        .group_by(Flat.id, Flat.flat_number, Block.name, Flat.occupants, Flat.bedrooms)
        .order_by(Block.name.asc(), Flat.flat_number.asc())
        .all()
    )

    flat_comparisons: List[dict] = []
    for row in flat_rows:
        days_rec = int(row.days_recorded or 0)
        tot = float(row.total_litres or 0.0)
        occ = int(row.occupants or 0)
        avg_day = (tot / days_rec) if days_rec > 0 else None
        per_occ_total = (tot / occ) if (occ > 0 and days_rec > 0) else None
        per_occ_day = (avg_day / occ) if (occ > 0 and avg_day is not None) else None
        flat_comparisons.append(
            {
                "flat_id": row.id,
                "label": f"{row.block_name}-{row.flat_number}",
                "block_name": row.block_name,
                "occupants": occ,
                "bedrooms": int(row.bedrooms),
                "days_recorded": days_rec,
                "completeness_pct": round((days_rec / 30.0) * 100.0, 1),
                "total_litres": round(tot, 1),
                "avg_daily_litres": round(avg_day, 1) if avg_day is not None else None,
                "litres_per_occupant": round(per_occ_total, 1) if per_occ_total is not None else None,
                "litres_per_occupant_day": round(per_occ_day, 1) if per_occ_day is not None else None,
            }
        )

    return {
        "today": today,
        "has_today_reading": has_today_reading,
        "today_total": today_total,
        "today_flat_count": int(today_flat_count),
        "active_flat_count": active_flat_count,
        "month_total": month_total,
        "month_completeness": month_completeness,
        "total_recorded": total_recorded,
        "overall_completeness": overall_completeness,
        "next_30_forecast": next_30_forecast,
        "latest_run": latest_run,
        "tank_plan": tank_plan,
        "open_alerts": open_alerts,
        "flat_comparisons": flat_comparisons,
        "comparison_window": (comp_start, anchor_date),
    }


def get_resident_dashboard_summary(flat: Flat, today: Optional[date] = None) -> dict:
    """
    Build resident-scoped dashboard summary.
    Never returns individual records for any other flat — only this flat's data
    plus an anonymous block-level average.
    """
    today = today or date.today()
    month_start, month_end = _month_bounds(today)

    today_reading = Reading.query.filter_by(flat_id=flat.id, reading_date=today).first()
    has_today_reading = today_reading is not None
    today_use = round(float(today_reading.consumption_litres), 1) if today_reading else None

    month_rows = Reading.query.filter(
        Reading.flat_id == flat.id,
        Reading.reading_date >= month_start,
        Reading.reading_date <= month_end,
    ).all()
    month_use = round(sum(float(r.consumption_litres) for r in month_rows), 1)
    days_elapsed = (month_end - month_start).days + 1
    month_completeness_pct = round((len(month_rows) / days_elapsed) * 100.0, 1) if days_elapsed > 0 else 0.0

    all_rows = Reading.query.filter_by(flat_id=flat.id).order_by(Reading.reading_date.desc()).all()
    total_recorded = round(sum(float(r.consumption_litres) for r in all_rows), 1)
    recent_30_rows = all_rows[:30]

    flat_avg_day = (
        round(sum(float(r.consumption_litres) for r in recent_30_rows) / len(recent_30_rows), 1)
        if recent_30_rows
        else None
    )
    flat_per_occ_day = (
        round(flat_avg_day / flat.occupants, 1)
        if (flat_avg_day is not None and flat.occupants > 0)
        else None
    )

    # Anonymous block average (aggregated across all active flats in the same block, last 30 days)
    latest_date = all_rows[0].reading_date if all_rows else today
    comp_start = latest_date - timedelta(days=29)
    block_flat_stats = (
        db.session.query(
            func.avg(Reading.consumption_litres).label("avg_flat_day"),
            func.sum(Reading.consumption_litres).label("sum_litres"),
            func.count(Reading.id).label("cnt"),
        )
        .join(Flat, Reading.flat_id == Flat.id)
        .filter(
            Flat.block_id == flat.block_id,
            Flat.is_active.is_(True),
            Reading.reading_date >= comp_start,
            Reading.reading_date <= latest_date,
        )
        .first()
    )
    block_avg_day = (
        round(float(block_flat_stats.avg_flat_day), 1)
        if block_flat_stats and block_flat_stats.avg_flat_day is not None
        else None
    )

    # Anonymous block per-occupant daily average
    block_occ_rows = (
        db.session.query(
            Reading.consumption_litres,
            Flat.occupants,
        )
        .join(Flat, Reading.flat_id == Flat.id)
        .filter(
            Flat.block_id == flat.block_id,
            Flat.is_active.is_(True),
            Flat.occupants > 0,
            Reading.reading_date >= comp_start,
            Reading.reading_date <= latest_date,
        )
        .all()
    )
    block_per_occ_day = (
        round(sum(float(c) / int(o) for c, o in block_occ_rows) / len(block_occ_rows), 1)
        if block_occ_rows
        else None
    )

    # Forecast for this flat from latest ModelRun
    latest_run = ModelRun.query.order_by(ModelRun.run_at.desc(), ModelRun.id.desc()).first()
    flat_forecasts: List[Forecast] = []
    next_7_forecast = None
    next_30_forecast = None
    if latest_run:
        flat_forecasts = (
            Forecast.query.filter_by(
                model_run_id=latest_run.id, target_type="flat", flat_id=flat.id
            )
            .order_by(Forecast.horizon_day.asc())
            .all()
        )
        if flat_forecasts:
            next_7_forecast = round(sum(f.predicted_litres for f in flat_forecasts[:7]), 1)
            next_30_forecast = round(sum(f.predicted_litres for f in flat_forecasts[:30]), 1)

    flat_alerts = (
        Alert.query.filter_by(flat_id=flat.id)
        .order_by(Alert.alert_date.desc(), Alert.id.desc())
        .limit(20)
        .all()
    )
    tank_plan = get_tank_plan(horizon_days=7)

    return {
        "flat": flat,
        "today": today,
        "has_today_reading": has_today_reading,
        "today_use": today_use,
        "month_use": month_use,
        "month_completeness_pct": month_completeness_pct,
        "month_recorded_days": len(month_rows),
        "month_total_days": days_elapsed,
        "total_recorded": total_recorded,
        "flat_avg_day": flat_avg_day,
        "flat_per_occ_day": flat_per_occ_day,
        "block_avg_day": block_avg_day,
        "block_per_occ_day": block_per_occ_day,
        "latest_run": latest_run,
        "flat_forecasts": flat_forecasts,
        "next_7_forecast": next_7_forecast,
        "next_30_forecast": next_30_forecast,
        "alerts": flat_alerts,
        "recent_readings": all_rows[:60],
        "tank_plan": tank_plan,
    }
