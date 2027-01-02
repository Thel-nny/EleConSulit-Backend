"""Administrators need the emailed sign-in code before any data opens."""

from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.core.clock import get_now
from app.models import AdminLoginCode, AuditLog, Role, User
from app.services.accounts import MAX_ADMIN_CODES_PER_DAY
from tests.conftest import admin_code, auth_header, make_user, password_only_header

ADMIN = "admin@test.local"
ADMIN_ONLY = "/v1/admin/audit-logs"


@pytest.fixture
def users(db):
    make_user(db, ADMIN, Role.ADMIN)
    make_user(db, "landlord@test.local", Role.LANDLORD)
    make_user(db, "tenant@test.local", Role.TENANT)


def verify(client, headers, code):
    return client.post("/v1/auth/admin/verify-code", json={"code": code}, headers=headers)


def wrong(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


def test_password_alone_opens_nothing(client, users):
    headers = password_only_header(client, ADMIN)
    res = client.get(ADMIN_ONLY, headers=headers)
    assert res.status_code == 403
    assert res.json()["detail"] == "Two-factor verification required"
    # Shared endpoints that admins may read are closed too.
    assert client.get("/v1/units/00000000-0000-0000-0000-000000000000/readings", headers=headers).status_code == 403
    # /v1/me still answers, so the site knows to ask for the code.
    assert client.get("/v1/me", headers=headers).json()["role"] == "ADMIN"


def test_code_is_emailed_and_opens_admin_access(client, users):
    headers = password_only_header(client, ADMIN)
    res = verify(client, headers, admin_code(client, headers))
    assert res.status_code == 200
    token = res.json()["access_token"]
    assert client.get(ADMIN_ONLY, headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_code_goes_to_the_admins_email(client, users, monkeypatch):
    from app.core import email as mailer

    sent = []
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, body: sent.append((to, subject)))
    client.post("/v1/auth/admin/send-code", headers=password_only_header(client, ADMIN))
    assert sent == [(ADMIN, "Your EleConSulit admin sign-in code")]


def test_wrong_code_is_refused_and_logged(client, users, db):
    headers = password_only_header(client, ADMIN)
    code = admin_code(client, headers)
    res = verify(client, headers, wrong(code))
    assert res.status_code == 400
    assert "access_token" not in res.json()
    actions = db.scalars(select(AuditLog.action)).all()
    assert actions == ["admin.second_factor_failed"]
    assert verify(client, headers, code).status_code == 200
    assert db.scalars(select(AuditLog.action).order_by(AuditLog.created_at)).all()[-1] == "admin.second_factor_verified"


def test_code_works_once(client, users):
    headers = password_only_header(client, ADMIN)
    code = admin_code(client, headers)
    assert verify(client, headers, code).status_code == 200
    assert verify(client, headers, code).status_code == 400


def test_expired_code_is_refused(client, users, db):
    headers = password_only_header(client, ADMIN)
    code = admin_code(client, headers)
    db.execute(update(AdminLoginCode).values(expires_at=get_now() - timedelta(seconds=1)))
    db.commit()
    res = verify(client, headers, code)
    assert res.status_code == 400
    assert "expired" in res.json()["detail"]


def test_too_many_wrong_tries_locks_the_code(client, users):
    headers = password_only_header(client, ADMIN)
    code = admin_code(client, headers)
    for _ in range(5):
        assert verify(client, headers, wrong(code)).status_code == 400
    res = verify(client, headers, code)
    assert res.status_code == 400
    assert "Too many tries" in res.json()["detail"]


def test_resend_waits_a_minute(client, users):
    headers = password_only_header(client, ADMIN)
    admin_code(client, headers)
    res = client.post("/v1/auth/admin/send-code", headers=headers)
    assert res.status_code == 429
    assert "Retry-After" in res.headers


def test_no_code_sent_means_no_access(client, users):
    res = verify(client, password_only_header(client, ADMIN), "123456")
    assert res.status_code == 400


@pytest.mark.parametrize("email", ["landlord@test.local", "tenant@test.local"])
def test_other_roles_cannot_use_admin_codes(client, users, email):
    headers = password_only_header(client, email)
    assert client.post("/v1/auth/admin/send-code", headers=headers).status_code == 403
    assert verify(client, headers, "123456").status_code == 403
    # And a landlord or tenant token never opens admin data.
    assert client.get(ADMIN_ONLY, headers=auth_header(client, email)).status_code == 403


def test_tenants_and_landlords_need_no_code(client, users):
    assert client.get("/v1/properties", headers=password_only_header(client, "landlord@test.local")).status_code == 200


def test_code_endpoints_need_a_login(client, users):
    assert client.post("/v1/auth/admin/send-code").status_code == 401
    assert client.post("/v1/auth/admin/verify-code", json={"code": "123456"}).status_code == 401


def test_signing_in_again_after_a_used_code_sends_a_new_one(client, users):
    headers = password_only_header(client, ADMIN)
    assert verify(client, headers, admin_code(client, headers)).status_code == 200
    # Signed out and back in within the minute: no wait, because no code is pending.
    headers = password_only_header(client, ADMIN)
    assert verify(client, headers, admin_code(client, headers)).status_code == 200


def sent_earlier(db, hours_ago: list[float]) -> None:
    """Adds used codes as if they were sent that many hours ago."""
    admin = db.scalar(select(User).where(User.email == ADMIN))
    now = get_now()
    for h in hours_ago:
        at = now - timedelta(hours=h)
        db.add(
            AdminLoginCode(
                user_id=admin.user_id,
                code_hash="x" * 64,
                expires_at=at + timedelta(minutes=15),
                created_at=at,
                used_at=at,
            )
        )
    db.commit()


def test_daily_code_limit(client, users, db):
    # The oldest of today's codes was sent 23 hours ago, so sending opens up in about an hour.
    sent_earlier(db, [23] + [2] * (MAX_ADMIN_CODES_PER_DAY - 1))
    res = client.post("/v1/auth/admin/send-code", headers=password_only_header(client, ADMIN))
    assert res.status_code == 429
    assert "Too many sign-in codes today" in res.json()["detail"]
    assert 3000 < int(res.headers["Retry-After"]) <= 3601


def test_codes_older_than_a_day_do_not_count(client, users, db):
    sent_earlier(db, [25] * MAX_ADMIN_CODES_PER_DAY + [2] * (MAX_ADMIN_CODES_PER_DAY - 1))
    headers = password_only_header(client, ADMIN)
    assert verify(client, headers, admin_code(client, headers)).status_code == 200
