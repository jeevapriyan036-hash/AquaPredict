from datetime import date, timedelta
import io

from aquapredict.extensions import db
from aquapredict.models import CommonAreaReading, Flat, Reading, ReadingAuditLog
from aquapredict.services.monitoring import get_admin_dashboard_summary
from tests.conftest import extract_csrf, login


def test_reject_negative_and_duplicate_readings_and_audit_log(app, client):
    login(client, "admin", "Admin@123")
    page = client.get("/admin/readings")
    token = extract_csrf(page.data)

    with app.app_context():
        flat = Flat.query.filter_by(flat_number="101").first()
        flat_id = flat.id

    today = date.today().isoformat()

    # Negative rejected
    resp_neg = client.post(
        "/admin/readings",
        data={
            "csrf_token": token,
            "action": "add_reading",
            "flat_id": flat_id,
            "reading_date": today,
            "consumption_litres": "-50",
        },
        follow_redirects=True,
    )
    assert b"cannot be negative" in resp_neg.data
    with app.app_context():
        assert Reading.query.count() == 0

    # Valid entry succeeds and updates dashboard
    resp_ok = client.post(
        "/admin/readings",
        data={
            "csrf_token": token,
            "action": "add_reading",
            "flat_id": flat_id,
            "reading_date": today,
            "consumption_litres": "410",
            "notes": "Morning read",
        },
        follow_redirects=True,
    )
    assert b"Reading saved" in resp_ok.data

    # Duplicate flat-date rejected
    resp_dup = client.post(
        "/admin/readings",
        data={
            "csrf_token": token,
            "action": "add_reading",
            "flat_id": flat_id,
            "reading_date": today,
            "consumption_litres": "420",
        },
        follow_redirects=True,
    )
    assert b"Duplicate entry rejected" in resp_dup.data

    with app.app_context():
        r = Reading.query.first()
        assert r.consumption_litres == 410.0
        r_id = r.id

    # Edit reading -> audit logged
    client.post(
        "/admin/readings",
        data={
            "csrf_token": token,
            "action": "edit_reading",
            "reading_id": r_id,
            "consumption_litres": "435",
            "reason": "Corrected meter digit",
        },
        follow_redirects=True,
    )
    with app.app_context():
        r = Reading.query.get(r_id)
        assert r.consumption_litres == 435.0
        logs = ReadingAuditLog.query.order_by(ReadingAuditLog.id.asc()).all()
        assert len(logs) == 2
        assert logs[1].action == "update"
        assert logs[1].old_value == 410.0
        assert logs[1].new_value == 435.0
        assert logs[1].changed_by_username == "admin"

    # Delete reading -> audit logged
    client.post(
        "/admin/readings",
        data={
            "csrf_token": token,
            "action": "delete_reading",
            "reading_id": r_id,
            "reason": "Test cleanup",
        },
        follow_redirects=True,
    )
    with app.app_context():
        assert Reading.query.count() == 0
        del_log = ReadingAuditLog.query.order_by(ReadingAuditLog.id.desc()).first()
        assert del_log.action == "delete"
        assert del_log.old_value == 435.0
        assert del_log.new_value is None


def test_csv_import_and_dashboard_no_reading_yet_and_common_areas(app, client):
    login(client, "admin", "Admin@123")

    # Before today's data is entered, dashboard shows "No reading yet"
    dash_before = client.get("/admin/dashboard")
    assert b"No reading yet" in dash_before.data

    page = client.get("/admin/readings")
    token = extract_csrf(page.data)

    today = date.today()
    yesterday = today - timedelta(days=1)
    csv_body = (
        "flat,date,consumption_litres,notes\n"
        f"A-101,{today.isoformat()},380,ok\n"
        f"A-102,{today.isoformat()},-20,invalid negative\n"
        f"A-101,{today.isoformat()},390,duplicate\n"
        f"A-102,{yesterday.isoformat()},295,yesterday\n"
    ).encode("utf-8")

    resp = client.post(
        "/admin/readings",
        data={
            "csrf_token": token,
            "action": "import_csv",
            "csv_file": (io.BytesIO(csv_body), "readings.csv"),
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert b"Imported 2 reading(s)" in resp.data
    assert b"Skipped 2 invalid row(s)" in resp.data

    # Add common-area reading for today
    client.post(
        "/admin/readings",
        data={
            "csrf_token": token,
            "action": "add_common_area",
            "category": "garden",
            "reading_date": today.isoformat(),
            "consumption_litres": "120",
        },
        follow_redirects=True,
    )

    # Dashboard now updates with building total = flats (380) + common area (120) = 500 L
    dash_after = client.get("/admin/dashboard")
    assert b"500.0 L" in dash_after.data

    with app.app_context():
        summary = get_admin_dashboard_summary(today=today)
        assert summary["has_today_reading"] is True
        assert summary["today_total"] == 500.0
        # Missing readings are NOT treated as zero; completeness tracks recorded/expected
        assert summary["month_completeness"]["completeness_pct"] < 100.0
