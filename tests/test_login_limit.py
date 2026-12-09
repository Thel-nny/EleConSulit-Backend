"""Sign-in is refused with 429 after too many wrong passwords (services/login_limit.py)."""

from datetime import datetime, timedelta, timezone

import pytest

from app.core.clock import get_now
from app.main import app
from app.models import Role
from app.services.login_limit import MAX_FAILURES
from tests.conftest import login, make_user

START = datetime(2026, 12, 9, 2, 0, tzinfo=timezone.utc)
EMAIL = "tenant@test.local"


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


def fail_times(client, email: str, times: int) -> None:
    for _ in range(times):
        assert login(client, email, "wrong-password").status_code == 401


def test_locked_after_too_many_wrong_passwords(client, db, clock):
    make_user(db, EMAIL, Role.TENANT)
    fail_times(client, EMAIL, MAX_FAILURES)

    # Even the RIGHT password is refused while locked, so guessing can't continue.
    r = login(client, EMAIL)
    assert r.status_code == 429
    assert r.headers["Retry-After"] == str(15 * 60)
    assert r.json()["detail"] == (
        "Too many failed sign-in attempts. Please try again in 15 minutes"
    )
    assert "access_token" not in r.json()


def test_unlocks_after_the_window(client, db, clock):
    make_user(db, EMAIL, Role.TENANT)
    fail_times(client, EMAIL, MAX_FAILURES)

    clock.advance(minutes=14, seconds=30)
    r = login(client, EMAIL)
    assert r.status_code == 429
    assert r.headers["Retry-After"] == "30"
    assert r.json()["detail"].endswith("in 1 minute")

    clock.advance(seconds=30)
    assert login(client, EMAIL).status_code == 200


def test_success_resets_the_count(client, db, clock):
    make_user(db, EMAIL, Role.TENANT)
    fail_times(client, EMAIL, MAX_FAILURES - 1)
    assert login(client, EMAIL).status_code == 200

    fail_times(client, EMAIL, MAX_FAILURES - 1)  # would be locked if the count had stayed
    assert login(client, EMAIL).status_code == 200


def test_unknown_email_is_limited_the_same_way(client, clock):
    """A 429 must not reveal whether the email has an account."""
    fail_times(client, "nobody@test.local", MAX_FAILURES)
    assert login(client, "nobody@test.local").status_code == 429


def test_email_case_and_spaces_share_one_count(client, db, clock):
    make_user(db, EMAIL, Role.TENANT)
    fail_times(client, "  Tenant@Test.Local ", MAX_FAILURES)
    assert login(client, EMAIL).status_code == 429


def test_other_accounts_are_not_affected(client, db, clock):
    make_user(db, EMAIL, Role.TENANT)
    make_user(db, "landlord@test.local", Role.LANDLORD)
    fail_times(client, EMAIL, MAX_FAILURES)
    assert login(client, "landlord@test.local").status_code == 200
