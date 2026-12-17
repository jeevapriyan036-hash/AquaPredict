from dataclasses import dataclass
from datetime import date, datetime, timedelta
import math
from typing import List, Optional, Tuple

from aquapredict.extensions import db
from aquapredict.models import (
    CommonAreaReading,
    Forecast,
    ModelRun,
    Reading,
    TankLevel,
    TankSetting,
    User,
    WaterInflow,
)


@dataclass
class ScheduledDayPlan:
    day_index: int
    plan_date: date
    start_level: float
    forecast_demand: float
    expected_inflow: float
    tanker_loads_delivered: int
    tanker_litres_delivered: float
    end_level: float
    below_reserve: bool
    overflow_risk: bool


@dataclass
class TankPlanSummary:
    tank: TankSetting
    current_level: float
    last_updated: Optional[datetime]
    expected_daily_inflow: float
    horizon_days: int
    total_forecast_demand: float
    total_expected_inflow: float
    estimated_days_of_supply: Optional[float]
    supply_note: str
    shortfall_litres: float
    raw_shortfall_litres: float
    tanker_loads_needed: int
    schedule: List[ScheduledDayPlan]
    scheduling_warning: Optional[str]


def get_or_create_default_tank() -> TankSetting:
    tank = TankSetting.query.order_by(TankSetting.id.asc()).first()
    if tank is None:
        tank = TankSetting(
            tank_name="Main Overhead & Sump Tank",
            capacity_litres=50000.0,
            min_reserve_litres=10000.0,
            tanker_size_litres=10000.0,
        )
        db.session.add(tank)
        db.session.flush()
        db.session.add(
            TankLevel(
                tank_id=tank.id,
                level_litres=32000.0,
                notes="Initial tank setup level",
            )
        )
        db.session.add(
            WaterInflow(
                tank_id=tank.id,
                source_type="municipal",
                expected_daily_litres=2500.0,
                status="expected",
                notes="Daily municipal water supply",
            )
        )
        db.session.add(
            WaterInflow(
                tank_id=tank.id,
                source_type="borewell",
                expected_daily_litres=1500.0,
                status="expected",
                notes="Daily borewell supplement",
            )
        )
        db.session.commit()
    return tank


def record_tank_level(
    tank: TankSetting,
    level_litres: float,
    user: Optional[User] = None,
    notes: Optional[str] = None,
) -> TankLevel:
    if level_litres < 0:
        raise ValueError("Tank level cannot be negative.")
    if level_litres > tank.capacity_litres:
        raise ValueError(
            f"Current tank level ({level_litres:.1f} L) cannot exceed tank capacity ({tank.capacity_litres:.1f} L)."
        )
    entry = TankLevel(
        tank_id=tank.id,
        level_litres=round(float(level_litres), 2),
        recorded_by_id=user.id if user else None,
        notes=notes.strip()[:255] if notes else None,
    )
    db.session.add(entry)
    db.session.commit()
    return entry


def get_expected_daily_inflow(tank: TankSetting) -> float:
    rows = WaterInflow.query.filter(
        WaterInflow.tank_id == tank.id,
        WaterInflow.source_type.in_(["municipal", "borewell"]),
        WaterInflow.status == "expected",
    ).all()
    return round(sum(float(r.expected_daily_litres) for r in rows), 2)


def get_forecast_building_demands(horizon_days: int = 7) -> List[Tuple[date, float]]:
    """
    Fetch building-level forecast demands for the next `horizon_days` from the latest ModelRun.
    Falls back to recent observed daily average if no ModelRun exists yet.
    """
    latest_run = ModelRun.query.order_by(ModelRun.run_at.desc(), ModelRun.id.desc()).first()
    if latest_run:
        rows = (
            Forecast.query.filter_by(model_run_id=latest_run.id, target_type="building")
            .order_by(Forecast.horizon_day.asc())
            .limit(horizon_days)
            .all()
        )
        if rows:
            demands = [(r.forecast_date, float(r.predicted_litres)) for r in rows]
            while len(demands) < horizon_days:
                last_d, last_v = demands[-1]
                demands.append((last_d + timedelta(days=1), last_v))
            return demands

    # Fallback: recent 14-day building average
    recent_flat = (
        db.session.query(Reading.reading_date, db.func.sum(Reading.consumption_litres))
        .filter(Reading.is_fault_excluded.is_(False))
        .group_by(Reading.reading_date)
        .order_by(Reading.reading_date.desc())
        .limit(14)
        .all()
    )
    avg_flat_day = (
        sum(float(v) for _, v in recent_flat) / len(recent_flat) if recent_flat else 5000.0
    )
    recent_common = (
        db.session.query(CommonAreaReading.reading_date, db.func.sum(CommonAreaReading.consumption_litres))
        .filter(CommonAreaReading.is_fault_excluded.is_(False))
        .group_by(CommonAreaReading.reading_date)
        .order_by(CommonAreaReading.reading_date.desc())
        .limit(14)
        .all()
    )
    avg_common_day = (
        sum(float(v) for _, v in recent_common) / len(recent_common) if recent_common else 0.0
    )
    daily_est = round(avg_flat_day + avg_common_day, 2)
    start_d = date.today()
    return [(start_d + timedelta(days=i + 1), daily_est) for i in range(horizon_days)]


def calculate_tank_plan(
    tank: TankSetting,
    current_level: float,
    last_updated: Optional[datetime],
    expected_daily_inflow: float,
    forecast_demands: List[Tuple[date, float]],
    horizon_days: int = 7,
) -> TankPlanSummary:
    """
    Pure, deterministic tank planning calculation:
    - Days of supply: subtract each day's forecast demand and add expected inflow until
      the level reaches min_reserve_litres.
    - Shortfall = forecast_demand + reserve - current_water - expected_inflow.
    - If shortfall > 0: tanker_loads = ceil(shortfall / tanker_size).
    - Schedule deliveries so tank stays above reserve and never overflows capacity.
    """
    demands = list(forecast_demands[:horizon_days])
    if not demands:
        today = date.today()
        demands = [(today + timedelta(days=i + 1), 0.0) for i in range(horizon_days)]

    # 1. Estimate days of supply (simulate up to 60 days using demand cycle if > horizon)
    sim_level = float(current_level)
    days_of_supply: Optional[float] = 0.0
    max_sim = 60
    reached_reserve = False

    if sim_level <= tank.min_reserve_litres:
        days_of_supply = 0.0
        reached_reserve = True
        supply_note = "Tank is already at or below minimum reserve."
    else:
        for idx in range(max_sim):
            _, day_demand = demands[idx] if idx < len(demands) else demands[-1]
            prev_level = sim_level
            # Add inflow (capped at capacity) and subtract demand
            after_inflow = min(tank.capacity_litres, prev_level + expected_daily_inflow)
            next_level = after_inflow - day_demand
            if next_level <= tank.min_reserve_litres:
                net_drop = prev_level - next_level
                if net_drop > 0:
                    frac = max(0.0, min(1.0, (prev_level - tank.min_reserve_litres) / net_drop))
                else:
                    frac = 0.0
                days_of_supply = round(idx + frac, 1)
                reached_reserve = True
                break
            sim_level = next_level

        if reached_reserve:
            supply_note = f"Estimated {days_of_supply:.1f} days before reaching {tank.min_reserve_litres:,.0f} L reserve."
        else:
            days_of_supply = float(max_sim)
            supply_note = f"Supply stays above reserve for 60+ days (inflow covers demand)."

    # 2. Shortfall & Tanker loads over the planning horizon
    total_forecast_demand = round(sum(d for _, d in demands), 2)
    total_expected_inflow = round(expected_daily_inflow * len(demands), 2)
    raw_shortfall = round(
        total_forecast_demand + tank.min_reserve_litres - current_level - total_expected_inflow,
        2,
    )
    shortfall_litres = max(0.0, raw_shortfall)
    tanker_loads_needed = (
        int(math.ceil(shortfall_litres / tank.tanker_size_litres))
        if shortfall_litres > 0
        else 0
    )

    # 3. Schedule deliveries day-by-day so tank stays above reserve and never overflows
    schedule: List[ScheduledDayPlan] = []
    running_level = float(current_level)
    remaining_loads = tanker_loads_needed
    warning_msgs: List[str] = []

    for idx, (plan_date, day_demand) in enumerate(demands, start=1):
        start_lvl = running_level
        after_inflow = min(tank.capacity_litres, start_lvl + expected_daily_inflow)
        projected_end_no_tanker = after_inflow - day_demand

        loads_today = 0
        # Deliver when projected end drops below reserve OR on final days if loads remain & fit
        days_left = len(demands) - idx
        while remaining_loads > 0:
            needs_delivery_now = projected_end_no_tanker + loads_today * tank.tanker_size_litres < tank.min_reserve_litres
            must_deliver_before_end = (remaining_loads > days_left) and (
                projected_end_no_tanker + (loads_today + 1) * tank.tanker_size_litres <= tank.capacity_litres
            )
            if not (needs_delivery_now or must_deliver_before_end):
                break
            # Check overflow constraint (neither mid-day nor end-of-day exceeds capacity)
            candidate_end = projected_end_no_tanker + (loads_today + 1) * tank.tanker_size_litres
            if candidate_end <= tank.capacity_litres:
                loads_today += 1
                remaining_loads -= 1
            else:
                break

        delivered_litres = loads_today * tank.tanker_size_litres
        end_lvl = round(projected_end_no_tanker + delivered_litres, 2)
        below_res = end_lvl < tank.min_reserve_litres
        overflow_risk = end_lvl > tank.capacity_litres

        if below_res:
            warning_msgs.append(
                f"Day {idx} ({plan_date.isoformat()}) dips below reserve ({end_lvl:,.0f} L) because a full tanker ({tank.tanker_size_litres:,.0f} L) cannot fit without overflowing."
            )

        schedule.append(
            ScheduledDayPlan(
                day_index=idx,
                plan_date=plan_date,
                start_level=round(start_lvl, 2),
                forecast_demand=round(day_demand, 2),
                expected_inflow=round(expected_daily_inflow, 2),
                tanker_loads_delivered=loads_today,
                tanker_litres_delivered=round(delivered_litres, 2),
                end_level=end_lvl,
                below_reserve=below_res,
                overflow_risk=overflow_risk,
            )
        )
        running_level = max(0.0, end_lvl)

    if remaining_loads > 0:
        warning_msgs.append(
            f"{remaining_loads} tanker load(s) could not be scheduled within {len(demands)} days without exceeding tank capacity."
        )

    return TankPlanSummary(
        tank=tank,
        current_level=round(float(current_level), 2),
        last_updated=last_updated,
        expected_daily_inflow=round(expected_daily_inflow, 2),
        horizon_days=len(demands),
        total_forecast_demand=total_forecast_demand,
        total_expected_inflow=total_expected_inflow,
        estimated_days_of_supply=days_of_supply,
        supply_note=supply_note,
        shortfall_litres=round(shortfall_litres, 2),
        raw_shortfall_litres=raw_shortfall,
        tanker_loads_needed=tanker_loads_needed,
        schedule=schedule,
        scheduling_warning=" ".join(warning_msgs) if warning_msgs else None,
    )


def get_tank_plan(horizon_days: int = 7) -> TankPlanSummary:
    tank = get_or_create_default_tank()
    latest_level = (
        TankLevel.query.filter_by(tank_id=tank.id)
        .order_by(TankLevel.recorded_at.desc(), TankLevel.id.desc())
        .first()
    )
    current_level = float(latest_level.level_litres) if latest_level else 0.0
    last_updated = latest_level.recorded_at if latest_level else None
    inflow = get_expected_daily_inflow(tank)
    demands = get_forecast_building_demands(horizon_days=horizon_days)
    return calculate_tank_plan(
        tank=tank,
        current_level=current_level,
        last_updated=last_updated,
        expected_daily_inflow=inflow,
        forecast_demands=demands,
        horizon_days=horizon_days,
    )
