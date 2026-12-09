"""Forgot password: emailed 6-digit code, new password, sign-out everywhere."""

import re
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.core import email as mailer
from app.core.clock import get_now
from app.core.config import settings
from app.main import app
from app.models import Role
from tests.conftest import PASSWORD, login, make_user

START = datetime(2026, 12, 8, 2, 0, tzinfo=timezone.utc)
EMAIL = "juan@test.local"
NEW_PASSWORD = "brand-new-pw"


class Clock:
    def __init__(self) -> None:
        self.now = START

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock():
    c = Clock()
    app.dependency_overrides[get_now] = lambda: c.now
    yield c
    app.dependency_overrides.pop(get_now, None)


@pytest.fixture
def outbox(monkeypatch):
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, body: sent.append((to, subject, body)))
    return sent


@pytest.fixture
def user(db):
    return make_user(db, EMAIL, Role.TENANT)


def code_from(mail: tuple[str, str, str]) -> str:
    return re.search(r"\b(\d{6})\b", mail[2]).group(1)


def forgot(client, email=EMAIL):
    return client.post("/v1/auth/forgot-password", json={"email": email})


def reset(client, code, email=EMAIL, new_password=NEW_PASSWORD):
    return client.post(
        "/v1/auth/reset-password", json={"email": email, "code": code, "new_password": new_password}
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_reset_changes_the_password_and_logs_in(client, user, clock, outbox):
    assert forgot(client, "  JUAN@test.local ").status_code == 204
    assert len(outbox) == 1 and outbox[0][0] == EMAIL and "reset" in outbox[0][1].lower()

    res = reset(client, code_from(outbox[0]))
    assert res.status_code == 200
    assert client.get("/v1/me", headers=bearer(res.json()["access_token"])).status_code == 200

    assert login(client, EMAIL, PASSWORD).status_code == 401
    assert login(client, EMAIL, NEW_PASSWORD).status_code == 200


def test_unknown_email_gets_the_same_answers_and_no_email(client, user, clock, outbox):
    assert forgot(client, "nobody@test.local").status_code == 204
    assert outbox == []

    # Resetting can't tell anyone whether an email has an account either: an unknown
    # email, a real account with no code, and a real account with a wrong code all
    # get the exact same answer.
    unknown = reset(client, "123456", email="nobody@test.local")
    no_code = reset(client, "123456")
    forgot(client)
    right = code_from(outbox[-1])
    wrong = reset(client, "000000" if right != "000000" else "111111")
    assert unknown.status_code == no_code.status_code == wrong.status_code == 400
    assert unknown.json() == no_code.json() == wrong.json()


def test_reset_signs_out_older_sessions(client, user, clock, outbox):
    # A token made a minute ago, e.g. on a phone that was stolen.
    old = jwt.encode(
        {
            "sub": str(user.user_id),
            "iat": datetime.now(timezone.utc) - timedelta(minutes=1),
            "exp": datetime.now(timezone.utc) + timedelta(hours=1),
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    assert client.get("/v1/me", headers=bearer(old)).status_code == 200

    forgot(client)
    new = reset(client, code_from(outbox[-1])).json()["access_token"]

    assert client.get("/v1/me", headers=bearer(old)).status_code == 401
    assert client.get("/v1/me", headers=bearer(new)).status_code == 200


def test_wrong_code_five_times_locks_it(client, user, clock, outbox):
    forgot(client)
    right = code_from(outbox[-1])
    wrong = "000000" if right != "000000" else "111111"
    for _ in range(5):
        assert reset(client, wrong).status_code == 400
    assert reset(client, right).status_code == 400  # even the right code is refused now
    assert login(client, EMAIL, PASSWORD).status_code == 200  # password unchanged


def test_code_expires_after_15_minutes(client, user, clock, outbox):
    forgot(client)
    clock.advance(minutes=15, seconds=1)
    assert reset(client, code_from(outbox[-1])).status_code == 400
    assert login(client, EMAIL, PASSWORD).status_code == 200  # password unchanged


def test_asking_again_waits_60_seconds_then_replaces_the_code(client, user, clock, outbox):
    forgot(client)
    first = code_from(outbox[-1])
    assert forgot(client).status_code == 204 and len(outbox) == 1  # too soon: nothing sent

    clock.advance(seconds=61)
    forgot(client)
    assert len(outbox) == 2
    second = code_from(outbox[-1])
    if first != second:
        assert reset(client, first).status_code == 400  # the old code was cancelled
    assert reset(client, second).status_code == 200


def test_short_password_is_refused(client, user, clock, outbox):
    forgot(client)
    assert reset(client, code_from(outbox[-1]), new_password="short").status_code == 422


def test_reset_code_does_not_cancel_a_signup_code_and_verifies_email(client, db, clock, outbox):
    make_user(db, EMAIL, Role.LANDLORD, verified=False)
    token = login(client, EMAIL, PASSWORD).json()["access_token"]
    clock.advance(seconds=61)
    client.post("/v1/auth/resend-verification", headers=bearer(token))
    signup_code = code_from(outbox[-1])

    forgot(client)  # a reset code, in its own table
    res = client.post("/v1/auth/verify-email", json={"code": signup_code}, headers=bearer(token))
    assert res.status_code == 204


def test_reset_proves_the_email_for_unverified_users(client, db, clock, outbox):
    make_user(db, EMAIL, Role.TENANT, verified=False)
    forgot(client)
    token = reset(client, code_from(outbox[-1])).json()["access_token"]
    assert client.get("/v1/me", headers=bearer(token)).json()["email_verified"] is True
