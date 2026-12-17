"""
Deterministic sample data generator for AquaPredict.
Generates 18+ months (560 days) of daily water consumption data for 2 blocks x 10 flats,
common-area usage, missing days, unusual consumption spikes, and demo accounts.
"""
from datetime import date, timedelta
import math
import random
from typing import Dict, Tuple

from aquapredict import create_app
from aquapredict.extensions import db
from aquapredict.ml.forecaster import train_model_and_generate_forecasts
from aquapredict.models import (
    Alert,
    AlertSetting,
    Block,
    CommonAreaReading,
    Flat,
    Holiday,
    Reading,
    TankLevel,
    TankSetting,
    User,
    WaterInflow,
)
from aquapredict.services.alerts import evaluate_reading_for_alert


def seed_database(days: int = 560, seed: int = 42, end_date: date | None = None, train_demo_model: bool = True) -> dict:
    """
    Populate the database idempotently (clears sample data or skips if already seeded unless empty).
    Designed to run inside an active Flask app context.
    """
    rng = random.Random(seed)
    end_d = end_date or (date.today() - timedelta(days=1))
    start_d = end_d - timedelta(days=days - 1)

    # 1. Alert settings & Tank defaults
    if not AlertSetting.query.first():
        db.session.add(AlertSetting(pct_threshold=30.0, litres_threshold=100.0))

    tank = TankSetting.query.first()
    if not tank:
        tank = TankSetting(
            tank_name="Main Overhead & Sump Tank",
            capacity_litres=60000.0,
            min_reserve_litres=12000.0,
            tanker_size_litres=10000.0,
        )
        db.session.add(tank)
        db.session.flush()
        db.session.add(TankLevel(tank_id=tank.id, level_litres=28000.0, notes="[Sample] Initial tank level"))
        db.session.add(
            WaterInflow(
                tank_id=tank.id,
                source_type="municipal",
                expected_daily_litres=3000.0,
                status="expected",
                notes="Municipal morning supply",
            )
        )
        db.session.add(
            WaterInflow(
                tank_id=tank.id,
                source_type="borewell",
                expected_daily_litres=1500.0,
                status="expected",
                notes="Borewell evening pump",
            )
        )

    # 2. Admin account
    admin_user = User.query.filter_by(username="admin").first()
    if not admin_user:
        admin_user = User(
            username="admin",
            email="admin@aquapredict.local",
            full_name="Apartment Administrator",
            role="admin",
        )
        admin_user.set_password("Admin@123")
        db.session.add(admin_user)
        db.session.flush()

    # 3. 2 Blocks x 10 Flats = 20 Flats
    block_specs = [
        ("A", "Sunrise Tower - Block A"),
        ("B", "Lakeview Tower - Block B"),
    ]
    flats = []
    for b_name, b_desc in block_specs:
        blk = Block.query.filter_by(name=b_name).first()
        if not blk:
            blk = Block(name=b_name, description=b_desc)
            db.session.add(blk)
            db.session.flush()

        for idx in range(1, 11):
            floor = (idx - 1) // 2 + 1
            flat_num = f"{floor}0{1 if idx % 2 == 1 else 2}"
            fl = Flat.query.filter_by(block_id=blk.id, flat_number=flat_num).first()
            if not fl:
                occupants = rng.choice([1, 2, 2, 3, 3, 4, 4, 5])
                bedrooms = 1 if occupants == 1 else (2 if occupants <= 3 else 3)
                fl = Flat(
                    block_id=blk.id,
                    flat_number=flat_num,
                    floor=floor,
                    occupants=occupants,
                    bedrooms=bedrooms,
                    is_active=True,
                )
                db.session.add(fl)
                db.session.flush()
            flats.append(fl)

            # Resident login for every flat (demo: resident_a101, resident_b101, etc.)
            res_uname = f"resident_{b_name.lower()}{flat_num.lower()}"
            if not User.query.filter_by(username=res_uname).first():
                res_user = User(
                    username=res_uname,
                    email=f"{res_uname}@aquapredict.local",
                    full_name=f"Resident {b_name}-{flat_num}",
                    role="resident",
                    flat_id=fl.id,
                )
                res_user.set_password("Resident@123")
                db.session.add(res_user)

    # 4. Holidays (sample seasonal/festival days)
    for yr in range(start_d.year, end_d.year + 1):
        for mo, dy, name in [(1, 1, "New Year"), (8, 15, "Independence Day"), (10, 2, "Holiday"), (12, 25, "Christmas")]:
            hd = date(yr, mo, dy)
            if not Holiday.query.filter_by(holiday_date=hd).first():
                db.session.add(Holiday(holiday_date=hd, name=name))

    db.session.commit()

    # If sample readings already exist, avoid duplicating
    existing_sample_count = Reading.query.filter_by(is_sample=True).count()
    if existing_sample_count > 0:
        return {
            "status": "already_seeded",
            "sample_readings": existing_sample_count,
            "flats": len(flats),
        }

    # 5. Generate 560 days of daily readings + missing days + spikes
    # Define 6 deterministic unusual spikes near the end of the dataset
    spike_targets: Dict[Tuple[int, date], float] = {
        (flats[0].id, end_d - timedelta(days=5)): 1150.0,
        (flats[3].id, end_d - timedelta(days=4)): 1320.0,
        (flats[10].id, end_d - timedelta(days=3)): 980.0,
        (flats[14].id, end_d - timedelta(days=12)): 1250.0,
        (flats[0].id, end_d - timedelta(days=2)): 1090.0,
    }

    flat_readings = []
    common_readings = []

    flat_base_factors = {fl.id: rng.uniform(0.92, 1.12) for fl in flats}

    for day_offset in range(days):
        cur_d = start_d + timedelta(days=day_offset)
        doy = cur_d.timetuple().tm_yday
        # Seasonal curve peaking in warm summer months (~May/June)
        seasonal_mult = 1.0 + 0.16 * math.sin(2.0 * math.pi * (doy - 60) / 365.25)
        # Weekend higher usage
        wd = cur_d.weekday()
        weekend_mult = 1.14 if wd in (5, 6) else (1.04 if wd == 4 else 0.97)
        holiday_bonus = 45.0 if (cur_d.month, cur_d.day) in {(1, 1), (8, 15), (10, 2), (12, 25)} else 0.0

        for fl in flats:
            # ~3.5% missing readings (never filled as zero!)
            if (fl.id, cur_d) not in spike_targets and rng.random() < 0.035:
                continue

            base = (115.0 * fl.occupants + 35.0 * fl.bedrooms) * flat_base_factors[fl.id]
            litres = base * seasonal_mult * weekend_mult + holiday_bonus + rng.gauss(0.0, 22.0)
            litres = max(60.0, round(litres, 1))

            is_spike = (fl.id, cur_d) in spike_targets
            if is_spike:
                litres = spike_targets[(fl.id, cur_d)]

            flat_readings.append(
                Reading(
                    flat_id=fl.id,
                    reading_date=cur_d,
                    consumption_litres=litres,
                    is_sample=True,
                    is_fault_excluded=False,
                    notes="[Sample] Unusual spike" if is_spike else "[Sample] Generated daily reading",
                    created_by_id=admin_user.id,
                    updated_by_id=admin_user.id,
                )
            )

        # Common area readings (garden, cleaning, pool)
        garden_val = max(0.0, round(420.0 * seasonal_mult + (80.0 if wd in (2, 5) else 0.0) + rng.gauss(0, 25), 1))
        cleaning_val = max(0.0, round((360.0 if wd in (1, 4, 6) else 210.0) + rng.gauss(0, 18), 1))
        pool_val = max(0.0, round(300.0 * seasonal_mult + (110.0 if wd in (5, 6) else 0.0) + rng.gauss(0, 20), 1))

        for cat, val in [("garden", garden_val), ("cleaning", cleaning_val), ("pool", pool_val)]:
            common_readings.append(
                CommonAreaReading(
                    block_id=None,
                    category=cat,
                    reading_date=cur_d,
                    consumption_litres=val,
                    is_sample=True,
                    notes=f"[Sample] {cat} usage",
                    created_by_id=admin_user.id,
                    updated_by_id=admin_user.id,
                )
            )

    db.session.bulk_save_objects(flat_readings)
    db.session.bulk_save_objects(common_readings)
    db.session.commit()

    alerts_created = 0
    if train_demo_model:
        train_model_and_generate_forecasts(data_mode="sample_only", trained_by_id=admin_user.id)
        # Evaluate spike readings for alerts using prior-only predictions
        for (fid, sp_date) in spike_targets.keys():
            r = Reading.query.filter_by(flat_id=fid, reading_date=sp_date).first()
            if r and evaluate_reading_for_alert(r):
                alerts_created += 1
        db.session.commit()

    return {
        "status": "seeded",
        "days": days,
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "flats": len(flats),
        "flat_readings": len(flat_readings),
        "common_readings": len(common_readings),
        "alerts_created": alerts_created,
    }


if __name__ == "__main__":
    app = create_app()
    with app.app_context():
        summary = seed_database()
        print("AquaPredict seed complete:", summary)
