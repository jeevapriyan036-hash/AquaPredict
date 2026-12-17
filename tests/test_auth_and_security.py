from aquapredict.models import Flat, User
from tests.conftest import extract_csrf, login


def test_passwords_are_salted_hashes(app):
    with app.app_context():
        admin = User.query.filter_by(username="admin").first()
        assert admin.password_hash != "Admin@123"
        assert "Admin@123" not in admin.password_hash
        assert admin.password_hash.startswith("pbkdf2:sha256:")
        assert admin.check_password("Admin@123")
        assert not admin.check_password("wrong-password")


def test_csrf_enforced_on_post(client):
    resp = client.post("/login", data={"username": "admin", "password": "Admin@123"})
    assert resp.status_code == 400


def test_unauthenticated_redirects_to_login(client):
    resp = client.get("/admin/dashboard")
    assert resp.status_code == 302
    assert "/login" in resp.location

    resp2 = client.get("/resident/dashboard")
    assert resp2.status_code == 302
    assert "/login" in resp2.location


def test_resident_cannot_access_admin_or_other_flat_data(app, client):
    login(client, "res_a101", "Resident@123")

    # Resident blocked from admin pages & admin API
    assert client.get("/admin/dashboard").status_code == 403
    assert client.get("/admin/readings").status_code == 403
    assert client.get("/api/admin/charts").status_code == 403

    with app.app_context():
        own_flat = Flat.query.filter_by(flat_number="101").first()
        other_flat = Flat.query.filter_by(flat_number="102").first()
        own_id = own_flat.id
        other_id = other_flat.id

    # Resident can access own flat
    assert client.get("/resident/dashboard").status_code == 200
    assert client.get(f"/api/flats/{own_id}/summary").status_code == 200

    # Resident strictly blocked (403) from other flat via query param or API
    assert client.get(f"/resident/dashboard?flat_id={other_id}").status_code == 403
    assert client.get(f"/resident/reports?flat_id={other_id}").status_code == 403
    assert client.get(f"/resident/reports/export?flat_id={other_id}&format=csv").status_code == 403
    assert client.get(f"/api/flats/{other_id}/summary").status_code == 403
    assert client.get(f"/api/resident/charts?flat_id={other_id}").status_code == 403
