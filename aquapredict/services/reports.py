import csv
from collections import defaultdict
from datetime import date, timedelta
import io
from typing import Dict, List, Optional, Tuple

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import func

from aquapredict.extensions import db
from aquapredict.ml.forecaster import predict_single_day_prior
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


def build_consumption_report(
    start_date: date,
    end_date: date,
    flat_id: Optional[int] = None,
    block_id: Optional[int] = None,
    data_filter: str = "all",
) -> dict:
    """
    Build daily, weekly, and monthly consumption summaries with completeness %.
    Missing days are treated as missing, never zero.
    """
    q = (
        db.session.query(Reading, Flat, Block)
        .join(Flat, Reading.flat_id == Flat.id)
        .join(Block, Flat.block_id == Block.id)
        .filter(Reading.reading_date >= start_date, Reading.reading_date <= end_date)
    )
    if flat_id is not None:
        q = q.filter(Reading.flat_id == flat_id)
    if block_id is not None:
        q = q.filter(Flat.block_id == block_id)
    if data_filter == "measured":
        q = q.filter(Reading.is_sample.is_(False))
    elif data_filter == "sample":
        q = q.filter(Reading.is_sample.is_(True))

    flat_rows = q.order_by(Reading.reading_date.asc(), Block.name.asc(), Flat.flat_number.asc()).all()

    # Common area readings (only included for building/block-wide admin views, not single-flat resident view)
    ca_rows: List[CommonAreaReading] = []
    if flat_id is None:
        ca_q = CommonAreaReading.query.filter(
            CommonAreaReading.reading_date >= start_date,
            CommonAreaReading.reading_date <= end_date,
        )
        if block_id is not None:
            ca_q = ca_q.filter(CommonAreaReading.block_id == block_id)
        if data_filter == "measured":
            ca_q = ca_q.filter(CommonAreaReading.is_sample.is_(False))
        elif data_filter == "sample":
            ca_q = ca_q.filter(CommonAreaReading.is_sample.is_(True))
        ca_rows = ca_q.order_by(CommonAreaReading.reading_date.asc()).all()

    # Expected flat count for completeness calculation
    if flat_id is not None:
        expected_flats = 1
    elif block_id is not None:
        expected_flats = Flat.query.filter_by(block_id=block_id, is_active=True).count() or 1
    else:
        expected_flats = Flat.query.filter_by(is_active=True).count() or 1

    daily_flat_sum: Dict[date, float] = defaultdict(float)
    daily_flat_count: Dict[date, int] = defaultdict(int)
    daily_sample_count: Dict[date, int] = defaultdict(int)
    daily_ca_sum: Dict[date, float] = defaultdict(float)

    for r, _, _ in flat_rows:
        daily_flat_sum[r.reading_date] += float(r.consumption_litres)
        daily_flat_count[r.reading_date] += 1
        if r.is_sample:
            daily_sample_count[r.reading_date] += 1

    for ca in ca_rows:
        daily_ca_sum[ca.reading_date] += float(ca.consumption_litres)

    all_dates = sorted(set(daily_flat_sum.keys()) | set(daily_ca_sum.keys()))
    daily_summary = []
    weekly_agg: Dict[str, dict] = {}
    monthly_agg: Dict[str, dict] = {}

    for d in all_dates:
        f_sum = daily_flat_sum[d]
        c_sum = daily_ca_sum[d]
        tot = f_sum + c_sum
        rec_cnt = daily_flat_count[d]
        comp_pct = min(100.0, round((rec_cnt / expected_flats) * 100.0, 1))
        has_sample = daily_sample_count[d] > 0
        daily_summary.append(
            {
                "date": d.isoformat(),
                "flat_litres": round(f_sum, 1),
                "common_area_litres": round(c_sum, 1),
                "total_litres": round(tot, 1),
                "recorded_flats": rec_cnt,
                "expected_flats": expected_flats,
                "completeness_pct": comp_pct,
                "data_tag": "Sample" if has_sample and daily_sample_count[d] == rec_cnt else (
                    "Mixed" if has_sample else "Measured"
                ),
            }
        )

        # ISO week bucket
        iso_year, iso_week, _ = d.isocalendar()
        w_key = f"{iso_year}-W{iso_week:02d}"
        if w_key not in weekly_agg:
            weekly_agg[w_key] = {
                "period": w_key,
                "flat_litres": 0.0,
                "common_area_litres": 0.0,
                "total_litres": 0.0,
                "recorded_flat_days": 0,
                "dates": set(),
                "has_sample": False,
            }
        weekly_agg[w_key]["flat_litres"] += f_sum
        weekly_agg[w_key]["common_area_litres"] += c_sum
        weekly_agg[w_key]["total_litres"] += tot
        weekly_agg[w_key]["recorded_flat_days"] += rec_cnt
        weekly_agg[w_key]["dates"].add(d)
        if has_sample:
            weekly_agg[w_key]["has_sample"] = True

        # Month bucket
        m_key = d.strftime("%Y-%m")
        if m_key not in monthly_agg:
            monthly_agg[m_key] = {
                "period": m_key,
                "flat_litres": 0.0,
                "common_area_litres": 0.0,
                "total_litres": 0.0,
                "recorded_flat_days": 0,
                "dates": set(),
                "has_sample": False,
            }
        monthly_agg[m_key]["flat_litres"] += f_sum
        monthly_agg[m_key]["common_area_litres"] += c_sum
        monthly_agg[m_key]["total_litres"] += tot
        monthly_agg[m_key]["recorded_flat_days"] += rec_cnt
        monthly_agg[m_key]["dates"].add(d)
        if has_sample:
            monthly_agg[m_key]["has_sample"] = True

    weekly_summary = []
    for k in sorted(weekly_agg.keys()):
        w = weekly_agg[k]
        exp_days = 7 * expected_flats
        weekly_summary.append(
            {
                "period": w["period"],
                "flat_litres": round(w["flat_litres"], 1),
                "common_area_litres": round(w["common_area_litres"], 1),
                "total_litres": round(w["total_litres"], 1),
                "recorded_flat_days": w["recorded_flat_days"],
                "completeness_pct": min(100.0, round((w["recorded_flat_days"] / exp_days) * 100.0, 1)),
                "data_tag": "Includes Sample" if w["has_sample"] else "Measured",
            }
        )

    monthly_summary = []
    for k in sorted(monthly_agg.keys()):
        m = monthly_agg[k]
        y, mo = map(int, k.split("-"))
        if mo == 12:
            days_in_m = (date(y + 1, 1, 1) - date(y, mo, 1)).days
        else:
            days_in_m = (date(y, mo + 1, 1) - date(y, mo, 1)).days
        exp_days = days_in_m * expected_flats
        monthly_summary.append(
            {
                "period": m["period"],
                "flat_litres": round(m["flat_litres"], 1),
                "common_area_litres": round(m["common_area_litres"], 1),
                "total_litres": round(m["total_litres"], 1),
                "recorded_flat_days": m["recorded_flat_days"],
                "completeness_pct": min(100.0, round((m["recorded_flat_days"] / exp_days) * 100.0, 1)),
                "data_tag": "Includes Sample" if m["has_sample"] else "Measured",
            }
        )

    detail_rows = [
        {
            "date": r.reading_date.isoformat(),
            "flat": f"{b.name}-{f.flat_number}",
            "consumption_litres": round(float(r.consumption_litres), 1),
            "data_tag": "Sample" if r.is_sample else "Measured",
            "fault_excluded": "Yes" if r.is_fault_excluded else "No",
        }
        for r, f, b in flat_rows
    ]

    return {
        "daily": daily_summary,
        "weekly": weekly_summary,
        "monthly": monthly_summary,
        "details": detail_rows,
    }


def build_comparison_report(
    start_date: date,
    end_date: date,
    flat_id: Optional[int] = None,
    block_id: Optional[int] = None,
    data_filter: str = "all",
) -> dict:
    """Block-wise and flat-wise comparison. Resident scope returns only own flat + anonymous block average."""
    total_days = max(1, (end_date - start_date).days + 1)

    flat_q = Flat.query.join(Block).filter(Flat.is_active.is_(True))
    if flat_id is not None:
        flat_q = flat_q.filter(Flat.id == flat_id)
    if block_id is not None:
        flat_q = flat_q.filter(Flat.block_id == block_id)
    flats = flat_q.order_by(Block.name.asc(), Flat.flat_number.asc()).all()

    flat_rows = []
    block_totals: Dict[str, dict] = {}

    for fl in flats:
        rq = Reading.query.filter(
            Reading.flat_id == fl.id,
            Reading.reading_date >= start_date,
            Reading.reading_date <= end_date,
        )
        if data_filter == "measured":
            rq = rq.filter(Reading.is_sample.is_(False))
        elif data_filter == "sample":
            rq = rq.filter(Reading.is_sample.is_(True))
        recs = rq.all()
        tot = sum(float(r.consumption_litres) for r in recs)
        cnt = len(recs)
        avg_day = (tot / cnt) if cnt > 0 else 0.0
        per_occ = (tot / fl.occupants) if (fl.occupants > 0 and cnt > 0) else 0.0
        per_occ_day = (avg_day / fl.occupants) if (fl.occupants > 0 and cnt > 0) else 0.0
        has_sample = any(r.is_sample for r in recs)
        comp_pct = min(100.0, round((cnt / total_days) * 100.0, 1))

        flat_rows.append(
            {
                "flat": fl.label,
                "block": fl.block.name,
                "occupants": fl.occupants,
                "bedrooms": fl.bedrooms,
                "recorded_days": cnt,
                "completeness_pct": comp_pct,
                "total_litres": round(tot, 1),
                "avg_daily_litres": round(avg_day, 1),
                "litres_per_occupant": round(per_occ, 1),
                "litres_per_occupant_day": round(per_occ_day, 1),
                "data_tag": "Sample" if has_sample else "Measured",
            }
        )

        b_name = fl.block.name
        if b_name not in block_totals:
            block_totals[b_name] = {"block": b_name, "flats": 0, "occupants": 0, "total_litres": 0.0, "recorded_days": 0}
        block_totals[b_name]["flats"] += 1
        block_totals[b_name]["occupants"] += fl.occupants
        block_totals[b_name]["total_litres"] += tot
        block_totals[b_name]["recorded_days"] += cnt

    block_rows = []
    # If resident scope, compute anonymous block average across all flats in resident's block
    if flat_id is not None and flats:
        res_block = flats[0].block
        blk_q = (
            db.session.query(
                func.sum(Reading.consumption_litres),
                func.count(Reading.id),
            )
            .join(Flat, Reading.flat_id == Flat.id)
            .filter(
                Flat.block_id == res_block.id,
                Reading.reading_date >= start_date,
                Reading.reading_date <= end_date,
            )
        )
        if data_filter == "measured":
            blk_q = blk_q.filter(Reading.is_sample.is_(False))
        elif data_filter == "sample":
            blk_q = blk_q.filter(Reading.is_sample.is_(True))
        b_sum, b_cnt = blk_q.first()
        b_sum = float(b_sum or 0.0)
        b_cnt = int(b_cnt or 0)
        block_rows.append(
            {
                "block": f"{res_block.name} (Anonymous Avg)",
                "flats": Flat.query.filter_by(block_id=res_block.id, is_active=True).count(),
                "total_litres": round(b_sum, 1),
                "avg_daily_per_flat": round(b_sum / b_cnt, 1) if b_cnt > 0 else 0.0,
            }
        )
    else:
        for b_name in sorted(block_totals.keys()):
            bt = block_totals[b_name]
            block_rows.append(
                {
                    "block": b_name,
                    "flats": bt["flats"],
                    "total_litres": round(bt["total_litres"], 1),
                    "avg_daily_per_flat": round(bt["total_litres"] / bt["recorded_days"], 1)
                    if bt["recorded_days"] > 0
                    else 0.0,
                }
            )

    return {"flat_rows": flat_rows, "block_rows": block_rows}


def build_accuracy_report(
    start_date: date,
    end_date: date,
    flat_id: Optional[int] = None,
    data_filter: str = "all",
) -> dict:
    """Actual vs predicted consumption + saved ModelRun accuracy metrics."""
    latest_run = ModelRun.query.order_by(ModelRun.run_at.desc(), ModelRun.id.desc()).first()

    rq = (
        db.session.query(Reading, Flat, Block)
        .join(Flat, Reading.flat_id == Flat.id)
        .join(Block, Flat.block_id == Block.id)
        .filter(Reading.reading_date >= start_date, Reading.reading_date <= end_date)
    )
    if flat_id is not None:
        rq = rq.filter(Reading.flat_id == flat_id)
    if data_filter == "measured":
        rq = rq.filter(Reading.is_sample.is_(False))
    elif data_filter == "sample":
        rq = rq.filter(Reading.is_sample.is_(True))

    rows = rq.order_by(Reading.reading_date.desc(), Block.name.asc(), Flat.flat_number.asc()).limit(250).all()

    comparison_rows = []
    for r, fl, blk in rows:
        pred, method = predict_single_day_prior(fl, r.reading_date)
        actual = float(r.consumption_litres)
        err = round(actual - pred, 1) if pred is not None else None
        comparison_rows.append(
            {
                "date": r.reading_date.isoformat(),
                "flat": f"{blk.name}-{fl.flat_number}",
                "actual_litres": round(actual, 1),
                "predicted_litres": round(pred, 1) if pred is not None else None,
                "error_litres": err,
                "method": method,
                "data_tag": "Sample" if r.is_sample else "Measured",
            }
        )

    return {
        "latest_run": latest_run,
        "rows": comparison_rows,
    }


def build_alerts_tank_report(
    start_date: date,
    end_date: date,
    flat_id: Optional[int] = None,
) -> dict:
    aq = Alert.query.filter(Alert.alert_date >= start_date, Alert.alert_date <= end_date)
    if flat_id is not None:
        aq = aq.filter(Alert.flat_id == flat_id)
    alerts = aq.order_by(Alert.alert_date.desc(), Alert.id.desc()).all()

    alert_rows = [
        {
            "date": a.alert_date.isoformat(),
            "flat": a.flat.label,
            "actual_litres": round(float(a.actual_litres), 1),
            "predicted_litres": round(float(a.predicted_litres), 1),
            "excess_litres": round(float(a.excess_litres), 1),
            "excess_pct": round(float(a.excess_pct), 1),
            "status": a.status,
            "data_tag": "Sample" if a.is_sample else "Measured",
        }
        for a in alerts
    ]
    tank_plan = get_tank_plan(horizon_days=7)
    return {"alerts": alert_rows, "tank_plan": tank_plan}


def export_rows_to_csv(headers: List[str], rows: List[List[object]]) -> bytes:
    """Export tabular rows using Python's built-in csv module."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return buf.getvalue().encode("utf-8-sig")


def export_report_to_pdf(
    title: str,
    subtitle: str,
    sections: List[Tuple[str, List[str], List[List[object]]]],
) -> bytes:
    """Generate a formatted blue-and-white ReportLab PDF document."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=1.5 * cm,
        rightMargin=1.5 * cm,
        topMargin=1.5 * cm,
        bottomMargin=1.5 * cm,
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "AquaTitle",
        parent=styles["Heading1"],
        textColor=colors.HexColor("#0B4F8A"),
        fontSize=16,
        spaceAfter=4,
    )
    sub_style = ParagraphStyle(
        "AquaSub",
        parent=styles["Normal"],
        textColor=colors.HexColor("#4A6B82"),
        fontSize=9.5,
        spaceAfter=12,
    )
    sec_style = ParagraphStyle(
        "AquaSection",
        parent=styles["Heading2"],
        textColor=colors.HexColor("#0F6CBD"),
        fontSize=12,
        spaceBefore=10,
        spaceAfter=6,
    )

    elements = [
        Paragraph(f"AquaPredict — {title}", title_style),
        Paragraph(subtitle, sub_style),
    ]

    for sec_title, headers, rows in sections:
        elements.append(Paragraph(sec_title, sec_style))
        if not rows:
            elements.append(Paragraph("No records found for the selected filters.", styles["Normal"]))
            elements.append(Spacer(1, 8))
            continue

        table_data = [headers] + [[str(cell if cell is not None else "-") for cell in r] for r in rows[:150]]
        table = Table(table_data, repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F6CBD")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                    ("FONTSIZE", (0, 0), (-1, -1), 8),
                    ("ALIGN", (0, 0), (-1, -1), "LEFT"),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBE0F5")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F8FD")]),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        elements.append(table)
        elements.append(Spacer(1, 12))

    doc.build(elements)
    return buf.getvalue()
