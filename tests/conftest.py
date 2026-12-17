import re
import pytest

from config import TestConfig
from aquapredict import create_app
from aquapredict.extensions import db
from aquapredict.models import Block, Flat, User


@pytest.fixture
def app(tmp_path):
    class LocalTestConfig(TestConfig):
        MODEL_ARTIFACTS_DIR = str(tmp_path / "models")

    flask_app = create_app(LocalTestConfig)
    with flask_app.app_context():
        db.create_all()
        blk_a = Block(name="A", description="Block A")
        blk_b = Block(name="B", description="Block B")
        db.session.add_all([blk_a, blk_b])
        db.session.flush()

        flat_a1 = Flat(block_id=blk_a.id, flat_number="101", floor=1, occupants=3, bedrooms=2)
        flat_a2 = Flat(block_id=blk_a.id, flat_number="102", floor=1, occupants=2, bedrooms=2)
        flat_b1 = Flat(block_id=blk_b.id, flat_number="101", floor=1, occupants=4, bedrooms=3)
        db.session.add_all([flat_a1, flat_a2, flat_b1])
        db.session.flush()

        admin = User(username="admin", email="admin@test.local", full_name="Admin User", role="admin")
        admin.set_password("Admin@123")

        res1 = User(
            username="res_a101",
            email="a101@test.local",
            full_name="Resident A101",
            role="resident",
            flat_id=flat_a1.id,
        )
        res1.set_password("Resident@123")

        res2 = User(
            username="res_a102",
            email="a102@test.local",
            full_name="Resident A102",
            role="resident",
            flat_id=flat_a2.id,
        )
        res2.set_password("Resident@123")

        db.session.add_all([admin, res1, res2])
        db.session.commit()

        yield flask_app

        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


def extract_csrf(html_bytes: bytes) -> str:
    html = html_bytes.decode("utf-8", errors="replace")
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if not m:
        m = re.search(r'name="csrf-token"\s+content="([^"]+)"', html)
    assert m, "CSRF token not found in response HTML"
    return m.group(1)


def login(client, username: str, password: str):
    resp = client.get("/login")
    if resp.status_code == 302:
        # Already authenticated: follow redirect to grab CSRF token from page and log out first
        dash = client.get("/login", follow_redirects=True)
        token = extract_csrf(dash.data)
        client.post("/logout", data={"csrf_token": token}, follow_redirects=True)
        resp = client.get("/login")
    token = extract_csrf(resp.data)
    return client.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": token},
        follow_redirects=True,
    )
