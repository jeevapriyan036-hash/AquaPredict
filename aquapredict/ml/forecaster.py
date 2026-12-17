from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import numpy as np
import pandas as pd
from flask import current_app

from aquapredict.extensions import db
from aquapredict.ml.features import ALL_FEATURE_COLUMNS, build_feature_row
from aquapredict.ml.pipeline import TrainingResult, load_pipeline, train_and_evaluate
from aquapredict.models import (
    CommonAreaReading,
    Flat,
    Forecast,
    Holiday,
    ModelRun,
    Reading,
)


def _get_holiday_dates() -> Set[date]:
    return {h.holiday_date for h in Holiday.query.all()}


def _model_artifact_path(run_id: Optional[int] = None) -> Path:
    base_dir = Path(current_app.config["MODEL_ARTIFACTS_DIR"])
    base_dir.mkdir(parents=True, exist_ok=True)
    if run_id is not None:
        return base_dir / f"linear_regression_run_{run_id}.joblib"
    return base_dir / "linear_regression_latest.joblib"


def _fetch_flat_records(is_sample: bool) -> List[dict]:
    """
    Fetch readings strictly separated by is_sample flag so sample data is never
    mixed with measured data during training.
    """
    rows = (
        db.session.query(Reading, Flat)
        .join(Flat, Reading.flat_id == Flat.id)
        .filter(Reading.is_sample.is_(is_sample), Flat.is_active.is_(True))
        .order_by(Reading.reading_date.asc(), Flat.id.asc())
        .all()
    )
    return [
        {
            "flat_id": flat.id,
            "reading_date": r.reading_date,
            "consumption_litres": float(r.consumption_litres),
            "occupants": int(flat.occupants),
            "bedrooms": int(flat.bedrooms),
            "is_fault_excluded": bool(r.is_fault_excluded),
        }
        for r, flat in rows
    ]


def _compute_common_area_weekday_averages(
    is_sample: bool,
    as_of_date: date,
    lookback_days: int = 56,
) -> Dict[int, float]:
    """
    Forecast common-area use separately using its recent weekday average (0=Mon..6=Sun).
    Missing days are treated as missing, not zero.
    """
    start_date = as_of_date - timedelta(days=lookback_days)
    rows = (
        CommonAreaReading.query.filter(
            CommonAreaReading.is_sample.is_(is_sample),
            CommonAreaReading.is_fault_excluded.is_(False),
            CommonAreaReading.reading_date >= start_date,
            CommonAreaReading.reading_date <= as_of_date,
        )
        .all()
    )
    # Sum categories per date first to get daily building common-area total
    daily_totals: Dict[date, float] = defaultdict(float)
    for row in rows:
        daily_totals[row.reading_date] += float(row.consumption_litres)

    if not daily_totals:
        # Fallback: check any non-fault common area readings for that is_sample mode
        all_rows = CommonAreaReading.query.filter(
            CommonAreaReading.is_sample.is_(is_sample),
            CommonAreaReading.is_fault_excluded.is_(False),
            CommonAreaReading.reading_date <= as_of_date,
        ).all()
        for row in all_rows:
            daily_totals[row.reading_date] += float(row.consumption_litres)

    if not daily_totals:
        return {wd: 0.0 for wd in range(7)}

    by_weekday: Dict[int, List[float]] = defaultdict(list)
    for d, total in daily_totals.items():
        by_weekday[d.weekday()].append(total)

    overall_mean = float(np.mean(list(daily_totals.values())))
    return {
        wd: float(np.mean(by_weekday[wd])) if by_weekday[wd] else overall_mean
        for wd in range(7)
    }


def train_model_and_generate_forecasts(
    data_mode: str = "measured_only",
    trained_by_id: Optional[int] = None,
    horizon_days: int = 30,
) -> ModelRun:
    """
    Train the Linear Regression pipeline strictly on either measured_only (is_sample=False)
    or sample_only (is_sample=True), save the ModelRun metrics, and generate 30-day
    recursive forecasts for every active flat, common areas, and building total.
    """
    if data_mode not in ("measured_only", "sample_only"):
        raise ValueError("data_mode must be 'measured_only' or 'sample_only'")

    is_sample = data_mode == "sample_only"
    records = _fetch_flat_records(is_sample=is_sample)
    holidays = _get_holiday_dates()

    latest_path = _model_artifact_path()
    result: TrainingResult = train_and_evaluate(
        records=records,
        custom_holidays=holidays,
        artifact_path=latest_path,
    )

    model_run = ModelRun(
        data_mode=data_mode,
        include_sample=is_sample,
        train_start_date=result.train_start_date,
        train_end_date=result.train_end_date,
        test_start_date=result.test_start_date,
        test_end_date=result.test_end_date,
        train_rows=result.train_rows,
        test_rows=result.test_rows,
        mae_next_day=result.next_day.mae,
        rmse_next_day=result.next_day.rmse,
        r2_next_day=result.next_day.r2,
        mae_7_day=result.seven_day.mae,
        rmse_7_day=result.seven_day.rmse,
        r2_7_day=result.seven_day.r2,
        mae_30_day=result.thirty_day.mae,
        rmse_30_day=result.thirty_day.rmse,
        r2_30_day=result.thirty_day.r2,
        mae_baseline_next_day=result.next_day.baseline_mae,
        rmse_baseline_next_day=result.next_day.baseline_rmse,
        r2_baseline_next_day=result.next_day.baseline_r2,
        mae_baseline_7_day=result.seven_day.baseline_mae,
        rmse_baseline_7_day=result.seven_day.baseline_rmse,
        r2_baseline_7_day=result.seven_day.baseline_r2,
        mae_baseline_30_day=result.thirty_day.baseline_mae,
        rmse_baseline_30_day=result.thirty_day.baseline_rmse,
        r2_baseline_30_day=result.thirty_day.baseline_r2,
        beats_baseline=result.beats_baseline,
        baseline_comparison_note=result.baseline_comparison_note,
        model_path=str(latest_path),
        trained_by_id=trained_by_id,
    )
    db.session.add(model_run)
    db.session.flush()

    # Save versioned artifact alongside latest
    versioned_path = _model_artifact_path(model_run.id)
    import joblib
    joblib.dump(result.pipeline, versioned_path)
    model_run.model_path = str(versioned_path)

    # Generate forecasts starting the day after the latest reading in the active dataset
    # (or if no readings in active mode, fallback to today)
    clean_records = [r for r in records if not r["is_fault_excluded"]]
    if clean_records:
        anchor_date = max(r["reading_date"] for r in clean_records)
    else:
        anchor_date = date.today()

    # Build per-flat clean history dict
    flat_histories: Dict[int, Dict[date, float]] = defaultdict(dict)
    for r in clean_records:
        flat_histories[int(r["flat_id"])][r["reading_date"]] = float(r["consumption_litres"])

    active_flats = Flat.query.filter_by(is_active=True).order_by(Flat.id.asc()).all()
    common_weekday_avg = _compute_common_area_weekday_averages(is_sample=is_sample, as_of_date=anchor_date)

    daily_building_totals: Dict[date, float] = defaultdict(float)
    forecast_objects: List[Forecast] = []

    for flat in active_flats:
        hist = dict(flat_histories.get(flat.id, {}))
        non_fault_count = len(hist)

        if non_fault_count < 30:
            # Rule: For a flat with under 30 days of history, show its available average
            # and label it as an estimate, not a model forecast.
            avg_val = max(0.0, float(np.mean(list(hist.values())))) if hist else 0.0
            for h in range(1, horizon_days + 1):
                f_date = anchor_date + timedelta(days=h)
                forecast_objects.append(
                    Forecast(
                        model_run_id=model_run.id,
                        target_type="flat",
                        flat_id=flat.id,
                        forecast_date=f_date,
                        horizon_day=h,
                        predicted_litres=round(avg_val, 2),
                        is_estimate=True,
                        method_note="Estimate (< 30 days history)",
                    )
                )
                daily_building_totals[f_date] += round(avg_val, 2)
        else:
            # Recursive 30-day forecasting: feed each prediction into the next day's inputs
            sim_hist = dict(hist)
            for h in range(1, horizon_days + 1):
                f_date = anchor_date + timedelta(days=h)
                feat = build_feature_row(
                    target_date=f_date,
                    history_by_date=sim_hist,
                    occupants=flat.occupants,
                    bedrooms=flat.bedrooms,
                    custom_holidays=holidays,
                )
                X_row = pd.DataFrame([feat], columns=ALL_FEATURE_COLUMNS)
                pred = float(result.pipeline.predict(X_row)[0])
                pred = max(0.0, pred)
                sim_hist[f_date] = pred

                forecast_objects.append(
                    Forecast(
                        model_run_id=model_run.id,
                        target_type="flat",
                        flat_id=flat.id,
                        forecast_date=f_date,
                        horizon_day=h,
                        predicted_litres=round(pred, 2),
                        is_estimate=False,
                        method_note="Linear Regression",
                    )
                )
                daily_building_totals[f_date] += round(pred, 2)

    # Common area & Building total forecasts
    for h in range(1, horizon_days + 1):
        f_date = anchor_date + timedelta(days=h)
        ca_pred = max(0.0, float(common_weekday_avg.get(f_date.weekday(), 0.0)))
        ca_pred_rounded = round(ca_pred, 2)
        forecast_objects.append(
            Forecast(
                model_run_id=model_run.id,
                target_type="common_area",
                flat_id=None,
                forecast_date=f_date,
                horizon_day=h,
                predicted_litres=ca_pred_rounded,
                is_estimate=False,
                method_note="Common-area recent weekday average",
            )
        )
        building_pred = round(daily_building_totals[f_date] + ca_pred_rounded, 2)
        forecast_objects.append(
            Forecast(
                model_run_id=model_run.id,
                target_type="building",
                flat_id=None,
                forecast_date=f_date,
                horizon_day=h,
                predicted_litres=building_pred,
                is_estimate=False,
                method_note="Sum of flat forecasts + common areas",
            )
        )

    db.session.add_all(forecast_objects)
    db.session.commit()
    return model_run


def predict_single_day_prior(
    flat: Flat,
    target_date: date,
    is_sample: Optional[bool] = None,
) -> Tuple[Optional[float], str]:
    """
    Predict consumption for `target_date` using ONLY data strictly BEFORE `target_date`
    (reading_date < target_date, excluding fault-excluded readings).
    Used for unusual usage alert evaluation without data leakage.
    """
    query = Reading.query.filter(
        Reading.flat_id == flat.id,
        Reading.reading_date < target_date,
        Reading.is_fault_excluded.is_(False),
    )
    if is_sample is not None:
        query = query.filter(Reading.is_sample.is_(is_sample))

    prior_readings = query.order_by(Reading.reading_date.asc()).all()
    if not prior_readings:
        return None, "No prior readings available"

    hist: Dict[date, float] = {r.reading_date: float(r.consumption_litres) for r in prior_readings}
    prior_avg = float(np.mean(list(hist.values())))

    # Check if we have a trained pipeline and >= 30 days of prior history
    latest_run = ModelRun.query.order_by(ModelRun.run_at.desc(), ModelRun.id.desc()).first()
    if len(hist) >= 30 and latest_run and latest_run.model_path:
        pipeline = load_pipeline(Path(latest_run.model_path))
        if pipeline is not None:
            holidays = _get_holiday_dates()
            feat = build_feature_row(
                target_date=target_date,
                history_by_date=hist,
                occupants=flat.occupants,
                bedrooms=flat.bedrooms,
                custom_holidays=holidays,
            )
            X_row = pd.DataFrame([feat], columns=ALL_FEATURE_COLUMNS)
            pred = max(0.0, float(pipeline.predict(X_row)[0]))
            return round(pred, 2), "Linear Regression (prior data)"

    # Fallback / < 30 days prior history: recent 28-day prior average (or all prior days)
    recent_vals = [
        val for d, val in hist.items() if d >= target_date - timedelta(days=28)
    ]
    est = max(0.0, float(np.mean(recent_vals)) if recent_vals else prior_avg)
    return round(est, 2), "Prior available average (< 30 days or no trained model)"
