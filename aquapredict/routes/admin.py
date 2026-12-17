import csv
from datetime import date, datetime, timedelta
import io
from typing import Optional

from flask import (
    Blueprint,
    Response,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user

from aquapredict.auth import admin_required
from aquapredict.extensions import db
from aquapredict.ml.forecaster import train_model_and_generate_forecasts
from aquapredict.ml.pipeline import explain_r2
from aquapredict.models import (
    Alert,
    Block,
    CommonAreaReading,
    Flat,
    Forecast,
    ModelRun,
    Reading,
    ReadingAuditLog,
    TankLevel,
    User,
    WaterInflow,
)
from aquapredict.services.alerts import (
    VALID_ALERT_STATUSES,
    evaluate_reading_for_alert,
    get_alert_settings,
    update_alert_status,
)
from aquapredict.services.monitoring import get_admin_dashboard_summary
from aquapredict.services.reports import (
    build_accuracy_report,
    build_alerts_tank_report,
    build_comparison_report,
    build_consumption_report,
    export_report_to_pdf,
    export_rows_to_csv,
)
from aquapredict.services.tank import (
    get_or_create_default_tank,
    get_tank_plan,
    record_tank_level,
)
from aquapredict.services.tips import get_building_conservation_tips

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def _parse_date(val: Optional[str], default: Optional[date] = None) -> Optional[date]:
    if not val:
        return default
    return datetime.strptime(val.strip(), "%Y-%m-%d").date()


def _log_reading_change(
    reading_type: str,
    record_id: Optional[int],
    flat_id: Optional[int],
    target_label: str,
    reading_date: date,
    action: str,
    old_value: Optional[float],
    new_value: Optional[float],
    reason: Optional[str] = None,
) -> None:
    log = ReadingAuditLog(
        reading_type=reading_type,
        record_id=record_id,
        flat_id=flat_id,
        target_label=target_label,
        reading_date=reading_date,
        action=action,
        old_value=old_value,
        new_value=new_value,
        changed_by_id=current_user.id,
        changed_by_username=current_user.username,
        reason=reason,
    )
    db.session.add(log)


@admin_bp.route("/dashboard")
@admin_required
def dashboard():
    summary = get_admin_dashboard_summary()
    tips = get_building_conservation_tips(tank_plan=summary["tank_plan"])
    return render_template("admin/dashboard.html", summary=summary, tips=tips)


@admin_bp.route("/properties", methods=["GET", "POST"])
@admin_required
def properties():
    if request.method == "POST":
        action = request.form.get("action")

        if action == "add_block":
            name = (request.form.get("name") or "").strip()
            desc = (request.form.get("description") or "").strip()
            if not name:
                flash("Block name is required.", "danger")
            elif Block.query.filter_by(name=name).first():
                flash(f"Block '{name}' already exists.", "danger")
            else:
                db.session.add(Block(name=name, description=desc or None))
                db.session.commit()
                flash(f"Block '{name}' created.", "success")

        elif action == "add_flat":
            block_id = request.form.get("block_id", type=int)
            flat_number = (request.form.get("flat_number") or "").strip()
            floor = request.form.get("floor", type=int, default=1)
            occupants = request.form.get("occupants", type=int, default=2)
            bedrooms = request.form.get("bedrooms", type=int, default=2)

            if not block_id or not flat_number:
                flash("Block and flat number are required.", "danger")
            elif occupants < 0 or bedrooms < 0:
                flash("Occupants and bedrooms must be non-negative.", "danger")
            elif Flat.query.filter_by(block_id=block_id, flat_number=flat_number).first():
                flash(f"Flat {flat_number} already exists in this block.", "danger")
            else:
                db.session.add(
                    Flat(
                        block_id=block_id,
                        flat_number=flat_number,
                        floor=floor,
                        occupants=occupants,
                        bedrooms=bedrooms,
                    )
                )
                db.session.commit()
                flash(f"Flat '{flat_number}' added.", "success")

        elif action == "update_flat":
            flat_id = request.form.get("flat_id", type=int)
            flat = Flat.query.get_or_404(flat_id)
            occupants = request.form.get("occupants", type=int)
            bedrooms = request.form.get("bedrooms", type=int)
            if occupants is None or bedrooms is None or occupants < 0 or bedrooms < 0:
                flash("Occupants and bedrooms must be zero or positive.", "danger")
            else:
                flat.occupants = occupants
                flat.bedrooms = bedrooms
                flat.is_active = request.form.get("is_active") == "on"
                db.session.commit()
                flash(f"Updated Flat {flat.label}.", "success")

        elif action == "add_resident":
            username = (request.form.get("username") or "").strip()
            email = (request.form.get("email") or "").strip()
            full_name = (request.form.get("full_name") or "").strip()
            password = request.form.get("password") or ""
            flat_id = request.form.get("flat_id", type=int)

            if not username or not email or not full_name or len(password) < 6 or not flat_id:
                flash("All resident fields are required (password min 6 chars).", "danger")
            elif User.query.filter((User.username == username) | (User.email == email)).first():
                flash("Username or email already exists.", "danger")
            else:
                user = User(
                    username=username,
                    email=email,
                    full_name=full_name,
                    role="resident",
                    flat_id=flat_id,
                )
                user.set_password(password)
                db.session.add(user)
                db.session.commit()
                flash(f"Resident '{username}' created and assigned.", "success")

        return redirect(url_for("admin.properties"))

    blocks = Block.query.order_by(Block.name.asc()).all()
    flats = Flat.query.join(Block).order_by(Block.name.asc(), Flat.flat_number.asc()).all()
    residents = User.query.filter_by(role="resident").order_by(User.username.asc()).all()
    return render_template("admin/properties.html", blocks=blocks, flats=flats, residents=residents)


@admin_bp.route("/readings", methods=["GET", "POST"])
@admin_required
def readings():
    if request.method == "POST":
        action = request.form.get("action")

        if action == "add_reading":
            flat_id = request.form.get("flat_id", type=int)
            date_str = request.form.get("reading_date")
            litres = request.form.get("consumption_litres", type=float)
            notes = (request.form.get("notes") or "").strip()

            flat = Flat.query.get(flat_id) if flat_id else None
            try:
                r_date = _parse_date(date_str)
            except ValueError:
                r_date = None

            if not flat or not r_date or litres is None:
                flash("Flat, valid date, and consumption litres are required.", "danger")
            elif litres < 0:
                flash("Consumption cannot be negative.", "danger")
            elif Reading.query.filter_by(flat_id=flat.id, reading_date=r_date).first():
                flash(f"Duplicate entry rejected: Flat {flat.label} already has a reading for {r_date}.", "danger")
            else:
                reading = Reading(
                    flat_id=flat.id,
                    reading_date=r_date,
                    consumption_litres=round(litres, 2),
                    is_sample=False,
                    notes=notes or None,
                    created_by_id=current_user.id,
                    updated_by_id=current_user.id,
                )
                db.session.add(reading)
                db.session.flush()
                _log_reading_change(
                    reading_type="flat",
                    record_id=reading.id,
                    flat_id=flat.id,
                    target_label=flat.label,
                    reading_date=r_date,
                    action="create",
                    old_value=None,
                    new_value=reading.consumption_litres,
                    reason="Manual entry",
                )
                alert = evaluate_reading_for_alert(reading)
                db.session.commit()
                if alert:
                    flash(
                        f"Reading saved for {flat.label} ({r_date}). Unusual consumption alert raised!",
                        "warning",
                    )
                else:
                    flash(f"Reading saved for {flat.label} ({r_date}).", "success")

        elif action == "edit_reading":
            reading_id = request.form.get("reading_id", type=int)
            new_litres = request.form.get("consumption_litres", type=float)
            reason = (request.form.get("reason") or "").strip() or "Admin correction"
            is_fault = request.form.get("is_fault_excluded") == "on"
            reading = Reading.query.get_or_404(reading_id)

            if new_litres is None or new_litres < 0:
                flash("Consumption must be zero or positive.", "danger")
            else:
                old_val = float(reading.consumption_litres)
                reading.consumption_litres = round(new_litres, 2)
                reading.is_fault_excluded = is_fault
                reading.updated_by_id = current_user.id
                _log_reading_change(
                    reading_type="flat",
                    record_id=reading.id,
                    flat_id=reading.flat_id,
                    target_label=reading.flat.label,
                    reading_date=reading.reading_date,
                    action="update",
                    old_value=old_val,
                    new_value=reading.consumption_litres,
                    reason=reason,
                )
                evaluate_reading_for_alert(reading)
                db.session.commit()
                flash(f"Updated reading for {reading.flat.label} on {reading.reading_date} (audit logged).", "success")

        elif action == "delete_reading":
            reading_id = request.form.get("reading_id", type=int)
            reason = (request.form.get("reason") or "").strip() or "Deleted by admin"
            reading = Reading.query.get_or_404(reading_id)
            _log_reading_change(
                reading_type="flat",
                record_id=reading.id,
                flat_id=reading.flat_id,
                target_label=reading.flat.label,
                reading_date=reading.reading_date,
                action="delete",
                old_value=float(reading.consumption_litres),
                new_value=None,
                reason=reason,
            )
            db.session.delete(reading)
            db.session.commit()
            flash("Reading deleted and logged in audit trail.", "info")

        elif action == "add_common_area":
            block_id = request.form.get("block_id", type=int) or None
            category = (request.form.get("category") or "").strip().lower()
            date_str = request.form.get("reading_date")
            litres = request.form.get("consumption_litres", type=float)
            notes = (request.form.get("notes") or "").strip()

            try:
                r_date = _parse_date(date_str)
            except ValueError:
                r_date = None

            if category not in ("garden", "cleaning", "pool", "other") or not r_date or litres is None:
                flash("Valid category, date, and consumption are required.", "danger")
            elif litres < 0:
                flash("Common-area consumption cannot be negative.", "danger")
            elif CommonAreaReading.query.filter_by(
                block_id=block_id, category=category, reading_date=r_date
            ).first():
                flash(f"Duplicate common-area reading for {category} on {r_date}.", "danger")
            else:
                ca = CommonAreaReading(
                    block_id=block_id,
                    category=category,
                    reading_date=r_date,
                    consumption_litres=round(litres, 2),
                    is_sample=False,
                    notes=notes or None,
                    created_by_id=current_user.id,
                    updated_by_id=current_user.id,
                )
                db.session.add(ca)
                db.session.flush()
                _log_reading_change(
                    reading_type="common_area",
                    record_id=ca.id,
                    flat_id=None,
                    target_label=f"Common:{category}",
                    reading_date=r_date,
                    action="create",
                    old_value=None,
                    new_value=ca.consumption_litres,
                    reason="Common area manual entry",
                )
                db.session.commit()
                flash(f"Common-area reading ({category}) saved.", "success")

        elif action == "delete_common_area":
            ca_id = request.form.get("ca_id", type=int)
            ca = CommonAreaReading.query.get_or_404(ca_id)
            _log_reading_change(
                reading_type="common_area",
                record_id=ca.id,
                flat_id=None,
                target_label=f"Common:{ca.category}",
                reading_date=ca.reading_date,
                action="delete",
                old_value=float(ca.consumption_litres),
                new_value=None,
                reason="Deleted common-area reading",
            )
            db.session.delete(ca)
            db.session.commit()
            flash("Common-area reading deleted and logged.", "info")

        elif action == "import_csv":
            file = request.files.get("csv_file")
            if not file or not file.filename:
                flash("Please select a CSV file to upload.", "danger")
            else:
                raw_text = file.read().decode("utf-8-sig", errors="replace")
                reader = csv.DictReader(io.StringIO(raw_text))
                flats_by_label = {f.label.upper(): f for f in Flat.query.join(Block).all()}
                flats_by_id = {str(f.id): f for f in flats_by_label.values()}

                imported = 0
                alerts_raised = 0
                errors = []

                for row_idx, row in enumerate(reader, start=2):
                    norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
                    flat_key = norm.get("flat") or norm.get("flat_label") or norm.get("flat_id") or ""
                    date_val = norm.get("date") or norm.get("reading_date") or ""
                    litres_val = norm.get("consumption_litres") or norm.get("litres") or ""
                    notes_val = norm.get("notes") or ""

                    flat = flats_by_label.get(flat_key.upper()) or flats_by_id.get(flat_key)
                    if not flat:
                        errors.append(f"Row {row_idx}: unknown flat '{flat_key}'")
                        continue
                    try:
                        r_date = _parse_date(date_val)
                    except ValueError:
                        errors.append(f"Row {row_idx}: invalid date '{date_val}'")
                        continue
                    try:
                        litres = float(litres_val)
                    except ValueError:
                        errors.append(f"Row {row_idx}: invalid litres '{litres_val}'")
                        continue
                    if litres < 0:
                        errors.append(f"Row {row_idx}: negative value ({litres}) rejected")
                        continue
                    if Reading.query.filter_by(flat_id=flat.id, reading_date=r_date).first():
                        errors.append(f"Row {row_idx}: duplicate flat-date ({flat.label}, {r_date}) rejected")
                        continue

                    r = Reading(
                        flat_id=flat.id,
                        reading_date=r_date,
                        consumption_litres=round(litres, 2),
                        is_sample=False,
                        notes=notes_val or "CSV import",
                        created_by_id=current_user.id,
                        updated_by_id=current_user.id,
                    )
                    db.session.add(r)
                    db.session.flush()
                    _log_reading_change(
                        reading_type="flat",
                        record_id=r.id,
                        flat_id=flat.id,
                        target_label=flat.label,
                        reading_date=r_date,
                        action="create",
                        old_value=None,
                        new_value=r.consumption_litres,
                        reason="CSV import",
                    )
                    if evaluate_reading_for_alert(r):
                        alerts_raised += 1
                    imported += 1

                db.session.commit()
                msg = f"Imported {imported} reading(s)"
                if alerts_raised:
                    msg += f" ({alerts_raised} unusual consumption alert(s) raised)"
                if errors:
                    msg += f". Skipped {len(errors)} invalid row(s): " + "; ".join(errors[:5])
                flash(msg, "warning" if errors else "success")

        return redirect(url_for("admin.readings"))

    flats = Flat.query.join(Block).order_by(Block.name.asc(), Flat.flat_number.asc()).all()
    blocks = Block.query.order_by(Block.name.asc()).all()
    flat_readings = (
        Reading.query.join(Flat)
        .join(Block)
        .order_by(Reading.reading_date.desc(), Block.name.asc(), Flat.flat_number.asc())
        .limit(250)
        .all()
    )
    common_readings = (
        CommonAreaReading.query.order_by(CommonAreaReading.reading_date.desc())
        .limit(100)
        .all()
    )
    audit_logs = (
        ReadingAuditLog.query.order_by(ReadingAuditLog.changed_at.desc(), ReadingAuditLog.id.desc())
        .limit(100)
        .all()
    )
    return render_template(
        "admin/readings.html",
        flats=flats,
        blocks=blocks,
        flat_readings=flat_readings,
        common_readings=common_readings,
        audit_logs=audit_logs,
        today=date.today().isoformat(),
    )


@admin_bp.route("/forecasting", methods=["GET", "POST"])
@admin_required
def forecasting():
    if request.method == "POST":
        data_mode = request.form.get("data_mode", "measured_only")
        try:
            run = train_model_and_generate_forecasts(
                data_mode=data_mode,
                trained_by_id=current_user.id,
            )
            flash(
                f"Model trained ({run.data_mode}): Test MAE {run.mae_next_day:.1f} L, "
                f"RMSE {run.rmse_next_day:.1f} L, R² {run.r2_next_day:.3f}.",
                "success",
            )
        except ValueError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin.forecasting"))

    measured_days = (
        db.session.query(db.func.count(db.distinct(Reading.reading_date)))
        .filter(Reading.is_sample.is_(False), Reading.is_fault_excluded.is_(False))
        .scalar()
        or 0
    )
    sample_days = (
        db.session.query(db.func.count(db.distinct(Reading.reading_date)))
        .filter(Reading.is_sample.is_(True), Reading.is_fault_excluded.is_(False))
        .scalar()
        or 0
    )

    runs = ModelRun.query.order_by(ModelRun.run_at.desc(), ModelRun.id.desc()).limit(15).all()
    latest_run = runs[0] if runs else None
    r2_explanation = explain_r2(latest_run.r2_next_day) if latest_run else ""

    building_forecasts = []
    flat_forecasts_summary = []
    if latest_run:
        building_forecasts = (
            Forecast.query.filter_by(model_run_id=latest_run.id, target_type="building")
            .order_by(Forecast.horizon_day.asc())
            .all()
        )
        common_by_day = {
            f.horizon_day: f.predicted_litres
            for f in Forecast.query.filter_by(model_run_id=latest_run.id, target_type="common_area").all()
        }
        for bf in building_forecasts:
            bf.common_area_litres = common_by_day.get(bf.horizon_day, 0.0)

        flat_rows = (
            db.session.query(
                Flat,
                Block,
                db.func.sum(
                    db.case((Forecast.horizon_day <= 7, Forecast.predicted_litres), else_=0.0)
                ).label("next_7"),
                db.func.sum(Forecast.predicted_litres).label("next_30"),
                db.func.max(db.cast(Forecast.is_estimate, db.Integer)).label("is_est"),
                db.func.max(Forecast.method_note).label("method_note"),
            )
            .join(Block, Flat.block_id == Block.id)
            .join(Forecast, Forecast.flat_id == Flat.id)
            .filter(Forecast.model_run_id == latest_run.id, Forecast.target_type == "flat")
            .group_by(Flat.id, Block.id)
            .order_by(Block.name.asc(), Flat.flat_number.asc())
            .all()
        )
        for fl, blk, n7, n30, is_est, m_note in flat_rows:
            flat_forecasts_summary.append(
                {
                    "flat": f"{blk.name}-{fl.flat_number}",
                    "occupants": fl.occupants,
                    "next_7": round(float(n7 or 0.0), 1),
                    "next_30": round(float(n30 or 0.0), 1),
                    "is_estimate": bool(is_est),
                    "method_note": m_note,
                }
            )

    return render_template(
        "admin/forecasting.html",
        measured_days=measured_days,
        sample_days=sample_days,
        runs=runs,
        latest_run=latest_run,
        r2_explanation=r2_explanation,
        building_forecasts=building_forecasts,
        flat_forecasts_summary=flat_forecasts_summary,
    )


@admin_bp.route("/alerts", methods=["GET", "POST"])
@admin_required
def alerts():
    settings = get_alert_settings()

    if request.method == "POST":
        action = request.form.get("action")
        if action == "update_thresholds":
            pct = request.form.get("pct_threshold", type=float)
            litres = request.form.get("litres_threshold", type=float)
            if pct is None or litres is None or pct < 0 or litres < 0:
                flash("Thresholds must be non-negative numbers.", "danger")
            else:
                settings.pct_threshold = round(pct, 2)
                settings.litres_threshold = round(litres, 2)
                settings.updated_by_id = current_user.id
                db.session.commit()
                flash("Alert thresholds updated.", "success")

        elif action == "update_status":
            alert_id = request.form.get("alert_id", type=int)
            new_status = request.form.get("status", "")
            notes = request.form.get("resolution_notes")
            exclude_flag = request.form.get("exclude_from_training") == "on"
            alert = Alert.query.get_or_404(alert_id)
            if new_status not in VALID_ALERT_STATUSES:
                flash("Invalid alert status.", "danger")
            else:
                update_alert_status(
                    alert=alert,
                    new_status=new_status,
                    reviewer=current_user,
                    notes=notes,
                    exclude_from_training=exclude_flag if new_status == "resolved" else None,
                )
                flash(f"Alert #{alert.id} updated to '{new_status}'.", "success")

        return redirect(url_for("admin.alerts"))

    status_filter = request.args.get("status", "all")
    q = Alert.query.join(Flat).join(Block)
    if status_filter != "all" and status_filter in VALID_ALERT_STATUSES:
        q = q.filter(Alert.status == status_filter)
    alert_list = q.order_by(Alert.alert_date.desc(), Alert.id.desc()).limit(200).all()

    return render_template(
        "admin/alerts.html",
        settings=settings,
        alerts=alert_list,
        status_filter=status_filter,
        valid_statuses=VALID_ALERT_STATUSES,
    )


@admin_bp.route("/tank", methods=["GET", "POST"])
@admin_required
def tank():
    tank_obj = get_or_create_default_tank()

    if request.method == "POST":
        action = request.form.get("action")
        if action == "update_settings":
            tank_name = (request.form.get("tank_name") or "").strip() or tank_obj.tank_name
            cap = request.form.get("capacity_litres", type=float)
            res = request.form.get("min_reserve_litres", type=float)
            t_size = request.form.get("tanker_size_litres", type=float)
            if not cap or cap <= 0 or res is None or res < 0 or res >= cap or not t_size or t_size <= 0:
                flash("Capacity > 0, 0 <= Reserve < Capacity, and Tanker size > 0 are required.", "danger")
            else:
                tank_obj.tank_name = tank_name
                tank_obj.capacity_litres = round(cap, 2)
                tank_obj.min_reserve_litres = round(res, 2)
                tank_obj.tanker_size_litres = round(t_size, 2)
                tank_obj.updated_by_id = current_user.id
                db.session.commit()
                flash("Tank settings updated.", "success")

        elif action == "record_level":
            lvl = request.form.get("level_litres", type=float)
            notes = request.form.get("notes")
            if lvl is None:
                flash("Tank level is required.", "danger")
            else:
                try:
                    record_tank_level(tank_obj, lvl, user=current_user, notes=notes)
                    flash(f"Tank level updated to {lvl:,.1f} L.", "success")
                except ValueError as exc:
                    flash(str(exc), "danger")

        elif action == "update_inflow":
            source_type = request.form.get("source_type", "municipal")
            expected_daily = request.form.get("expected_daily_litres", type=float)
            notes = (request.form.get("notes") or "").strip()
            if source_type not in ("municipal", "borewell") or expected_daily is None or expected_daily < 0:
                flash("Valid source (municipal/borewell) and non-negative daily inflow required.", "danger")
            else:
                inflow = WaterInflow.query.filter_by(
                    tank_id=tank_obj.id, source_type=source_type, status="expected"
                ).first()
                if inflow:
                    inflow.expected_daily_litres = round(expected_daily, 2)
                    inflow.notes = notes or inflow.notes
                else:
                    db.session.add(
                        WaterInflow(
                            tank_id=tank_obj.id,
                            source_type=source_type,
                            expected_daily_litres=round(expected_daily, 2),
                            status="expected",
                            notes=notes or None,
                            created_by_id=current_user.id,
                        )
                    )
                db.session.commit()
                flash(f"Updated expected {source_type} inflow to {expected_daily:,.1f} L/day.", "success")

        return redirect(url_for("admin.tank"))

    horizon = request.args.get("horizon", type=int, default=7)
    if horizon not in (7, 30):
        horizon = 7
    plan = get_tank_plan(horizon_days=horizon)
    level_history = (
        TankLevel.query.filter_by(tank_id=tank_obj.id)
        .order_by(TankLevel.recorded_at.desc())
        .limit(20)
        .all()
    )
    inflows = WaterInflow.query.filter_by(tank_id=tank_obj.id, status="expected").all()
    return render_template(
        "admin/tank.html",
        plan=plan,
        level_history=level_history,
        inflows=inflows,
        horizon=horizon,
    )


@admin_bp.route("/reports")
@admin_required
def reports():
    max_d = db.session.query(db.func.max(Reading.reading_date)).scalar() or date.today()
    default_start = max_d - timedelta(days=29)
    start_date = _parse_date(request.args.get("start_date"), default_start)
    end_date = _parse_date(request.args.get("end_date"), max_d)
    report_type = request.args.get("report_type", "consumption")
    data_filter = request.args.get("data_filter", "all")
    block_id = request.args.get("block_id", type=int)
    flat_id = request.args.get("flat_id", type=int)

    if start_date > end_date:
        start_date, end_date = end_date, start_date

    report_data = _generate_report_payload(
        report_type, start_date, end_date, flat_id=flat_id, block_id=block_id, data_filter=data_filter
    )

    blocks = Block.query.order_by(Block.name.asc()).all()
    flats = Flat.query.join(Block).order_by(Block.name.asc(), Flat.flat_number.asc()).all()

    return render_template(
        "admin/reports.html",
        report_type=report_type,
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
        data_filter=data_filter,
        block_id=block_id,
        flat_id=flat_id,
        blocks=blocks,
        flats=flats,
        report_data=report_data,
    )


def _generate_report_payload(
    report_type: str,
    start_date: date,
    end_date: date,
    flat_id: Optional[int] = None,
    block_id: Optional[int] = None,
    data_filter: str = "all",
) -> dict:
    if report_type == "comparison":
        return build_comparison_report(start_date, end_date, flat_id=flat_id, block_id=block_id, data_filter=data_filter)
    if report_type == "accuracy":
        return build_accuracy_report(start_date, end_date, flat_id=flat_id, data_filter=data_filter)
    if report_type == "alerts_tank":
        return build_alerts_tank_report(start_date, end_date, flat_id=flat_id)
    return build_consumption_report(start_date, end_date, flat_id=flat_id, block_id=block_id, data_filter=data_filter)


@admin_bp.route("/reports/export")
@admin_required
def export_report():
    max_d = db.session.query(db.func.max(Reading.reading_date)).scalar() or date.today()
    start_date = _parse_date(request.args.get("start_date"), max_d - timedelta(days=29))
    end_date = _parse_date(request.args.get("end_date"), max_d)
    report_type = request.args.get("report_type", "consumption")
    fmt = request.args.get("format", "csv").lower()
    data_filter = request.args.get("data_filter", "all")
    block_id = request.args.get("block_id", type=int)
    flat_id = request.args.get("flat_id", type=int)

    payload = _generate_report_payload(
        report_type, start_date, end_date, flat_id=flat_id, block_id=block_id, data_filter=data_filter
    )

    subtitle = f"Period: {start_date.isoformat()} to {end_date.isoformat()} | Filter: {data_filter}"

    if report_type == "comparison":
        headers = ["Flat", "Block", "Occupants", "Recorded Days", "Completeness %", "Total (L)", "Avg/Day (L)", "L/Occupant", "Data Tag"]
        rows = [
            [
                r["flat"], r["block"], r["occupants"], r["recorded_days"],
                r["completeness_pct"], r["total_litres"], r["avg_daily_litres"],
                r["litres_per_occupant"], r["data_tag"],
            ]
            for r in payload["flat_rows"]
        ]
        blk_headers = ["Block", "Flats", "Total (L)", "Avg Daily/Flat (L)"]
        blk_rows = [[b["block"], b["flats"], b["total_litres"], b["avg_daily_per_flat"]] for b in payload["block_rows"]]
        sections = [("Flat-Wise Comparison", headers, rows), ("Block-Wise Summary", blk_headers, blk_rows)]
        title = "Block & Flat Water Comparison Report"

    elif report_type == "accuracy":
        headers = ["Date", "Flat", "Actual (L)", "Predicted (L)", "Error (L)", "Method", "Data Tag"]
        rows = [
            [r["date"], r["flat"], r["actual_litres"], r["predicted_litres"], r["error_litres"], r["method"], r["data_tag"]]
            for r in payload["rows"]
        ]
        run = payload["latest_run"]
        run_headers = ["Run At", "Mode", "Next-Day MAE", "Next-Day RMSE", "Next-Day R2", "Beats Baseline", "Notes"]
        run_rows = (
            [[
                run.run_at.strftime("%Y-%m-%d %H:%M"), run.data_mode,
                round(run.mae_next_day, 2), round(run.rmse_next_day, 2),
                round(run.r2_next_day, 3), "Yes" if run.beats_baseline else "No",
                run.baseline_comparison_note,
            ]]
            if run
            else []
        )
        sections = [("Model Run Accuracy Summary", run_headers, run_rows), ("Actual vs Predicted Consumption", headers, rows)]
        title = "Forecast Accuracy & Actual vs Predicted Report"

    elif report_type == "alerts_tank":
        headers = ["Date", "Flat", "Actual (L)", "Predicted (L)", "Excess (L)", "Excess %", "Status", "Data Tag"]
        rows = [
            [a["date"], a["flat"], a["actual_litres"], a["predicted_litres"], a["excess_litres"], a["excess_pct"], a["status"], a["data_tag"]]
            for a in payload["alerts"]
        ]
        tp = payload["tank_plan"]
        t_headers = ["Day", "Date", "Start (L)", "Demand (L)", "Inflow (L)", "Tankers", "End (L)"]
        t_rows = [
            [s.day_index, s.plan_date.isoformat(), s.start_level, s.forecast_demand, s.expected_inflow, s.tanker_loads_delivered, s.end_level]
            for s in tp.schedule
        ]
        sections = [("Unusual Usage Alerts", headers, rows), (f"Tank Planning ({tp.tank.tank_name})", t_headers, t_rows)]
        title = "Alerts History & Water Tank Planning Report"

    else:
        headers = ["Date", "Flat Litres", "Common Area Litres", "Total Litres", "Recorded Flats", "Expected Flats", "Completeness %", "Data Tag"]
        rows = [
            [d["date"], d["flat_litres"], d["common_area_litres"], d["total_litres"], d["recorded_flats"], d["expected_flats"], d["completeness_pct"], d["data_tag"]]
            for d in payload["daily"]
        ]
        m_headers = ["Month", "Flat Litres", "Common Area Litres", "Total Litres", "Completeness %", "Data Tag"]
        m_rows = [
            [m["period"], m["flat_litres"], m["common_area_litres"], m["total_litres"], m["completeness_pct"], m["data_tag"]]
            for m in payload["monthly"]
        ]
        sections = [("Daily Consumption", headers, rows), ("Monthly Totals", m_headers, m_rows)]
        title = "Daily, Weekly & Monthly Water Consumption Report"

    if fmt == "pdf":
        pdf_bytes = export_report_to_pdf(title=title, subtitle=subtitle, sections=sections)
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f"attachment; filename=aquapredict_{report_type}.pdf"},
        )

    # CSV export (primary table)
    primary_headers, primary_rows = sections[0][1], sections[0][2]
    csv_bytes = export_rows_to_csv(primary_headers, primary_rows)
    return Response(
        csv_bytes,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=aquapredict_{report_type}.csv"},
    )
