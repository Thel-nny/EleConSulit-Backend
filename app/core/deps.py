from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.clock import as_utc
from app.core.security import TokenClaims, decode_access_token, issued_before
from app.db import get_db
from app.models import Role, User

bearer = HTTPBearer(auto_error=False)

DbSession = Annotated[Session, Depends(get_db)]


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_token_claims(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> TokenClaims:
    if credentials is None:
        raise _unauthorized()
    claims = decode_access_token(credentials.credentials)
    if claims is None:
        raise _unauthorized()
    return claims


Claims = Annotated[TokenClaims, Depends(get_token_claims)]


def get_current_user(db: DbSession, claims: Claims) -> User:
    # The role is always read from the database, never from the token or the app.
    user = db.get(User, claims.user_id)
    if user is None or not user.is_active:
        raise _unauthorized()
    # A password reset signs the account out everywhere: older tokens stop working.
    changed = user.password_changed_at
    if changed is not None and issued_before(claims, as_utc(changed)):
        raise _unauthorized()
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


SECOND_FACTOR_REQUIRED = "Two-factor verification required"


def get_verified_user(user: CurrentUser, claims: Claims) -> User:
    """Like CurrentUser, but also requires a verified email (403 otherwise), and for
    administrators a token made after their emailed sign-in code was checked.

    Use for every endpoint that returns real data. /v1/me, the verify-email endpoints
    and the admin code endpoints stay on CurrentUser, or nobody could get verified.
    """
    if user.email_verified_at is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Email not verified")
    if user.role == Role.ADMIN and not claims.second_factor:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=SECOND_FACTOR_REQUIRED)
    return user


VerifiedUser = Annotated[User, Depends(get_verified_user)]


def require_role(*roles: Role) -> Callable[[User], User]:
    """Use as a dependency: `user: User = Depends(require_role(Role.LANDLORD))`."""

    def checker(user: VerifiedUser) -> User:
        if user.role not in roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")
        return user

    return checker