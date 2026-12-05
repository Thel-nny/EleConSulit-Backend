"""Auth tests. Fixtures (db, client) live in conftest.py."""

from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import Depends

from app.core.config import settings
from app.core.deps import require_role
from app.main import app
from app.models import Role, User
from tests.conftest import login, make_user

def test_login_and_me_returns_role_from_database(client, db):
    make_user(db, "landlord@test.local", Role.LANDLORD)

    res = login(client, "  Landlord@Test.local ")  # trimmed + case-insensitive
    assert res.status_code == 200
    body = res.json()
    assert body["token_type"] == "bearer"

    me = client.get("/v1/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200
    assert me.json()["role"] == "LANDLORD"
    assert me.json()["display_name"] == "Test Landlord"


def test_wrong_password_and_unknown_email_look_the_same(client, db):
    make_user(db, "tenant@test.local", Role.TENANT)
    wrong_pw = login(client, "tenant@test.local", "nope")
    unknown = login(client, "nobody@test.local")
    assert wrong_pw.status_code == unknown.status_code == 401
    assert wrong_pw.json() == unknown.json()


def test_inactive_user_cannot_log_in(client, db):
    make_user(db, "old@test.local", Role.TENANT, active=False)
    assert login(client, "old@test.local").status_code == 401


@pytest.mark.parametrize(
    "header",
    [None, "Bearer not-a-jwt", "Basic abc"],
)
def test_me_rejects_missing_or_bad_token(client, header):
    headers = {"Authorization": header} if header else {}
    assert client.get("/v1/me", headers=headers).status_code == 401


def test_me_rejects_expired_token(client, db):
    user = make_user(db, "exp@test.local", Role.TENANT)
    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    token = jwt.encode(
        {"sub": str(user.user_id), "iat": past - timedelta(hours=1), "exp": past},
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )
    assert client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_deactivated_after_login_is_rejected(client, db):
    user = make_user(db, "gone@test.local", Role.TENANT)
    token = login(client, "gone@test.local").json()["access_token"]
    user.is_active = False
    db.commit()
    assert client.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_require_role_blocks_other_roles(client, db):
    @app.get("/_test/landlord-only")
    def landlord_only(user: User = Depends(require_role(Role.LANDLORD))):
        return {"ok": True}

    try:
        make_user(db, "l@test.local", Role.LANDLORD)
        make_user(db, "t@test.local", Role.TENANT)
        l_token = login(client, "l@test.local").json()["access_token"]
        t_token = login(client, "t@test.local").json()["access_token"]

        ok = client.get("/_test/landlord-only", headers={"Authorization": f"Bearer {l_token}"})
        no = client.get("/_test/landlord-only", headers={"Authorization": f"Bearer {t_token}"})
        assert ok.status_code == 200
        assert no.status_code == 403
    finally:
        app.router.routes[:] = [
            r for r in app.router.routes if getattr(r, "path", "") != "/_test/landlord-only"
        ]
