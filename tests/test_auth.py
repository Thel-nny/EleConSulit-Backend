"""Auth tests. Use an in-memory SQLite database, so no Postgres is needed."""

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.deps import require_role
from app.core.security import hash_password
from app.db import Base, get_db
from app.main import app
from app.models import Role, User

PASSWORD = "correct-horse"


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine, expire_on_commit=False)
    with TestSession() as session:
        yield session
    engine.dispose()


@pytest.fixture
def client(db: Session) -> Iterator[TestClient]:
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def make_user(db: Session, email: str, role: Role, active: bool = True) -> User:
    user = User(
        email=email,
        password_hash=hash_password(PASSWORD),
        first_name="Test",
        last_name=role.value.title(),
        role=role,
        is_active=active,
    )
    db.add(user)
    db.commit()
    return user


def login(client: TestClient, email: str, password: str = PASSWORD):
    return client.post("/v1/auth/login", json={"email": email, "password": password})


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
