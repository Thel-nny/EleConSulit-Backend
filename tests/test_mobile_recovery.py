"""Password recovery by SMS: adding a verified recovery mobile, then resetting with a texted code."""

import re
from datetime import datetime, timedelta, timezone

import pytest

from app.core import email as mailer
from app.core import sms
from app.core.clock import get_now
from app.main import app
from app.models import Role
from app.services.accounts import MAX_MOBILE_CODES_PER_DAY
from tests.conftest import PASSWORD, auth_header, login, make_user

START = datetime(2026, 12, 9, 2, 0, tzinfo=timezone.utc)
EMAIL = "juan@test.local"
MOBILE = "+639171234567"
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
def texts(monkeypatch):
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(sms, "send_sms", lambda to, message: sent.append((to, message)))
    return sent


@pytest.fixture
def emails(monkeypatch):
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(mailer, "send_email", lambda to, subject, body: sent.append((to, subject, body)))
    return sent


@pytest.fixture
def user(db):
    return make_user(db, EMAIL, Role.TENANT)


def code_in(message: str) -> str:
    match = re.search(r"\b(\d{6})\b", message)
    assert match, message
    return match.group(1)


def add_mobile(client, headers, texts, typed: str = "0917 123 4567") -> None:
    assert client.post("/v1/me/mobile", json={"mobile": typed}, headers=headers).status_code == 204
    code = code_in(texts[-1][1])
    assert client.post("/v1/me/mobile/verify", json={"code": code}, headers=headers).status_code == 204


# ---- Adding a recovery mobile ------------------------------------------------------------


def test_mobile_is_saved_only_after_the_texted_code(client, user, clock, texts):
    headers = auth_header(client, EMAIL)
    assert client.post("/v1/me/mobile", json={"mobile": "0917-123-4567"}, headers=headers).status_code == 204
    assert texts[0][0] == MOBILE
    assert client.get("/v1/me", headers=headers).json()["mobile"] is None  # not yet

    code = code_in(texts[0][1])
    assert client.post("/v1/me/mobile/verify", json={"code": code}, headers=headers).status_code == 204
    assert client.get("/v1/me", headers=headers).json()["mobile"] == MOBILE


def test_wrong_mobile_code_is_refused(client, user, clock, texts):
    headers = auth_header(client, EMAIL)
    client.post("/v1/me/mobile", json={"mobile": MOBILE}, headers=headers)
    wrong = "000000" if code_in(texts[0][1]) != "000000" else "111111"
    r = client.post("/v1/me/mobile/verify", json={"code": wrong}, headers=headers)
    assert r.status_code == 400
    assert client.get("/v1/me", headers=headers).json()["mobile"] is None


@pytest.mark.parametrize("typed", ["0817 123 4567", "12345", "+1 917 123 4567"])
def test_non_philippine_mobile_is_422(client, user, clock, texts, typed):
    r = client.post("/v1/me/mobile", json={"mobile": typed}, headers=auth_header(client, EMAIL))
    assert r.status_code == 422
    assert texts == []


def test_number_of_another_account_is_409(client, db, user, clock, texts):
    add_mobile(client, auth_header(client, EMAIL), texts)
    make_user(db, "maria@test.local", Role.TENANT)
    r = client.post("/v1/me/mobile", json={"mobile": MOBILE}, headers=auth_header(client, "maria@test.local"))
    assert r.status_code == 409


def test_mobile_codes_are_rate_limited(client, user, clock, texts):
    headers = auth_header(client, EMAIL)
    assert client.post("/v1/me/mobile", json={"mobile": MOBILE}, headers=headers).status_code == 204
    r = client.post("/v1/me/mobile", json={"mobile": MOBILE}, headers=headers)
    assert r.status_code == 429 and r.headers["Retry-After"] == "60"

    for _ in range(MAX_MOBILE_CODES_PER_DAY - 1):
        clock.advance(seconds=61)
        assert client.post("/v1/me/mobile", json={"mobile": MOBILE}, headers=headers).status_code == 204
    clock.advance(seconds=61)
    r = client.post("/v1/me/mobile", json={"mobile": MOBILE}, headers=headers)
    assert r.status_code == 429 and "tomorrow" in r.json()["detail"]
    assert len(texts) == MAX_MOBILE_CODES_PER_DAY


def test_unverified_email_cannot_add_a_mobile(client, db, clock, texts):
    make_user(db, "new@test.local", Role.TENANT, verified=False)
    r = client.post("/v1/me/mobile", json={"mobile": MOBILE}, headers=auth_header(client, "new@test.local"))
    assert r.status_code == 403


def test_remove_mobile(client, user, clock, texts):
    headers = auth_header(client, EMAIL)
    add_mobile(client, headers, texts)
    assert client.delete("/v1/me/mobile", headers=headers).status_code == 204
    assert client.get("/v1/me", headers=headers).json()["mobile"] is None


# ---- Password reset by SMS ---------------------------------------------------------------


def test_reset_with_texted_code(client, user, clock, texts, emails):
    add_mobile(client, auth_header(client, EMAIL), texts)

    assert client.post("/v1/auth/forgot-password", json={"mobile": "09171234567"}).status_code == 204
    assert emails == []  # sent by SMS only
    to, message = texts[-1]
    assert to == MOBILE and "reset" in message

    r = client.post(
        "/v1/auth/reset-password",
        json={"mobile": "+63 917 123 4567", "code": code_in(message), "new_password": NEW_PASSWORD},
    )
    assert r.status_code == 200 and r.json()["access_token"]
    assert login(client, EMAIL, NEW_PASSWORD).status_code == 200
    assert login(client, EMAIL, PASSWORD).status_code == 401


def test_wrong_texted_code_cannot_reset(client, user, clock, texts):
    add_mobile(client, auth_header(client, EMAIL), texts)
    client.post("/v1/auth/forgot-password", json={"mobile": MOBILE})
    real = code_in(texts[-1][1])
    wrong = "000000" if real != "000000" else "111111"

    r = client.post("/v1/auth/reset-password", json={"mobile": MOBILE, "code": wrong, "new_password": NEW_PASSWORD})
    assert r.status_code == 400
    assert login(client, EMAIL, PASSWORD).status_code == 200  # password unchanged


def test_unknown_mobile_gets_204_and_no_text(client, user, clock, texts):
    assert client.post("/v1/auth/forgot-password", json={"mobile": "09998887777"}).status_code == 204
    assert texts == []


def test_unverified_number_cannot_receive_reset_codes(client, user, clock, texts):
    """A number that was only typed in (code never entered) is not a recovery mobile."""
    client.post("/v1/me/mobile", json={"mobile": MOBILE}, headers=auth_header(client, EMAIL))
    texts.clear()
    assert client.post("/v1/auth/forgot-password", json={"mobile": MOBILE}).status_code == 204
    assert texts == []


def test_sms_reset_does_not_verify_the_email(client, db, clock, texts):
    """Only a code that reached the inbox proves the email address."""
    user = make_user(db, EMAIL, Role.TENANT, verified=False)
    user.mobile = MOBILE  # as if verified earlier
    db.commit()
    client.post("/v1/auth/forgot-password", json={"mobile": MOBILE})
    r = client.post(
        "/v1/auth/reset-password",
        json={"mobile": MOBILE, "code": code_in(texts[-1][1]), "new_password": NEW_PASSWORD},
    )
    assert r.status_code == 200
    me = client.get("/v1/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"}).json()
    assert me["email_verified"] is False


@pytest.mark.parametrize(
    "body",
    [{}, {"email": EMAIL, "mobile": MOBILE}],
    ids=["neither", "both"],
)
def test_recovery_needs_exactly_one_contact(client, body):
    assert client.post("/v1/auth/forgot-password", json=body).status_code == 422
