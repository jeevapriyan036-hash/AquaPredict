from datetime import date, timedelta
import math

import numpy as np

from aquapredict.extensions import db
from aquapredict.ml.forecaster import train_model_and_generate_forecasts
from aquapredict.ml.pipeline import explain_r2, train_and_evaluate
from aquapredict.models import CommonAreaReading, Flat, Forecast, Reading


def test_ml_chronological_split_fault_exclusion_and_short_history_estimate(app):
    with app.app_context():
        flats = Flat.query.order_by(Flat.id.asc()).all()
        f_long1, f_long2, f_short = flats[0], flats[1], flats[2]

        start_d = date(2025, 1, 1)
        # Populate 90 days for f_long1 & f_long2 (measured), plus 15 days for f_short (< 30 days!)
        for i in range(90):
            d = start_d + timedelta(days=i)
            season = 30.0 * math.sin(2 * math.pi * d.timetuple().tm_yday / 365.25)
            wknd = 40.0 if d.weekday() >= 5 else 0.0
            db.session.add(
                Reading(
                    flat_id=f_long1.id,
                    reading_date=d,
                    consumption_litres=round(340.0 + season + wknd + (i % 3) * 5.0, 1),
                    is_sample=False,
                    is_fault_excluded=(i == 50),  # Fault-excluded day should be skipped
                )
            )
            db.session.add(
                Reading(
                    flat_id=f_long2.id,
                    reading_date=d,
                    consumption_litres=round(250.0 + season + wknd, 1),
                    is_sample=False,
                )
            )
            if i >= 75:
                # Only 15 days of history for f_short
                db.session.add(
                    Reading(
                        flat_id=f_short.id,
                        reading_date=d,
                        consumption_litres=400.0,
                        is_sample=False,
                    )
                )
            db.session.add(
                CommonAreaReading(
                    category="garden",
                    reading_date=d,
                    consumption_litres=150.0,
                    is_sample=False,
                )
            )

        # Also add sample data with huge offset to verify measured_only ignores sample data!
        for i in range(40):
            d = start_d + timedelta(days=200 + i)
            db.session.add(
                Reading(
                    flat_id=f_long1.id,
                    reading_date=d,
                    consumption_litres=9999.0,
                    is_sample=True,
                )
            )
        db.session.commit()

        run = train_model_and_generate_forecasts(data_mode="measured_only")

        # Chronological split: train strictly precedes test
        assert run.train_end_date < run.test_start_date
        assert run.include_sample is False
        # Sample data (date 2025-07-20+) was NOT included in measured_only training
        assert run.test_end_date <= start_d + timedelta(days=89)

        # Verify 30-day forecasts exist and all predictions >= 0
        f_short_forecasts = Forecast.query.filter_by(
            model_run_id=run.id, target_type="flat", flat_id=f_short.id
        ).all()
        assert len(f_short_forecasts) == 30
        assert all(fc.is_estimate is True for fc in f_short_forecasts)
        assert all("Estimate" in (fc.method_note or "") for fc in f_short_forecasts)
        assert all(abs(fc.predicted_litres - 400.0) < 1e-6 for fc in f_short_forecasts)

        f_long_forecasts = Forecast.query.filter_by(
            model_run_id=run.id, target_type="flat", flat_id=f_long1.id
        ).all()
        assert len(f_long_forecasts) == 30
        assert all(fc.is_estimate is False for fc in f_long_forecasts)
        assert all(fc.predicted_litres >= 0.0 for fc in f_long_forecasts)

        # Building forecast includes common area (150 L/day)
        b_fc = Forecast.query.filter_by(
            model_run_id=run.id, target_type="building", horizon_day=1
        ).first()
        ca_fc = Forecast.query.filter_by(
            model_run_id=run.id, target_type="common_area", horizon_day=1
        ).first()
        assert ca_fc.predicted_litres == 150.0
        assert b_fc.predicted_litres > ca_fc.predicted_litres


def test_negative_r2_allowed_and_explained():
    # Construct records where training pattern reverses/jumps sharply in test window -> negative R2
    start_d = date(2025, 1, 1)
    records = []
    for i in range(60):
        d = start_d + timedelta(days=i)
        # First 48 days climb steadily; last 12 days drop/oscillate around a different regime
        val = (200.0 + i * 15.0) if i < 48 else (300.0 + (i % 2) * 5.0)
        records.append(
            {
                "flat_id": 1,
                "reading_date": d,
                "consumption_litres": val,
                "occupants": 2,
                "bedrooms": 2,
                "is_fault_excluded": False,
            }
        )
    res = train_and_evaluate(records)
    assert res.next_day.r2 < 0.0
    note = explain_r2(res.next_day.r2)
    assert "negative" in note.lower()
    assert "worse" in note.lower() or "higher squared error" in note.lower()
