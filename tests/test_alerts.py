from datetime import date, timedelta

from aquapredict.extensions import db
from aquapredict.models import Alert, AlertSetting, Flat, Reading
from aquapredict.services.alerts import evaluate_reading_for_alert, update_alert_status
from aquapredict.models import User


def test_alert_requires_both_pct_and_litres_thresholds_and_prior_only(app):
    with app.app_context():
        flat = Flat.query.filter_by(flat_number="101").first()
        admin = User.query.filter_by(username="admin").first()

        # Seed 20 days of ~200 L/day prior history
        start_d = date(2026, 1, 1)
        for i in range(20):
            db.session.add(
                Reading(
                    flat_id=flat.id,
                    reading_date=start_d + timedelta(days=i),
                    consumption_litres=200.0,
                    is_sample=False,
                )
            )
        db.session.commit()

        # Case 1: +40% (280 L vs 200 L) -> excess is 80 L (< 100 L) -> NO alert
        r_small_excess = Reading(
            flat_id=flat.id,
            reading_date=start_d + timedelta(days=20),
            consumption_litres=280.0,
            is_sample=False,
        )
        db.session.add(r_small_excess)
        db.session.flush()
        assert evaluate_reading_for_alert(r_small_excess) is None

        # Case 2: Raise baseline to 500 L on another flat, or test >100 L but <30%
        flat2 = Flat.query.filter_by(flat_number="102").first()
        for i in range(20):
            db.session.add(
                Reading(
                    flat_id=flat2.id,
                    reading_date=start_d + timedelta(days=i),
                    consumption_litres=500.0,
                    is_sample=False,
                )
            )
        db.session.commit()
        # 610 L vs 500 L: excess = +110 L (> 100 L), but +22% (< 30%) -> NO alert
        r_low_pct = Reading(
            flat_id=flat2.id,
            reading_date=start_d + timedelta(days=20),
            consumption_litres=610.0,
            is_sample=False,
        )
        db.session.add(r_low_pct)
        db.session.flush()
        assert evaluate_reading_for_alert(r_low_pct) is None

        # Case 3: Both conditions satisfied on flat1: 450 L vs ~204 L -> > +30% AND > +100 L -> ALERT
        r_spike = Reading(
            flat_id=flat.id,
            reading_date=start_d + timedelta(days=21),
            consumption_litres=450.0,
            is_sample=False,
        )
        db.session.add(r_spike)
        db.session.flush()
        alert = evaluate_reading_for_alert(r_spike)
        assert alert is not None
        assert alert.status == "new"
        assert "possible issue" in alert.message.lower()
        assert "taps, toilets, and pipelines" in alert.message.lower()
        assert "leak detected" not in alert.message.lower()

        db.session.commit()

        # Lifecycle update -> resolved excludes spike from future training
        update_alert_status(alert, "resolved", reviewer=admin, notes="Replaced toilet flapper", exclude_from_training=True)
        assert alert.status == "resolved"
        assert r_spike.is_fault_excluded is True

        # Threshold configurability check: lower threshold to 10% and 50 L
        setting = AlertSetting.query.first()
        setting.pct_threshold = 10.0
        setting.litres_threshold = 50.0
        db.session.commit()
        assert evaluate_reading_for_alert(r_low_pct) is not None
