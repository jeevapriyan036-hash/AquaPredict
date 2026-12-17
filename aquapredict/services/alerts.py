from typing import Optional

from aquapredict.extensions import db
from aquapredict.ml.forecaster import predict_single_day_prior
from aquapredict.models import Alert, AlertSetting, Reading, User, utcnow

VALID_ALERT_STATUSES = ("new", "inspecting", "resolved", "false_alarm")


def get_alert_settings() -> AlertSetting:
    setting = AlertSetting.query.order_by(AlertSetting.id.asc()).first()
    if setting is None:
        setting = AlertSetting(pct_threshold=30.0, litres_threshold=100.0)
        db.session.add(setting)
        db.session.commit()
    return setting


def evaluate_reading_for_alert(reading: Reading) -> Optional[Alert]:
    """
    Evaluate a flat reading for unusual consumption using ONLY data available
    before reading.reading_date.
    Raises an alert when BOTH conditions hold:
      a) Actual use exceeds predicted use by > pct_threshold% (default 30%).
      b) Excess litres > litres_threshold (default 100 L).
    """
    if reading.is_fault_excluded:
        return None

    setting = get_alert_settings()
    predicted, method = predict_single_day_prior(
        flat=reading.flat,
        target_date=reading.reading_date,
        is_sample=None,
    )
    if predicted is None:
        return None

    actual = float(reading.consumption_litres)
    excess = actual - predicted

    if predicted > 0:
        excess_pct = (excess / predicted) * 100.0
    else:
        excess_pct = 100.0 if excess > 0 else 0.0

    cond_pct = actual > predicted * (1.0 + setting.pct_threshold / 100.0)
    cond_litres = excess > setting.litres_threshold

    if cond_pct and cond_litres:
        sample_prefix = "[Sample] " if reading.is_sample else ""
        msg = (
            f"{sample_prefix}Possible unusual consumption on {reading.reading_date.isoformat()} "
            f"for Flat {reading.flat.label}: recorded {actual:.1f} L vs expected {predicted:.1f} L "
            f"(+{excess:.1f} L, +{excess_pct:.1f}% via {method}). "
            f"This is a possible issue that needs inspection — please check taps, toilets, and pipelines."
        )
        existing = Alert.query.filter_by(
            flat_id=reading.flat_id, alert_date=reading.reading_date
        ).first()
        if existing:
            existing.actual_litres = round(actual, 2)
            existing.predicted_litres = round(predicted, 2)
            existing.excess_litres = round(excess, 2)
            existing.excess_pct = round(excess_pct, 2)
            existing.message = msg
            existing.is_sample = reading.is_sample
            return existing

        alert = Alert(
            flat_id=reading.flat_id,
            alert_date=reading.reading_date,
            actual_litres=round(actual, 2),
            predicted_litres=round(predicted, 2),
            excess_litres=round(excess, 2),
            excess_pct=round(excess_pct, 2),
            status="new",
            message=msg,
            is_sample=reading.is_sample,
        )
        db.session.add(alert)
        return alert

    return None


def update_alert_status(
    alert: Alert,
    new_status: str,
    reviewer: User,
    notes: Optional[str] = None,
    exclude_from_training: Optional[bool] = None,
) -> Alert:
    if new_status not in VALID_ALERT_STATUSES:
        raise ValueError(f"Invalid alert status '{new_status}'.")

    alert.status = new_status
    alert.reviewed_by_id = reviewer.id
    alert.reviewed_at = utcnow()
    if notes is not None:
        alert.resolution_notes = notes.strip()[:255] if notes else None

    # Update fault exclusion flag on the matching reading if requested or implied
    reading = Reading.query.filter_by(
        flat_id=alert.flat_id, reading_date=alert.alert_date
    ).first()
    if reading is not None:
        if exclude_from_training is not None:
            reading.is_fault_excluded = bool(exclude_from_training)
        elif new_status == "resolved":
            reading.is_fault_excluded = True
        elif new_status == "false_alarm":
            reading.is_fault_excluded = False

    db.session.commit()
    return alert
