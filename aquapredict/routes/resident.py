from datetime import date, datetime, timedelta
from typing import Optional

from flask import Blueprint, Response, abort, render_template, request
from flask_login import current_user

from aquapredict.auth import resident_required
from aquapredict.extensions import db
from aquapredict.models import Flat, Reading
from aquapredict.services.monitoring import get_resident_dashboard_summary
from aquapredict.services.reports import (
    build_accuracy_report,
    build_alerts_tank_report,
    build_comparison_report,
    build_consumption_report,
    export_report_to_pdf,
    export_rows_to_csv,
)
from aquapredict.services.tips import get_conservation_tips_for_flat

resident_bp = Blueprint("resident", __name__, url_prefix="/resident")


def _parse_date(val: Optional[str], default: date) -> date:
    if not val:
        return default
    return datetime.strptime(val.strip(), "%Y-%m-%d").date()


def _guard_optional_flat_param() -> Flat:
    requested_flat_id = request.args.get("flat_id", type=int)
    if requested_flat_id is not None and requested_flat_id != current_user.flat_id:
        abort(403)
    return Flat.query.get_or_404(current_user.flat_id)


@resident_bp.route("/dashboard")
@resident_required
def dashboard():
    flat = _guard_optional_flat_param()
    summary = get_resident_dashboard_summary(flat)
    tips = get_conservation_tips_for_flat(flat, tank_plan=summary["tank_plan"])
    return render_template("resident/dashboard.html", summary=summary, tips=tips)


@resident_bp.route("/reports")
@resident_required
def reports():
    flat = _guard_optional_flat_param()
    max_d = (
        db.session.query(db.func.max(Reading.reading_date))
        .filter(Reading.flat_id == flat.id)
        .scalar()
        or date.today()
    )
    start_date = _parse_date(request.args.get("start_date"), max_d - timedelta(days=29))
    end_date = _parse_date(request.args.get("end_date"), max_d)
    report_type = request.args.get("report_type", "consumption")

    if start_date > end_date:
        start_date, end_date = end_date, start_date

    if report_type == "comparison":
        report_data = build_comparison_report(start_date, end_date, flat_id=flat.id)
    elif report_type == "accuracy":
        report_data = build_accuracy_report(start_date, end_date, flat_id=flat.id)
    elif report_type == "alerts_tank":
        report_data = build_alerts_tank_report(start_date, end_date, flat_id=flat.id)
    else:
        report_type = "consumption"
        report_data = build_consumption_report(start_date, end_date, flat_id=flat.id)

    return render_template(
        "resident/reports.html",
        flat=flat,
        report_type=report_type,
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
        report_data=report_data,
    )


@resident_bp.route("/reports/export")
@resident_required
def export_report():
    flat = _guard_optional_flat_param()
    max_d = (
        db.session.query(db.func.max(Reading.reading_date))
        .filter(Reading.flat_id == flat.id)
        .scalar()
        or date.today()
    )
    start_date = _parse_date(request.args.get("start_date"), max_d - timedelta(days=29))
    end_date = _parse_date(request.args.get("end_date"), max_d)
    report_type = request.args.get("report_type", "consumption")
    fmt = request.args.get("format", "csv").lower()

    if start_date > end_date:
        start_date, end_date = end_date, start_date

    subtitle = f"Flat {flat.label} | Period: {start_date.isoformat()} to {end_date.isoformat()}"

    if report_type == "comparison":
        payload = build_comparison_report(start_date, end_date, flat_id=flat.id)
        headers = ["Flat", "Occupants", "Recorded Days", "Completeness %", "Total (L)", "Avg/Day (L)", "L/Occupant", "Data Tag"]
        rows = [
            [r["flat"], r["occupants"], r["recorded_days"], r["completeness_pct"], r["total_litres"], r["avg_daily_litres"], r["litres_per_occupant"], r["data_tag"]]
            for r in payload["flat_rows"]
        ]
        blk_headers = ["Scope", "Flats", "Total (L)", "Avg Daily/Flat (L)"]
        blk_rows = [[b["block"], b["flats"], b["total_litres"], b["avg_daily_per_flat"]] for b in payload["block_rows"]]
        sections = [("Your Flat Usage", headers, rows), ("Anonymous Block Average", blk_headers, blk_rows)]
        title = f"Flat {flat.label} vs Anonymous Block Average"

    elif report_type == "accuracy":
        payload = build_accuracy_report(start_date, end_date, flat_id=flat.id)
        headers = ["Date", "Flat", "Actual (L)", "Predicted (L)", "Error (L)", "Method", "Data Tag"]
        rows = [
            [r["date"], r["flat"], r["actual_litres"], r["predicted_litres"], r["error_litres"], r["method"], r["data_tag"]]
            for r in payload["rows"]
        ]
        sections = [(f"Actual vs Predicted — Flat {flat.label}", headers, rows)]
        title = f"Flat {flat.label} Forecast Accuracy Report"

    elif report_type == "alerts_tank":
        payload = build_alerts_tank_report(start_date, end_date, flat_id=flat.id)
        headers = ["Date", "Flat", "Actual (L)", "Predicted (L)", "Excess (L)", "Excess %", "Status", "Data Tag"]
        rows = [
            [a["date"], a["flat"], a["actual_litres"], a["predicted_litres"], a["excess_litres"], a["excess_pct"], a["status"], a["data_tag"]]
            for a in payload["alerts"]
        ]
        sections = [(f"Alerts — Flat {flat.label}", headers, rows)]
        title = f"Flat {flat.label} Alert History Report"

    else:
        payload = build_consumption_report(start_date, end_date, flat_id=flat.id)
        headers = ["Date", "Consumption (L)", "Completeness %", "Data Tag"]
        rows = [
            [d["date"], d["flat_litres"], d["completeness_pct"], d["data_tag"]]
            for d in payload["daily"]
        ]
        sections = [(f"Daily Consumption — Flat {flat.label}", headers, rows)]
        title = f"Flat {flat.label} Water Consumption Report"

    if fmt == "pdf":
        pdf_bytes = export_report_to_pdf(title=title, subtitle=subtitle, sections=sections)
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f"attachment; filename=aquapredict_flat_{flat.flat_number}_{report_type}.pdf"},
        )

    csv_bytes = export_rows_to_csv(sections[0][1], sections[0][2])
    return Response(
        csv_bytes,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=aquapredict_flat_{flat.flat_number}_{report_type}.csv"},
    )
