from app.extensions import db
from app.models import User
from services import auth_service
from tests.conftest import login, make_user


def test_register_creates_account_and_logs_in(client, app):
    r = client.post("/auth/register", data={"name": "Neha", "email": "neha@example.com", "password": "Secret123",
                                            "confirm_password": "Secret123"})
    assert r.status_code == 302 and "/dashboard" in r.headers["Location"]
    with app.app_context():
        user = db.session.execute(db.select(User).where(User.email == "neha@example.com")).scalar_one()
        assert user.password_hash != "Secret123" and user.check_password("Secret123")
        assert user.role == "user" and user.preferences is not None
    assert client.get("/dashboard/").status_code == 200


def test_register_rejects_duplicates_and_weak_passwords(client, user):
    dup = client.post("/auth/register", data={"name": "X", "email": "user@example.com", "password": "Secret123",
                                              "confirm_password": "Secret123"})
    assert b"already exists" in dup.data
    weak = client.post("/auth/register", data={"name": "X", "email": "x@example.com", "password": "12345678",
                                               "confirm_password": "12345678"})
    assert b"letters" in weak.data
    mismatch = client.post("/auth/register", data={"name": "X", "email": "x@example.com", "password": "Secret123",
                                                   "confirm_password": "Secret124"})
    assert b"do not match" in mismatch.data


def test_login_logout_and_protection(client, user):
    assert client.get("/dashboard/").status_code == 302  # requires login
    assert b"Invalid email or password" in client.post("/auth/login", data={"email": "user@example.com",
                                                                            "password": "wrong"}).data
    assert login(client).status_code == 302
    assert client.get("/dashboard/").status_code == 200
    assert client.post("/auth/logout").status_code == 302
    assert client.get("/dashboard/").status_code == 302


def test_login_redirect_blocks_open_redirect(client, user):
    r = client.post("/auth/login?next=https://evil.example/", data={"email": "user@example.com",
                                                                    "password": "Passw0rd!"})
    assert "evil.example" not in r.headers["Location"]


def test_deactivated_account_cannot_login(app, client):
    make_user(app, email="off@example.com", active=False)
    response = login(client, "off@example.com")
    assert response.status_code == 200 and b"deactivated" in response.data
    assert client.get("/dashboard/").status_code == 302


def test_password_reset_flow(app, client, user):
    with app.app_context():
        account = db.session.execute(db.select(User).where(User.email == "user@example.com")).scalar_one()
        raw = auth_service.issue_token(account, "reset", 2)
        db.session.commit()
    assert client.get(f"/auth/reset/{raw}").status_code == 200
    r = client.post(f"/auth/reset/{raw}", data={"password": "NewPass123", "confirm_password": "NewPass123"})
    assert r.status_code == 302
    assert login(client, password="NewPass123").status_code == 302
    # single use
    assert client.get(f"/auth/reset/{raw}").status_code == 302


def test_invalid_reset_token(client):
    assert client.get("/auth/reset/not-a-token").status_code == 302


def test_change_password_signs_out_other_sessions(app, user):
    a, b = app.test_client(), app.test_client()
    login(a)
    login(b)
    r = a.post("/auth/change-password", data={"current_password": "Passw0rd!", "new_password": "Another123",
                                              "confirm_password": "Another123"})
    assert r.status_code == 302
    assert a.get("/dashboard/").status_code == 200   # this browser stays signed in
    assert b.get("/dashboard/").status_code == 302   # the other session was invalidated


def test_change_password_requires_current(auth_client):
    r = auth_client.post("/auth/change-password", data={"current_password": "bad", "new_password": "Another123",
                                                        "confirm_password": "Another123"})
    assert b"incorrect" in r.data


def test_admin_area_is_enforced_on_the_server(auth_client, admin_client, client):
    assert client.get("/admin/").status_code == 302          # anonymous -> login
    assert auth_client.get("/admin/").status_code == 403      # normal user
    assert auth_client.get("/admin/users").status_code == 403
    assert auth_client.post("/admin/users/1/toggle").status_code == 403
    assert admin_client.get("/admin/").status_code == 200


def test_settings_and_profile_pages(auth_client):
    assert auth_client.get("/auth/profile").status_code == 200
    r = auth_client.post("/auth/settings", data={"reminder_minutes": "30", "deadline_reminder_hours": "12",
                                                 "email_notifications": "on"})
    assert r.status_code == 302
    assert b"30" in auth_client.get("/auth/settings").data
