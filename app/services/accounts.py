"""Creating accounts, verifying email addresses and mobile numbers, and resetting passwords."""

import enum
import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import as_utc
from app.core.codes import generate_email_code, hash_code, verify_code
from app.core.security import hash_password
from app.models import AdminLoginCode, EmailVerification, MobileVerification, PasswordReset, Role, User

EMAIL_CODE_TTL = timedelta(minutes=15)
MAX_EMAIL_CODE_ATTEMPTS = 5
RESEND_COOLDOWN = timedelta(seconds=60)
# Each text message costs money, so a user can ask for only this many a day.
MAX_MOBILE_CODES_PER_DAY = 5


def normalize_email(email: str) -> str:
    return email.strip().lower()


_PH_MOBILE = re.compile(r"^(?:\+?63|0)?(9\d{9})$")


def normalize_mobile(mobile: str) -> str | None:
    """A Philippine mobile number as +639XXXXXXXXX, or None if it isn't one.

    Accepts the ways people type it: 0917 123 4567, 917-123-4567, +63 917 123 4567, 639171234567.
    """
    match = _PH_MOBILE.match(re.sub(r"[\s\-().]", "", mobile))
    return f"+63{match.group(1)}" if match else None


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


# ---- 6-digit emailed codes -------------------------------------------------------------
# One set of rules for both kinds (sign-up verification and password reset), each in
# its own table so asking for one kind never cancels the other.

CodeTable = type[EmailVerification] | type[PasswordReset] | type[MobileVerification] | type[AdminLoginCode]


class CodeCheck(enum.Enum):
    OK = "ok"
    WRONG = "wrong"
    EXPIRED = "expired"  # also: no code was ever sent
    TOO_MANY_TRIES = "too_many_tries"


def _issue_code(db: Session, table: CodeTable, user: User, now: datetime, **extra: object) -> str:
    """Creates a new code and cancels the user's older unused ones. Returns the plain code.
    `extra` fills table-specific columns (MobileVerification.mobile)."""
    db.execute(
        update(table).where(table.user_id == user.user_id, table.used_at.is_(None)).values(used_at=now)
    )
    code = generate_email_code()
    db.add(
        table(
            user_id=user.user_id,
            code_hash=hash_code(code),
            expires_at=now + EMAIL_CODE_TTL,
            created_at=now,
            **extra,
        )
    )
    return code


def _resend_wait(db: Session, table: CodeTable, user: User, now: datetime) -> int:
    """Seconds the user must still wait before another code can be sent (0 = send now)."""
    last_sent = db.scalar(
        select(table.created_at).where(table.user_id == user.user_id).order_by(table.created_at.desc()).limit(1)
    )
    if last_sent is None:
        return 0
    remaining = as_utc(last_sent) + RESEND_COOLDOWN - now
    return max(0, int(remaining.total_seconds()) + (1 if remaining.microseconds else 0))


def _check_code(db: Session, table: CodeTable, user: User, code: str, now: datetime) -> CodeCheck:
    """Checks the user's newest unused code and marks it used if right.

    Changes the session either way (the attempt counter goes up), so the caller
    must commit BEFORE turning a failure into an error response.
    """
    return _check_code_row(db, table, user, code, now)[0]


def _check_code_row(db: Session, table: CodeTable, user: User, code: str, now: datetime):
    """Like _check_code, but also returns the code's row when it was right."""
    pending = db.scalar(
        select(table)
        .where(table.user_id == user.user_id, table.used_at.is_(None))
        .order_by(table.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if pending is None or as_utc(pending.expires_at) <= now:
        return CodeCheck.EXPIRED, None
    if pending.attempts >= MAX_EMAIL_CODE_ATTEMPTS:
        return CodeCheck.TOO_MANY_TRIES, None

    # Count the try before comparing, so guesses are limited even if a request fails later.
    pending.attempts += 1
    if not verify_code(code, pending.code_hash):
        return CodeCheck.WRONG, None

    pending.used_at = now
    return CodeCheck.OK, pending


# ---- Sign-up: verifying the email address ---------------------------------------------


def issue_email_code(db: Session, user: User, now: datetime) -> str:
    return _issue_code(db, EmailVerification, user, now)


def resend_wait(db: Session, user: User, now: datetime) -> int:
    return _resend_wait(db, EmailVerification, user, now)


def check_email_code(db: Session, user: User, code: str, now: datetime) -> CodeCheck:
    """Checks the sign-up code and marks the user verified on success."""
    result = _check_code(db, EmailVerification, user, code, now)
    if result is CodeCheck.OK:
        user.email_verified_at = now
    return result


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


# ---- Admin sign-in: second factor -------------------------------------------------------


def issue_admin_code(db: Session, user: User, now: datetime) -> str:
    return _issue_code(db, AdminLoginCode, user, now)


def admin_code_wait(db: Session, user: User, now: datetime) -> int:
    """The one-minute wait applies only while an unused code is pending, so signing in
    again after a successful sign-in sends a new code at once."""
    pending = db.scalar(
        select(AdminLoginCode.code_id).where(
            AdminLoginCode.user_id == user.user_id,
            AdminLoginCode.used_at.is_(None),
            AdminLoginCode.expires_at > now,
        )
    )
    return _resend_wait(db, AdminLoginCode, user, now) if pending else 0


# 5 guesses per code, so at most 100 guesses a day even with the admin password.
MAX_ADMIN_CODES_PER_DAY = 20


def admin_code_day_wait(db: Session, user: User, now: datetime) -> int:
    """Seconds until another admin code may be sent today (0 = under the daily limit)."""
    sent = db.scalars(
        select(AdminLoginCode.created_at)
        .where(AdminLoginCode.user_id == user.user_id, AdminLoginCode.created_at > now - timedelta(days=1))
        .order_by(AdminLoginCode.created_at)
    ).all()
    if len(sent) < MAX_ADMIN_CODES_PER_DAY:
        return 0
    # Opens up again when the oldest code that counts toward the limit is a day old.
    frees_up = as_utc(sent[len(sent) - MAX_ADMIN_CODES_PER_DAY]) + timedelta(days=1)
    return max(1, int((frees_up - now).total_seconds()) + 1)


def check_admin_code(db: Session, user: User, code: str, now: datetime) -> CodeCheck:
    return _check_code(db, AdminLoginCode, user, code, now)


def admin_code_email(user: User, code: str) -> tuple[str, str, str]:
    """(to, subject, body) for send_email."""
    minutes = int(EMAIL_CODE_TTL.total_seconds() // 60)
    body = (
        f"Hi {user.first_name},\n\n"
        f"Your EleConSulit admin sign-in code is:\n\n"
        f"    {code}\n\n"
        f"Type this code on the admin site. It expires in {minutes} minutes.\n\n"
        f"If you did not just sign in, someone may know your password: change it now."
    )
    return user.email, "Your EleConSulit admin sign-in code", body


# ---- Forgot password ---------------------------------------------------------------------


def issue_reset_code(db: Session, user: User, now: datetime) -> str:
    return _issue_code(db, PasswordReset, user, now)


def reset_wait(db: Session, user: User, now: datetime) -> int:
    return _resend_wait(db, PasswordReset, user, now)


def check_reset_code(db: Session, user: User, code: str, now: datetime) -> CodeCheck:
    return _check_code(db, PasswordReset, user, code, now)


def set_new_password(user: User, password: str, now: datetime, *, proved_email: bool) -> None:
    """Saves the new password and signs the account out on every other device.

    password_changed_at uses the real clock, not `now`: it is compared with the
    tokens' "iat", which PyJWT always takes from the real clock.
    """
    try:
        user.password_hash = hash_password(password)
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Password is too long") from None
    user.password_changed_at = datetime.now(timezone.utc)
    # A code that reached their inbox proves the address is real (a texted one doesn't).
    if proved_email and user.email_verified_at is None:
        user.email_verified_at = now


def password_reset_email(user: User, code: str) -> tuple[str, str, str]:
    """(to, subject, body) for send_email."""
    minutes = int(EMAIL_CODE_TTL.total_seconds() // 60)
    body = (
        f"Hi {user.first_name},\n\n"
        f"Someone asked to reset your EleConSulit password. Your code is:\n\n"
        f"    {code}\n\n"
        f"Type this code in the app to choose a new password. It expires in {minutes} minutes.\n\n"
        f"If this wasn't you, ignore this email: your password stays the same."
    )
    return user.email, "Reset your EleConSulit password", body


def password_reset_sms(user: User, code: str) -> tuple[str, str]:
    """(to, message) for send_sms. Short: one SMS is 160 characters."""
    minutes = int(EMAIL_CODE_TTL.total_seconds() // 60)
    message = (
        f"EleConSulit password reset code: {code}. It expires in {minutes} minutes. "
        f"Never share this code. If you didn't ask for it, ignore this message."
    )
    assert user.mobile is not None
    return user.mobile, message


# ---- Recovery mobile number ---------------------------------------------------------------


def issue_mobile_code(db: Session, user: User, mobile: str, now: datetime) -> str:
    """Texts a code to a number the user wants to add (copied to users.mobile when entered)."""
    return _issue_code(db, MobileVerification, user, now, mobile=mobile)


def mobile_wait(db: Session, user: User, now: datetime) -> int:
    return _resend_wait(db, MobileVerification, user, now)


def mobile_codes_today(db: Session, user: User, now: datetime) -> int:
    return db.scalar(
        select(func.count())
        .select_from(MobileVerification)
        .where(MobileVerification.user_id == user.user_id, MobileVerification.created_at > now - timedelta(days=1))
    ) or 0


MAX_TEXTS_PER_NUMBER_PER_DAY = 5


def texts_to_number_today(db: Session, mobile: str, now: datetime) -> int:
    """Codes texted to this number by ANY account in the last day (stops SMS bombing)."""
    return db.scalar(
        select(func.count())
        .select_from(MobileVerification)
        .where(MobileVerification.mobile == mobile, MobileVerification.created_at > now - timedelta(days=1))
    ) or 0


def pending_mobile(db: Session, user: User, now: datetime) -> str | None:
    """The number of the user's newest unused code from the last day, if any (its code
    may have expired: the app then offers "Resend code")."""
    return db.scalar(
        select(MobileVerification.mobile)
        .where(
            MobileVerification.user_id == user.user_id,
            MobileVerification.used_at.is_(None),
            MobileVerification.created_at > now - timedelta(days=1),
        )
        .order_by(MobileVerification.created_at.desc())
        .limit(1)
    )


def cancel_mobile_codes(db: Session, user: User, now: datetime) -> None:
    db.execute(
        update(MobileVerification)
        .where(MobileVerification.user_id == user.user_id, MobileVerification.used_at.is_(None))
        .values(used_at=now)
    )


def check_mobile_code(db: Session, user: User, code: str, now: datetime) -> tuple[CodeCheck, str | None]:
    """Checks the texted code. Returns the number it was sent to when the code is right
    (the caller saves it to users.mobile after checking no one else has it)."""
    result, row = _check_code_row(db, MobileVerification, user, code, now)
    return result, row.mobile if row is not None else None


def mobile_verification_sms(mobile: str, code: str) -> tuple[str, str]:
    minutes = int(EMAIL_CODE_TTL.total_seconds() // 60)
    message = (
        f"EleConSulit code: {code}. Enter it in the app to use this number for account "
        f"recovery. It expires in {minutes} minutes. Never share this code."
    )
    return mobile, message
