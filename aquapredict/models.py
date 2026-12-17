from datetime import datetime, timezone
from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from aquapredict.extensions import db


def utcnow() -> datetime:
    """Return current UTC datetime (naive UTC for SQLite/PostgreSQL portability)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Block(db.Model):
    __tablename__ = "blocks"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    description = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    flats = db.relationship("Flat", back_populates="block", cascade="all, delete-orphan", order_by="Flat.flat_number")

    def __repr__(self) -> str:
        return f"<Block {self.name}>"


class Flat(db.Model):
    __tablename__ = "flats"
    __table_args__ = (
        db.UniqueConstraint("block_id", "flat_number", name="uq_flat_block_number"),
        db.CheckConstraint("occupants >= 0", name="ck_flat_occupants_nonneg"),
        db.CheckConstraint("bedrooms >= 0", name="ck_flat_bedrooms_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    block_id = db.Column(db.Integer, db.ForeignKey("blocks.id", ondelete="CASCADE"), nullable=False, index=True)
    flat_number = db.Column(db.String(32), nullable=False)
    floor = db.Column(db.Integer, default=1, nullable=False)
    occupants = db.Column(db.Integer, default=2, nullable=False)
    bedrooms = db.Column(db.Integer, default=2, nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    block = db.relationship("Block", back_populates="flats")
    residents = db.relationship("User", back_populates="flat")
    readings = db.relationship("Reading", back_populates="flat", cascade="all, delete-orphan")
    alerts = db.relationship("Alert", back_populates="flat", cascade="all, delete-orphan")

    @property
    def label(self) -> str:
        return f"{self.block.name}-{self.flat_number}" if self.block else self.flat_number

    def __repr__(self) -> str:
        return f"<Flat {self.label}>"


class User(UserMixin, db.Model):
    __tablename__ = "users"
    __table_args__ = (
        db.CheckConstraint("role IN ('admin', 'resident')", name="ck_user_role"),
    )

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    full_name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="resident")
    flat_id = db.Column(db.Integer, db.ForeignKey("flats.id", ondelete="SET NULL"), nullable=True, index=True)
    is_active_user = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    flat = db.relationship("Flat", back_populates="residents")

    @property
    def is_active(self) -> bool:
        return bool(self.is_active_user)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def set_password(self, raw_password: str) -> None:
        self.password_hash = generate_password_hash(raw_password, method="pbkdf2:sha256", salt_length=16)

    def check_password(self, raw_password: str) -> bool:
        return check_password_hash(self.password_hash, raw_password)

    def __repr__(self) -> str:
        return f"<User {self.username} ({self.role})>"


class Reading(db.Model):
    __tablename__ = "readings"
    __table_args__ = (
        db.UniqueConstraint("flat_id", "reading_date", name="uq_reading_flat_date"),
        db.CheckConstraint("consumption_litres >= 0", name="ck_reading_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    flat_id = db.Column(db.Integer, db.ForeignKey("flats.id", ondelete="CASCADE"), nullable=False, index=True)
    reading_date = db.Column(db.Date, nullable=False, index=True)
    consumption_litres = db.Column(db.Float, nullable=False)
    is_sample = db.Column(db.Boolean, default=False, nullable=False, index=True)
    is_fault_excluded = db.Column(db.Boolean, default=False, nullable=False)
    notes = db.Column(db.String(255), nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    flat = db.relationship("Flat", back_populates="readings")
    created_by = db.relationship("User", foreign_keys=[created_by_id])
    updated_by = db.relationship("User", foreign_keys=[updated_by_id])


class CommonAreaReading(db.Model):
    __tablename__ = "common_area_readings"
    __table_args__ = (
        db.UniqueConstraint("block_id", "category", "reading_date", name="uq_common_area_block_cat_date"),
        db.CheckConstraint("consumption_litres >= 0", name="ck_common_reading_nonneg"),
        db.CheckConstraint("category IN ('garden', 'cleaning', 'pool', 'other')", name="ck_common_category"),
    )

    id = db.Column(db.Integer, primary_key=True)
    block_id = db.Column(db.Integer, db.ForeignKey("blocks.id", ondelete="SET NULL"), nullable=True, index=True)
    category = db.Column(db.String(32), nullable=False, index=True)
    reading_date = db.Column(db.Date, nullable=False, index=True)
    consumption_litres = db.Column(db.Float, nullable=False)
    is_sample = db.Column(db.Boolean, default=False, nullable=False, index=True)
    is_fault_excluded = db.Column(db.Boolean, default=False, nullable=False)
    notes = db.Column(db.String(255), nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    block = db.relationship("Block")
    created_by = db.relationship("User", foreign_keys=[created_by_id])
    updated_by = db.relationship("User", foreign_keys=[updated_by_id])


class ReadingAuditLog(db.Model):
    __tablename__ = "reading_audit_logs"
    __table_args__ = (
        db.CheckConstraint("action IN ('create', 'update', 'delete')", name="ck_audit_action"),
    )

    id = db.Column(db.Integer, primary_key=True)
    reading_type = db.Column(db.String(32), nullable=False, default="flat")  # 'flat' or 'common_area'
    record_id = db.Column(db.Integer, nullable=True)
    flat_id = db.Column(db.Integer, db.ForeignKey("flats.id", ondelete="SET NULL"), nullable=True)
    target_label = db.Column(db.String(100), nullable=False)
    reading_date = db.Column(db.Date, nullable=False)
    action = db.Column(db.String(16), nullable=False)
    old_value = db.Column(db.Float, nullable=True)
    new_value = db.Column(db.Float, nullable=True)
    changed_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    changed_by_username = db.Column(db.String(64), nullable=False)
    changed_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    reason = db.Column(db.String(255), nullable=True)

    changed_by = db.relationship("User")


class ModelRun(db.Model):
    __tablename__ = "model_runs"

    id = db.Column(db.Integer, primary_key=True)
    run_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    data_mode = db.Column(db.String(32), nullable=False, default="measured_only")
    include_sample = db.Column(db.Boolean, default=False, nullable=False)
    train_start_date = db.Column(db.Date, nullable=False)
    train_end_date = db.Column(db.Date, nullable=False)
    test_start_date = db.Column(db.Date, nullable=False)
    test_end_date = db.Column(db.Date, nullable=False)
    train_rows = db.Column(db.Integer, nullable=False)
    test_rows = db.Column(db.Integer, nullable=False)

    mae_next_day = db.Column(db.Float, nullable=False)
    rmse_next_day = db.Column(db.Float, nullable=False)
    r2_next_day = db.Column(db.Float, nullable=False)

    mae_7_day = db.Column(db.Float, nullable=True)
    rmse_7_day = db.Column(db.Float, nullable=True)
    r2_7_day = db.Column(db.Float, nullable=True)

    mae_30_day = db.Column(db.Float, nullable=True)
    rmse_30_day = db.Column(db.Float, nullable=True)
    r2_30_day = db.Column(db.Float, nullable=True)

    mae_baseline_next_day = db.Column(db.Float, nullable=True)
    rmse_baseline_next_day = db.Column(db.Float, nullable=True)
    r2_baseline_next_day = db.Column(db.Float, nullable=True)

    mae_baseline_7_day = db.Column(db.Float, nullable=True)
    rmse_baseline_7_day = db.Column(db.Float, nullable=True)
    r2_baseline_7_day = db.Column(db.Float, nullable=True)

    mae_baseline_30_day = db.Column(db.Float, nullable=True)
    rmse_baseline_30_day = db.Column(db.Float, nullable=True)
    r2_baseline_30_day = db.Column(db.Float, nullable=True)

    beats_baseline = db.Column(db.Boolean, default=False, nullable=False)
    baseline_comparison_note = db.Column(db.Text, nullable=False)
    model_path = db.Column(db.String(255), nullable=True)
    trained_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    trained_by = db.relationship("User")
    forecasts = db.relationship("Forecast", back_populates="model_run", cascade="all, delete-orphan")


class Forecast(db.Model):
    __tablename__ = "forecasts"
    __table_args__ = (
        db.CheckConstraint("predicted_litres >= 0", name="ck_forecast_nonneg"),
        db.CheckConstraint("target_type IN ('flat', 'common_area', 'building')", name="ck_forecast_target_type"),
    )

    id = db.Column(db.Integer, primary_key=True)
    model_run_id = db.Column(db.Integer, db.ForeignKey("model_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    target_type = db.Column(db.String(20), nullable=False, index=True)
    flat_id = db.Column(db.Integer, db.ForeignKey("flats.id", ondelete="CASCADE"), nullable=True, index=True)
    forecast_date = db.Column(db.Date, nullable=False, index=True)
    horizon_day = db.Column(db.Integer, nullable=False)
    predicted_litres = db.Column(db.Float, nullable=False)
    is_estimate = db.Column(db.Boolean, default=False, nullable=False)
    method_note = db.Column(db.String(120), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    model_run = db.relationship("ModelRun", back_populates="forecasts")
    flat = db.relationship("Flat")


class AlertSetting(db.Model):
    __tablename__ = "alert_settings"

    id = db.Column(db.Integer, primary_key=True)
    pct_threshold = db.Column(db.Float, nullable=False, default=30.0)
    litres_threshold = db.Column(db.Float, nullable=False, default=100.0)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)


class Alert(db.Model):
    __tablename__ = "alerts"
    __table_args__ = (
        db.UniqueConstraint("flat_id", "alert_date", name="uq_alert_flat_date"),
        db.CheckConstraint("status IN ('new', 'inspecting', 'resolved', 'false_alarm')", name="ck_alert_status"),
    )

    id = db.Column(db.Integer, primary_key=True)
    flat_id = db.Column(db.Integer, db.ForeignKey("flats.id", ondelete="CASCADE"), nullable=False, index=True)
    alert_date = db.Column(db.Date, nullable=False, index=True)
    actual_litres = db.Column(db.Float, nullable=False)
    predicted_litres = db.Column(db.Float, nullable=False)
    excess_litres = db.Column(db.Float, nullable=False)
    excess_pct = db.Column(db.Float, nullable=False)
    status = db.Column(db.String(20), nullable=False, default="new", index=True)
    message = db.Column(db.Text, nullable=False)
    is_sample = db.Column(db.Boolean, default=False, nullable=False)
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    resolution_notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    flat = db.relationship("Flat", back_populates="alerts")
    reviewed_by = db.relationship("User")


class TankSetting(db.Model):
    __tablename__ = "tank_settings"
    __table_args__ = (
        db.CheckConstraint("capacity_litres > 0", name="ck_tank_capacity_pos"),
        db.CheckConstraint("min_reserve_litres >= 0", name="ck_tank_reserve_nonneg"),
        db.CheckConstraint("tanker_size_litres > 0", name="ck_tanker_size_pos"),
    )

    id = db.Column(db.Integer, primary_key=True)
    tank_name = db.Column(db.String(80), nullable=False, default="Main Overhead & Sump Tank")
    capacity_litres = db.Column(db.Float, nullable=False, default=50000.0)
    min_reserve_litres = db.Column(db.Float, nullable=False, default=10000.0)
    tanker_size_litres = db.Column(db.Float, nullable=False, default=10000.0)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)

    levels = db.relationship("TankLevel", back_populates="tank", cascade="all, delete-orphan", order_by="TankLevel.recorded_at.desc()")
    inflows = db.relationship("WaterInflow", back_populates="tank", cascade="all, delete-orphan")


class TankLevel(db.Model):
    __tablename__ = "tank_levels"
    __table_args__ = (
        db.CheckConstraint("level_litres >= 0", name="ck_tank_level_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    tank_id = db.Column(db.Integer, db.ForeignKey("tank_settings.id", ondelete="CASCADE"), nullable=False, index=True)
    level_litres = db.Column(db.Float, nullable=False)
    recorded_at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    recorded_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    notes = db.Column(db.String(255), nullable=True)

    tank = db.relationship("TankSetting", back_populates="levels")
    recorded_by = db.relationship("User")


class WaterInflow(db.Model):
    __tablename__ = "water_inflows"
    __table_args__ = (
        db.CheckConstraint("source_type IN ('municipal', 'borewell', 'tanker')", name="ck_inflow_source"),
        db.CheckConstraint("expected_daily_litres >= 0", name="ck_inflow_expected_nonneg"),
    )

    id = db.Column(db.Integer, primary_key=True)
    tank_id = db.Column(db.Integer, db.ForeignKey("tank_settings.id", ondelete="CASCADE"), nullable=False, index=True)
    source_type = db.Column(db.String(20), nullable=False)
    expected_daily_litres = db.Column(db.Float, nullable=False, default=0.0)
    inflow_date = db.Column(db.Date, nullable=True, index=True)
    actual_litres = db.Column(db.Float, nullable=True)
    status = db.Column(db.String(20), nullable=False, default="expected")  # expected, scheduled, received
    notes = db.Column(db.String(255), nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    tank = db.relationship("TankSetting", back_populates="inflows")


class Holiday(db.Model):
    __tablename__ = "holidays"

    id = db.Column(db.Integer, primary_key=True)
    holiday_date = db.Column(db.Date, unique=True, nullable=False, index=True)
    name = db.Column(db.String(100), nullable=False)
