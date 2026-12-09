"""Creating accounts and verifying email addresses. Shared by every sign-up flow."""

import enum
import uuid
from datetime import datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import as_utc
from app.core.codes import generate_email_code, hash_code, verify_code
from app.core.security import hash_password
from app.models import EmailVerification, Role, User

EMAIL_CODE_TTL = timedelta(minutes=15)
MAX_EMAIL_CODE_ATTEMPTS = 5
RESEND_COOLDOWN = timedelta(seconds=60)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def create_account(
    db: Session,
    *,
    first_name: str,
    last_name: str,
    email: str,
    password: str,
    role: Role,
) -> User:
    """Inserts an unverified user (flushed, not committed). 409 if the email is taken.

    The role always comes from the calling endpoint, never from the request body.
    """
    taken = HTTPException(status.HTTP_409_CONFLICT, "This email already has an account")
    email = normalize_email(email)
    if db.scalar(select(User.user_id).where(User.email == email)) is not None:
        raise taken
    try:
        password_hash = hash_password(password)
    except ValueError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Password is too long"
        ) from None

    user = User(
        user_id=uuid.uuid4(),
        email=email,
        password_hash=password_hash,
        first_name=first_name.strip(),
        last_name=last_name.strip(),
        role=role,
        email_verified_at=None,
    )
    db.add(user)
    # Flush now so the users row exists before rows that point to it (email codes,
    # join requests), and so a sign-up with the same email at the same moment fails
    # HERE as a 409. Later IntegrityErrors are real bugs and must not look like 409s.
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise taken from None
    return user


def issue_email_code(db: Session, user: User, now: datetime) -> str:
    """Creates a new 6-digit code and cancels any older unused ones. Returns the plain code."""
    db.execute(
        update(EmailVerification)
        .where(EmailVerification.user_id == user.user_id, EmailVerification.used_at.is_(None))
        .values(used_at=now)
    )
    code = generate_email_code()
    db.add(
        EmailVerification(
            user_id=user.user_id,
            code_hash=hash_code(code),
            expires_at=now + EMAIL_CODE_TTL,
            created_at=now,
        )
    )
    return code


def verification_email(user: User, code: str) -> tuple[str, str, str]:
    """(to, subject, body) for send_email. Plain words, code on its own line."""
    minutes = int(EMAIL_CODE_TTL.total_seconds() // 60)
    body = (
        f"Hi {user.first_name},\n\n"
        f"Your EleConSulit verification code is:\n\n"
        f"    {code}\n\n"
        f"Type this code in the app. It expires in {minutes} minutes.\n\n"
        f"If you did not sign up for EleConSulit, you can ignore this email."
    )
    return user.email, "Your EleConSulit code", body


def resend_wait(db: Session, user: User, now: datetime) -> int:
    """Seconds the user must still wait before another code can be sent (0 = send now)."""
    last_sent = db.scalar(
        select(EmailVerification.created_at)
        .where(EmailVerification.user_id == user.user_id)
        .order_by(EmailVerification.created_at.desc())
        .limit(1)
    )
    if last_sent is None:
        return 0
    remaining = as_utc(last_sent) + RESEND_COOLDOWN - now
    return max(0, int(remaining.total_seconds()) + (1 if remaining.microseconds else 0))


class CodeCheck(enum.Enum):
    OK = "ok"
    WRONG = "wrong"
    EXPIRED = "expired"  # also: no code was ever sent
    TOO_MANY_TRIES = "too_many_tries"


def check_email_code(db: Session, user: User, code: str, now: datetime) -> CodeCheck:
    """Checks the code and marks the user verified on success.

    Changes the session either way (the attempt counter goes up), so the caller
    must commit BEFORE turning a failure into an error response.
    """
    pending = db.scalar(
        select(EmailVerification)
        .where(EmailVerification.user_id == user.user_id, EmailVerification.used_at.is_(None))
        .order_by(EmailVerification.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if pending is None or as_utc(pending.expires_at) <= now:
        return CodeCheck.EXPIRED
    if pending.attempts >= MAX_EMAIL_CODE_ATTEMPTS:
        return CodeCheck.TOO_MANY_TRIES

    # Count the try before comparing, so guesses are limited even if a request fails later.
    pending.attempts += 1
    if not verify_code(code, pending.code_hash):
        return CodeCheck.WRONG

    pending.used_at = now
    user.email_verified_at = now
    return CodeCheck.OK
