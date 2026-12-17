"""Shared test fixtures. Tests use in-memory SQLite, so no Postgres is needed."""

from collections.abc import Iterator
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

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


def auth_header(client: TestClient, email: str) -> dict[str, str]:
    token = login(client, email).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}
