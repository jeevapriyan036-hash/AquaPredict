from datetime import date, datetime, timedelta
import pytest

from aquapredict.models import TankSetting
from aquapredict.services.tank import calculate_tank_plan, get_or_create_default_tank, record_tank_level


def test_tank_rejects_over_capacity_and_matches_hand_worked_example(app):
    with app.app_context():
        tank = get_or_create_default_tank()
        tank.capacity_litres = 50000.0
        tank.min_reserve_litres = 10000.0
        tank.tanker_size_litres = 10000.0

        # Reject current level > capacity
        with pytest.raises(ValueError, match="cannot exceed tank capacity"):
            record_tank_level(tank, 55000.0)

        # Reject negative level
        with pytest.raises(ValueError, match="cannot be negative"):
            record_tank_level(tank, -10.0)

        lvl = record_tank_level(tank, 25000.0)
        assert lvl.recorded_at is not None

        # Hand-worked example:
        # capacity = 50,000 L, reserve = 10,000 L, current = 25,000 L, tanker_size = 10,000 L
        # daily_inflow = 2,000 L/day, daily_demand = 7,000 L/day over 7 days (net draw = 5,000 L/day)
        # Days of supply: (25,000 - 10,000) / 5,000 = 3.0 days
        # 7-day demand = 49,000 L; 7-day inflow = 14,000 L
        # Shortfall = 49,000 + 10,000 - 25,000 - 14,000 = 20,000 L
        # Tanker loads = ceil(20,000 / 10,000) = 2 loads
        start_d = date(2026, 12, 18)
        demands = [(start_d + timedelta(days=i), 7000.0) for i in range(7)]
        plan = calculate_tank_plan(
            tank=tank,
            current_level=25000.0,
            last_updated=datetime(2026, 12, 17, 12, 0),
            expected_daily_inflow=2000.0,
            forecast_demands=demands,
            horizon_days=7,
        )

        assert plan.estimated_days_of_supply == 3.0
        assert plan.total_forecast_demand == 49000.0
        assert plan.total_expected_inflow == 14000.0
        assert plan.shortfall_litres == 20000.0
        assert plan.tanker_loads_needed == 2
        assert sum(day.tanker_loads_delivered for day in plan.schedule) == 2
        # Verify no day drops below reserve and no day overflows capacity
        assert all(not day.below_reserve for day in plan.schedule)
        assert all(not day.overflow_risk for day in plan.schedule)
        assert all(day.end_level >= 10000.0 for day in plan.schedule)
        assert all(day.end_level <= 50000.0 for day in plan.schedule)
