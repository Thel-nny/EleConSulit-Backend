import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.core.config import settings

# bcrypt only uses the first 72 bytes; bcrypt 5 raises instead of silently truncating.
MAX_PASSWORD_BYTES = 72

# Compared against when the email does not exist, so a wrong email takes as long
# as a wrong password (does not reveal which emails are registered).
_DUMMY_HASH = bcrypt.hashpw(b"timing-equaliser", bcrypt.gensalt()).decode()


def hash_password(password: str) -> str:
    data = password.encode()
    if len(data) > MAX_PASSWORD_BYTES:
        raise ValueError("Password is too long")
    return bcrypt.hashpw(data, bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str | None) -> bool:
    data = password.encode()
    if len(data) > MAX_PASSWORD_BYTES:
        return False
    return bcrypt.checkpw(data, (password_hash or _DUMMY_HASH).encode()) and password_hash is not None


def create_access_token(user_id: uuid.UUID, *, second_factor: bool = False) -> str:
    """second_factor: the emailed admin code was checked (required for admin access)."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_expire_minutes),
        "mfa": second_factor,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


@dataclass(frozen=True)
class TokenClaims:
    user_id: uuid.UUID
    issued_at: int  # "iat": Unix seconds, rounded down by PyJWT
    second_factor: bool = False  # "mfa": made after the admin's emailed code was checked


def decode_access_token(token: str) -> TokenClaims | None:
    """Returns who the token is for and when it was made, or None if it is invalid or expired."""
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "exp", "iat"]},
        )
        return TokenClaims(
            user_id=uuid.UUID(payload["sub"]),
            issued_at=int(payload["iat"]),
            second_factor=payload.get("mfa") is True,
        )
    except (jwt.PyJWTError, ValueError, TypeError):
        return None


def issued_before(claims: TokenClaims, moment: datetime) -> bool:
    """True if the token was made before `moment` (e.g. a password reset).

    "iat" has whole seconds only, so compare whole seconds: a token made in the same
    second as the reset (the new one handed out by the reset itself) still counts as after.
    """
    return claims.issued_at < int(moment.timestamp())
