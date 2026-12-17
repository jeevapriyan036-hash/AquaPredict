from datetime import date, timedelta
from typing import List, Optional

from sqlalchemy import func

from aquapredict.extensions import db
from aquapredict.models import Alert, Flat, Reading
from aquapredict.services.tank import TankPlanSummary, get_tank_plan


def get_conservation_tips_for_flat(
    flat: Flat,
    tank_plan: Optional[TankPlanSummary] = None,
    ref_date: Optional[date] = None,
) -> List[dict]:
    """
    Generate rule-based conservation recommendations for a flat, explaining why each tip appears.
    Rules:
      1. Repeated alerts -> inspect for running toilets, dripping taps, and pipe leaks.
      2. Rising weekly trend -> compare with historical average and review recent changes.
      3. High use per occupant -> suggest shorter showers, aerators, and full laundry loads.
      4. Low tank supply -> ask all residents to postpone non-essential use.
    """
    tips: List[dict] = []
    ref_date = ref_date or date.today()
    tank_plan = tank_plan or get_tank_plan(horizon_days=7)

    # 1. Repeated alerts rule (>= 2 alerts in last 45 days, or >= 1 open alert and >= 2 total)
    recent_alert_count = Alert.query.filter(
        Alert.flat_id == flat.id,
        Alert.status != "false_alarm",
        Alert.alert_date >= ref_date - timedelta(days=45),
    ).count()
    open_alert_count = Alert.query.filter(
        Alert.flat_id == flat.id,
        Alert.status.in_(["new", "inspecting"]),
    ).count()

    if recent_alert_count >= 2 or (open_alert_count >= 1 and recent_alert_count >= 1):
        tips.append(
            {
                "rule": "repeated_alerts",
                "severity": "danger",
                "icon": "bi-exclamation-triangle-fill",
                "title": "Inspect Plumbing Fixtures for Possible Issues",
                "recommendation": (
                    "Inspect for running toilet flush valves, dripping taps, overhead tank ball valves, "
                    "and exposed pipe joints."
                ),
                "reason": (
                    f"Triggered because Flat {flat.label} has {recent_alert_count} unusual consumption "
                    f"alert(s) in the last 45 days ({open_alert_count} currently open)."
                ),
            }
        )

    # Fetch readings for trend & per-occupant checks
    readings = (
        Reading.query.filter(
            Reading.flat_id == flat.id,
            Reading.is_fault_excluded.is_(False),
        )
        .order_by(Reading.reading_date.desc())
        .all()
    )

    if readings:
        latest_d = readings[0].reading_date
        last_7 = [float(r.consumption_litres) for r in readings if r.reading_date >= latest_d - timedelta(days=6)]
        hist_vals = [float(r.consumption_litres) for r in readings if r.reading_date < latest_d - timedelta(days=6)]

        # 2. Rising weekly trend (>= 15% above historical average)
        if len(last_7) >= 3 and len(hist_vals) >= 7:
            avg_7 = sum(last_7) / len(last_7)
            avg_hist = sum(hist_vals) / len(hist_vals)
            if avg_hist > 0 and avg_7 >= avg_hist * 1.15:
                pct_up = ((avg_7 - avg_hist) / avg_hist) * 100.0
                tips.append(
                    {
                        "rule": "rising_weekly_trend",
                        "severity": "warning",
                        "icon": "bi-graph-up-arrow",
                        "title": "Review Recent Rising Weekly Trend",
                        "recommendation": (
                            "Compare recent household routines against your historical average and review "
                            "any recent changes such as extra laundry, guests, or continuous appliance cycles."
                        ),
                        "reason": (
                            f"Triggered because the last 7-day average ({avg_7:.1f} L/day) is {pct_up:.1f}% "
                            f"higher than your historical average ({avg_hist:.1f} L/day)."
                        ),
                    }
                )

        # 3. High use per occupant (>= 150 L/person/day or > 20% above block avg per occupant)
        if flat.occupants > 0:
            recent_30 = [float(r.consumption_litres) for r in readings[:30]]
            flat_avg_day = sum(recent_30) / len(recent_30)
            per_occ_day = flat_avg_day / flat.occupants

            block_occ_rows = (
                db.session.query(Reading.consumption_litres, Flat.occupants)
                .join(Flat, Reading.flat_id == Flat.id)
                .filter(
                    Flat.block_id == flat.block_id,
                    Flat.occupants > 0,
                    Reading.is_fault_excluded.is_(False),
                    Reading.reading_date >= latest_d - timedelta(days=29),
                )
                .all()
            )
            block_per_occ = (
                sum(float(c) / int(o) for c, o in block_occ_rows) / len(block_occ_rows)
                if block_occ_rows
                else 135.0
            )
            if per_occ_day > 150.0 or (block_per_occ > 0 and per_occ_day > block_per_occ * 1.20):
                tips.append(
                    {
                        "rule": "high_use_per_occupant",
                        "severity": "info",
                        "icon": "bi-droplet-half",
                        "title": "Reduce Per-Occupant Daily Water Use",
                        "recommendation": (
                            "Take shorter showers, install low-flow tap aerators, turn off taps while "
                            "brushing/soaping, and run washing machines only with full loads."
                        ),
                        "reason": (
                            f"Triggered because recent usage is {per_occ_day:.1f} L/occupant/day "
                            f"({flat.occupants} occupant(s)), compared with {block_per_occ:.1f} L/occupant/day "
                            f"in Block {flat.block.name} (benchmark 150 L/occupant/day)."
                        ),
                    }
                )

    # 4. Low tank supply rule
    if (
        (tank_plan.estimated_days_of_supply is not None and tank_plan.estimated_days_of_supply <= 3.5)
        or tank_plan.shortfall_litres > 0
    ):
        tips.append(
            {
                "rule": "low_tank_supply",
                "severity": "warning",
                "icon": "bi-water",
                "title": "Community Conservation Advisory: Low Tank Reserve Margin",
                "recommendation": (
                    "All residents are asked to postpone non-essential water use (car washing, "
                    "balcony hosing, heavy garden rinsing) until the next inflow or tanker delivery."
                ),
                "reason": (
                    f"Triggered because projected tank supply is {tank_plan.estimated_days_of_supply:.1f} days "
                    f"with a {tank_plan.horizon_days}-day shortfall of {tank_plan.shortfall_litres:,.0f} L "
                    f"(current level: {tank_plan.current_level:,.0f} L / reserve: {tank_plan.tank.min_reserve_litres:,.0f} L)."
                ),
            }
        )

    if not tips:
        tips.append(
            {
                "rule": "steady_usage",
                "severity": "success",
                "icon": "bi-check-circle-fill",
                "title": "Efficient Water Usage Maintained",
                "recommendation": (
                    "Continue regular fixture checks and full-load appliance scheduling to keep consumption steady."
                ),
                "reason": (
                    f"Flat {flat.label} currently has no repeated alerts, no rising weekly spike, "
                    "normal per-occupant consumption, and adequate tank supply."
                ),
            }
        )

    return tips


def get_building_conservation_tips(tank_plan: Optional[TankPlanSummary] = None) -> List[dict]:
    """Summarize building-wide conservation advisories for the admin dashboard."""
    tank_plan = tank_plan or get_tank_plan(horizon_days=7)
    advisories: List[dict] = []

    if (
        (tank_plan.estimated_days_of_supply is not None and tank_plan.estimated_days_of_supply <= 3.5)
        or tank_plan.shortfall_litres > 0
    ):
        advisories.append(
            {
                "severity": "warning",
                "title": "Low Tank Supply Advisory",
                "recommendation": "Ask all residents to postpone non-essential use and schedule tanker deliveries.",
                "reason": (
                    f"Estimated supply: {tank_plan.estimated_days_of_supply:.1f} days; "
                    f"{tank_plan.horizon_days}-day shortfall: {tank_plan.shortfall_litres:,.0f} L "
                    f"({tank_plan.tanker_loads_needed} tanker load(s))."
                ),
            }
        )

    flats = Flat.query.filter_by(is_active=True).order_by(Flat.id.asc()).all()
    for flat in flats:
        flat_tips = get_conservation_tips_for_flat(flat, tank_plan=tank_plan)
        for tip in flat_tips:
            if tip["rule"] in ("repeated_alerts", "rising_weekly_trend", "high_use_per_occupant"):
                advisories.append(
                    {
                        "severity": tip["severity"],
                        "title": f"Flat {flat.label}: {tip['title']}",
                        "recommendation": tip["recommendation"],
                        "reason": tip["reason"],
                    }
                )
    return advisories[:12]
