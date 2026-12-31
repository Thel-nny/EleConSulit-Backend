"""Shared test fixtures. Tests use in-memory SQLite, so no Postgres is needed."""

import re
from collections.abc import Iterator
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import email as mailer
from app.core.security import hash_password
from app.db import Base, get_db
from app.main import app
from app.models import Role, User
from app.services.login_limit import login_limiter

PASSWORD = "correct-horse"


@pytest.fixture(autouse=True)
def _fresh_login_limiter() -> Iterator[None]:
    """The login limiter lives in memory: start every test with no failed sign-ins."""
    login_limiter.clear()
    yield
    login_limiter.clear()


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    # SQLite ignores foreign keys unless told otherwise. Postgres always enforces them,
    # so without this a wrong insert order passes here and fails in production.
    @event.listens_for(engine, "connect")
    def _enforce_foreign_keys(dbapi_connection, _record) -> None:
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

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


def make_user(
    db: Session, email: str, role: Role, active: bool = True, verified: bool = True
) -> User:
    user = User(
        email=email,
        password_hash=hash_password(PASSWORD),
        first_name="Test",
        last_name=role.value.title(),
        role=role,
        is_active=active,
        email_verified_at=datetime.now(timezone.utc) if verified else None,
    )
    db.add(user)
    db.commit()
    return user


def login(client: TestClient, email: str, password: str = PASSWORD):
    return client.post("/v1/auth/login", json={"email": email, "password": password})


def password_only_header(client: TestClient, email: str) -> dict[str, str]:
    """Signed in with the password only: no admin second factor."""
    token = login(client, email).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def admin_code(client: TestClient, headers: dict[str, str]) -> str:
    """Asks for the admin sign-in code and returns it from the captured email."""
    sent: list[str] = []
    with patch.object(mailer, "send_email", lambda to, subject, body: sent.append(body)):
        assert client.post("/v1/auth/admin/send-code", headers=headers).status_code == 204
    return re.search(r"\b(\d{6})\b", sent[-1]).group(1)


def auth_header(client: TestClient, email: str) -> dict[str, str]:
    """Signed in as a user would be: administrators also enter their emailed code.

    An admin's verified sign-in is kept for the rest of the test, like a browser
    session, because a new code can only be sent once a minute.
    """
    signed_in: dict[str, dict[str, str]] = client.__dict__.setdefault("admin_sessions", {})
    if email in signed_in:
        return signed_in[email]
    headers = password_only_header(client, email)
    if client.get("/v1/me", headers=headers).json()["role"] != Role.ADMIN.value:
        return headers
    res = client.post(
        "/v1/auth/admin/verify-code", json={"code": admin_code(client, headers)}, headers=headers
    )
    signed_in[email] = {"Authorization": f"Bearer {res.json()['access_token']}"}
    return signed_in[email]
