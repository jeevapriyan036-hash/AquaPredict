from collections import defaultdict
from datetime import date, timedelta

from flask import Blueprint, abort, jsonify, request
from flask_login import current_user
from sqlalchemy import func

from aquapredict.auth import admin_required, ensure_flat_access, resident_required
from aquapredict.extensions import db
from aquapredict.ml.forecaster import predict_single_day_prior
from aquapredict.models import (
    Block,
    CommonAreaReading,
    Flat,
    Forecast,
    ModelRun,
    Reading,
)

api_bp = Blueprint("api", __name__, url_prefix="/api")


@api_bp.route("/admin/charts")
@admin_required
def admin_charts():
    max_d = db.session.query(func.max(Reading.reading_date)).scalar() or date.today()
    days = request.args.get("days", type=int, default=45)
    start_d = max_d - timedelta(days=max(7, min(days, 365)) - 1)

    # 1. Daily trend (last N days)
    flat_daily = (
        db.session.query(Reading.reading_date, func.sum(Reading.consumption_litres))
        .filter(Reading.reading_date >= start_d, Reading.reading_date <= max_d)
        .group_by(Reading.reading_date)
        .all()
    )
    ca_daily = (
        db.session.query(CommonAreaReading.reading_date, func.sum(CommonAreaReading.consumption_litres))
        .filter(CommonAreaReading.reading_date >= start_d, CommonAreaReading.reading_date <= max_d)
        .group_by(CommonAreaReading.reading_date)
        .all()
    )
    f_map = {d: float(v) for d, v in flat_daily}
    c_map = {d: float(v) for d, v in ca_daily}

    daily_labels = []
    daily_flats = []
    daily_common = []
    daily_totals = []
    cur = start_d
    while cur <= max_d:
        daily_labels.append(cur.isoformat())
        fv = f_map.get(cur)
        cv = c_map.get(cur)
        daily_flats.append(round(fv, 1) if fv is not None else None)
        daily_common.append(round(cv, 1) if cv is not None else None)
        if fv is not None or cv is not None:
            daily_totals.append(round((fv or 0.0) + (cv or 0.0), 1))
        else:
            daily_totals.append(None)
        cur += timedelta(days=1)

    # 2. Monthly consumption (last 18 months)
    monthly_totals = defaultdict(float)
    for d, v in db.session.query(Reading.reading_date, func.sum(Reading.consumption_litres)).group_by(Reading.reading_date).all():
        monthly_totals[d.strftime("%Y-%m")] += float(v)
    for d, v in db.session.query(CommonAreaReading.reading_date, func.sum(CommonAreaReading.consumption_litres)).group_by(CommonAreaReading.reading_date).all():
        monthly_totals[d.strftime("%Y-%m")] += float(v)
    month_labels = sorted(monthly_totals.keys())[-18:]
    month_values = [round(monthly_totals[m], 1) for m in month_labels]

    # 3. Actual vs Predicted (last 14 days of building totals + next 14 days forecast)
    avp_start = max_d - timedelta(days=13)
    avp_labels = []
    avp_actual = []
    avp_predicted = []

    # Sum prior-day predictions across active flats for recent 14 days
    active_flats = Flat.query.filter_by(is_active=True).all()
    hist_dates = [avp_start + timedelta(days=i) for i in range(14)]
    for d in hist_dates:
        avp_labels.append(d.isoformat())
        act_val = None
        if d in f_map or d in c_map:
            act_val = round(f_map.get(d, 0.0) + c_map.get(d, 0.0), 1)
        avp_actual.append(act_val)

        # Predicted building total using only prior data (< d)
        day_pred_sum = 0.0
        any_pred = False
        for fl in active_flats:
            p, _ = predict_single_day_prior(fl, d)
            if p is not None:
                day_pred_sum += p
                any_pred = True
        avp_predicted.append(round(day_pred_sum + c_map.get(d, 0.0), 1) if any_pred else None)

    latest_run = ModelRun.query.order_by(ModelRun.run_at.desc(), ModelRun.id.desc()).first()
    if latest_run:
        future_rows = (
            Forecast.query.filter_by(model_run_id=latest_run.id, target_type="building")
            .order_by(Forecast.horizon_day.asc())
            .limit(14)
            .all()
        )
        for fr in future_rows:
            avp_labels.append(fr.forecast_date.isoformat())
            avp_actual.append(None)
            avp_predicted.append(round(float(fr.predicted_litres), 1))

    # 4. Block comparison (last 30 days)
    comp_start = max_d - timedelta(days=29)
    blk_rows = (
        db.session.query(Block.name, func.sum(Reading.consumption_litres), func.count(Reading.id))
        .join(Flat, Flat.block_id == Block.id)
        .join(Reading, Reading.flat_id == Flat.id)
        .filter(Reading.reading_date >= comp_start, Reading.reading_date <= max_d)
        .group_by(Block.name)
        .order_by(Block.name.asc())
        .all()
    )
    block_labels = [b for b, _, _ in blk_rows]
    block_totals = [round(float(t or 0.0), 1) for _, t, _ in blk_rows]
    block_avg_daily = [round(float(t) / cnt, 1) if cnt else 0.0 for _, t, cnt in blk_rows]

    return jsonify(
        {
            "daily_trend": {
                "labels": daily_labels,
                "flats": daily_flats,
                "common_area": daily_common,
                "total": daily_totals,
            },
            "monthly": {"labels": month_labels, "values": month_values},
            "actual_vs_predicted": {
                "labels": avp_labels,
                "actual": avp_actual,
                "predicted": avp_predicted,
            },
            "block_comparison": {
                "labels": block_labels,
                "totals": block_totals,
                "avg_daily": block_avg_daily,
            },
        }
    )


@api_bp.route("/resident/charts")
@resident_required
def resident_charts():
    requested_flat_id = request.args.get("flat_id", type=int)
    if requested_flat_id is not None:
        ensure_flat_access(requested_flat_id)

    flat = Flat.query.get_or_404(current_user.flat_id)
    max_d = (
        db.session.query(func.max(Reading.reading_date))
        .filter(Reading.flat_id == flat.id)
        .scalar()
        or date.today()
    )
    start_d = max_d - timedelta(days=29)

    flat_rows = (
        Reading.query.filter(
            Reading.flat_id == flat.id,
            Reading.reading_date >= start_d,
            Reading.reading_date <= max_d,
        )
        .order_by(Reading.reading_date.asc())
        .all()
    )
    flat_map = {r.reading_date: float(r.consumption_litres) for r in flat_rows}

    # Anonymous block average by day (aggregate only, never individual flat IDs)
    blk_daily = (
        db.session.query(Reading.reading_date, func.avg(Reading.consumption_litres))
        .join(Flat, Reading.flat_id == Flat.id)
        .filter(
            Flat.block_id == flat.block_id,
            Reading.reading_date >= start_d,
            Reading.reading_date <= max_d,
        )
        .group_by(Reading.reading_date)
        .all()
    )
    blk_map = {d: float(v) for d, v in blk_daily}

    labels = []
    flat_vals = []
    blk_avg_vals = []
    pred_vals = []
    cur = start_d
    while cur <= max_d:
        labels.append(cur.isoformat())
        flat_vals.append(round(flat_map[cur], 1) if cur in flat_map else None)
        blk_avg_vals.append(round(blk_map[cur], 1) if cur in blk_map else None)
        p, _ = predict_single_day_prior(flat, cur)
        pred_vals.append(round(p, 1) if p is not None else None)
        cur += timedelta(days=1)

    # Append 14-day forecast
    latest_run = ModelRun.query.order_by(ModelRun.run_at.desc(), ModelRun.id.desc()).first()
    if latest_run:
        fut = (
            Forecast.query.filter_by(model_run_id=latest_run.id, target_type="flat", flat_id=flat.id)
            .order_by(Forecast.horizon_day.asc())
            .limit(14)
            .all()
        )
        for f in fut:
            labels.append(f.forecast_date.isoformat())
            flat_vals.append(None)
            blk_avg_vals.append(None)
            pred_vals.append(round(float(f.predicted_litres), 1))

    # Monthly history for resident's flat only
    m_rows = (
        Reading.query.filter_by(flat_id=flat.id)
        .order_by(Reading.reading_date.asc())
        .all()
    )
    m_buckets = defaultdict(float)
    for r in m_rows:
        m_buckets[r.reading_date.strftime("%Y-%m")] += float(r.consumption_litres)
    m_labels = sorted(m_buckets.keys())[-12:]
    m_vals = [round(m_buckets[k], 1) for k in m_labels]

    return jsonify(
        {
            "trend_and_forecast": {
                "labels": labels,
                "actual": flat_vals,
                "block_avg": blk_avg_vals,
                "predicted": pred_vals,
            },
            "monthly": {"labels": m_labels, "values": m_vals},
        }
    )


@api_bp.route("/flats/<int:flat_id>/summary")
def flat_summary_api(flat_id: int):
    """Explicit flat-level endpoint protected by server-side access control."""
    ensure_flat_access(flat_id)
    flat = Flat.query.get_or_404(flat_id)
    total = (
        db.session.query(func.coalesce(func.sum(Reading.consumption_litres), 0.0))
        .filter(Reading.flat_id == flat.id)
        .scalar()
    )
    return jsonify(
        {
            "flat_id": flat.id,
            "label": flat.label,
            "occupants": flat.occupants,
            "bedrooms": flat.bedrooms,
            "total_litres": round(float(total), 1),
        }
    )
