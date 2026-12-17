from datetime import date, timedelta

from aquapredict.extensions import db
from aquapredict.models import Alert, Flat, Reading
from aquapredict.services.tips import get_conservation_tips_for_flat
from seed_sample_data import seed_database
from tests.conftest import login


def test_conservation_tips_rules_and_reasons(app):
    with app.app_context():
        flat = Flat.query.filter_by(flat_number="101").first()
        flat.occupants = 2
        today = date.today()

        # 20 historical days at 240 L/day, then last 7 days rising to 460 L/day (2 occupants -> > 150 L/occ/day & > 15% trend)
        for i in range(27, 7, -1):
            db.session.add(
                Reading(
                    flat_id=flat.id,
                    reading_date=today - timedelta(days=i),
                    consumption_litres=240.0,
                    is_sample=False,
                )
            )
        for i in range(6, -1, -1):
            db.session.add(
                Reading(
                    flat_id=flat.id,
                    reading_date=today - timedelta(days=i),
                    consumption_litres=500.0,
                    is_sample=False,
                )
            )
        # 2 recent alerts -> repeated alerts rule
        for d_off in (4, 1):
            db.session.add(
                Alert(
                    flat_id=flat.id,
                    alert_date=today - timedelta(days=d_off),
                    actual_litres=600.0,
                    predicted_litres=250.0,
                    excess_litres=350.0,
                    excess_pct=140.0,
                    status="new",
                    message="Test spike",
                )
            )
        db.session.commit()

        tips = get_conservation_tips_for_flat(flat, ref_date=today)
        rules = {t["rule"]: t for t in tips}
        assert "repeated_alerts" in rules
        assert "rising_weekly_trend" in rules
        assert "high_use_per_occupant" in rules
        assert all("Triggered because" in t["reason"] for t in tips)


def test_pdf_and_csv_exports_for_admin_and_resident(app, client):
    with app.app_context():
        flat = Flat.query.filter_by(flat_number="101").first()
        today = date.today()
        db.session.add(
            Reading(
                flat_id=flat.id,
                reading_date=today - timedelta(days=1),
                consumption_litres=320.0,
                is_sample=True,
            )
        )
        db.session.commit()

    # Admin exports
    login(client, "admin", "Admin@123")
    for rtype in ("consumption", "comparison", "accuracy", "alerts_tank"):
        csv_resp = client.get(f"/admin/reports/export?report_type={rtype}&format=csv")
        assert csv_resp.status_code == 200
        assert "text/csv" in csv_resp.content_type
        assert len(csv_resp.data) > 10

        pdf_resp = client.get(f"/admin/reports/export?report_type={rtype}&format=pdf")
        assert pdf_resp.status_code == 200
        assert pdf_resp.content_type == "application/pdf"
        assert pdf_resp.data.startswith(b"%PDF-")

    # Resident exports own data only
    login(client, "res_a101", "Resident@123")
    res_csv = client.get("/resident/reports/export?report_type=consumption&format=csv")
    assert res_csv.status_code == 200
    assert b"Sample" in res_csv.data

    res_pdf = client.get("/resident/reports/export?report_type=consumption&format=pdf")
    assert res_pdf.status_code == 200
    assert res_pdf.data.startswith(b"%PDF-")


def test_sample_data_generator_18_months_and_flagged(app):
    with app.app_context():
        # Clear any non-sample test data and run seeder without training for speed
        summary = seed_database(days=560, seed=42, train_demo_model=False)
        assert summary["status"] == "seeded"
        assert summary["days"] >= 540
        assert summary["flats"] >= 20
        assert Reading.query.filter_by(is_sample=True).count() > 10000
        assert Reading.query.filter_by(is_sample=False).count() == 0
