from fastapi import APIRouter, BackgroundTasks, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core import email as mailer
from app.core import sms
from app.core.clock import Now
from app.core.deps import CurrentUser, DbSession, VerifiedUser
from app.core.security import create_access_token, verify_password
from app.models import AuditLog, Role, User
from app.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    MeResponse,
    MobileRequest,
    RegisterLandlordRequest,
    RegisterTenantRequest,
    ResetPasswordRequest,
    TokenResponse,
    VerifyCodeRequest,
    VerifyEmailRequest,
)
from app.services.accounts import (
    MAX_MOBILE_CODES_PER_DAY,
    MAX_TEXTS_PER_NUMBER_PER_DAY,
    CodeCheck,
    admin_code_day_wait,
    admin_code_email,
    admin_code_wait,
    cancel_mobile_codes,
    check_admin_code,
    check_email_code,
    check_mobile_code,
    check_reset_code,
    create_account,
    issue_admin_code,
    issue_email_code,
    issue_mobile_code,
    issue_reset_code,
    mobile_codes_today,
    mobile_verification_sms,
    mobile_wait,
    normalize_email,
    password_reset_email,
    pending_mobile,
    password_reset_sms,
    resend_wait,
    reset_wait,
    set_new_password,
    texts_to_number_today,
    verification_email,
)
from app.services.joining import find_room_by_join_code, invalid_code, request_to_join
from app.services.login_limit import login_limiter, wait_message

router = APIRouter(prefix="/v1", tags=["auth"])

RESET_CODE_REFUSED = (
    "That code is wrong or has expired. Check the email, or tap 'Resend code' to get a new one"
)

# Shown by the app as-is for the sign-up code. (The user is signed in there, so the
# detail reveals nothing; password reset uses RESET_CODE_REFUSED instead.)
CODE_MESSAGES = {
    CodeCheck.WRONG: "That code is not right. Please check the email and try again",
    CodeCheck.EXPIRED: "This code has expired. Tap 'Resend code' to get a new one",
    CodeCheck.TOO_MANY_TRIES: "Too many tries. Tap 'Resend code' to get a new one",
}


@router.post("/auth/login", response_model=TokenResponse)
def login(body: LoginRequest, db: DbSession, now: Now) -> TokenResponse:
    email = normalize_email(body.email)

    # 5 failed tries for this email in 15 minutes -> 429 (see services/login_limit.py).
    wait = login_limiter.start_attempt(email, now)
    if wait > 0:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            wait_message(wait),
            headers={"Retry-After": str(wait)},
        )

    user = db.scalar(select(User).where(User.email == email))

    # Always run the hash check, even for unknown emails (same response time).
    password_ok = verify_password(body.password, user.password_hash if user else None)
    if user is None or not password_ok or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )
    # Unverified users may log in: /v1/me tells the app to show the code screen,
    # and every data endpoint (VerifiedUser) still refuses them.
    login_limiter.succeeded(email)
    return TokenResponse(access_token=create_access_token(user.user_id))


@router.post(
    "/auth/register-tenant",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_tenant(
    body: RegisterTenantRequest, db: DbSession, now: Now, background: BackgroundTasks
) -> TokenResponse:
    """Tenant sign-up from the QR sticker on a room's submeter.

    Creates an UNVERIFIED tenant plus a PENDING join request. The tenant sees the
    room only after verifying their email AND the landlord approving the request.
    """
    if not body.accepted_terms:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Please accept the Terms of Service and Privacy Policy",
        )
    room = find_room_by_join_code(db, body.join_code, lock=True)
    if room is None or room.join_code_set_at is None:
        raise invalid_code()
    if body.mobile is not None:
        _check_number_can_be_texted(db, body.mobile, now)

    user = create_account(
        db,
        first_name=body.first_name,
        last_name=body.last_name,
        email=body.email,
        password=body.password,
        role=Role.TENANT,  # set here, never taken from the request
    )
    request_to_join(db, user.user_id, room, now)
    code = issue_email_code(db, user, now)
    mobile_code = issue_mobile_code(db, user, body.mobile, now) if body.mobile else None
    db.commit()

    background.add_task(mailer.send_email, *verification_email(user, code))
    if body.mobile and mobile_code:
        background.add_task(sms.send_sms, *mobile_verification_sms(body.mobile, mobile_code))
    return TokenResponse(access_token=create_access_token(user.user_id))


@router.post(
    "/auth/register-landlord",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_landlord(
    body: RegisterLandlordRequest, db: DbSession, now: Now, background: BackgroundTasks
) -> TokenResponse:
    """Landlord sign-up from the welcome screen. Creates an UNVERIFIED landlord:
    every landlord endpoint refuses them until the emailed code is entered.
    """
    if not body.accepted_terms:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Please accept the Terms of Service and Privacy Policy",
        )
    if body.mobile is not None:
        _check_number_can_be_texted(db, body.mobile, now)

    user = create_account(
        db,
        first_name=body.first_name,
        last_name=body.last_name,
        email=body.email,
        password=body.password,
        role=Role.LANDLORD,  # set here, never taken from the request
    )
    code = issue_email_code(db, user, now)
    mobile_code = issue_mobile_code(db, user, body.mobile, now) if body.mobile else None
    db.commit()

    background.add_task(mailer.send_email, *verification_email(user, code))
    if body.mobile and mobile_code:
        background.add_task(sms.send_sms, *mobile_verification_sms(body.mobile, mobile_code))
    return TokenResponse(access_token=create_access_token(user.user_id))


@router.post("/auth/verify-email", status_code=status.HTTP_204_NO_CONTENT)
def verify_email(body: VerifyEmailRequest, user: CurrentUser, db: DbSession, now: Now) -> Response:
    """CurrentUser, not VerifiedUser: this is how an unverified user becomes verified."""
    if user.email_verified_at is not None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    result = check_email_code(db, user, body.code, now)
    db.commit()  # saves the attempt count even when the code is wrong

    if result is not CodeCheck.OK:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_MESSAGES[result])
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/auth/resend-verification", status_code=status.HTTP_204_NO_CONTENT)
def resend_verification(
    user: CurrentUser, db: DbSession, now: Now, background: BackgroundTasks
) -> Response:
    if user.email_verified_at is not None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    wait = resend_wait(db, user, now)
    if wait > 0:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Please wait {wait} seconds before asking for a new code",
            headers={"Retry-After": str(wait)},
        )
    code = issue_email_code(db, user, now)
    db.commit()
    background.add_task(mailer.send_email, *verification_email(user, code))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _require_admin(user: User) -> None:
    """The admin code endpoints are on CurrentUser (the token has no second factor yet)."""
    if user.role != Role.ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only administrators use sign-in codes")
    if user.email_verified_at is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Email not verified")


@router.post("/auth/admin/send-code", status_code=status.HTTP_204_NO_CONTENT)
def send_admin_code(
    user: CurrentUser, db: DbSession, now: Now, background: BackgroundTasks
) -> Response:
    """Emails an administrator the sign-in code that completes their login."""
    _require_admin(user)
    wait = admin_code_wait(db, user, now)
    if wait > 0:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Please wait {wait} seconds before asking for a new code",
            headers={"Retry-After": str(wait)},
        )
    day_wait = admin_code_day_wait(db, user, now)
    if day_wait > 0:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many sign-in codes today. Please try again later",
            headers={"Retry-After": str(day_wait)},
        )
    code = issue_admin_code(db, user, now)
    db.commit()
    background.add_task(mailer.send_email, *admin_code_email(user, code))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/auth/admin/verify-code", response_model=TokenResponse)
def verify_admin_code(body: VerifyCodeRequest, user: CurrentUser, db: DbSession, now: Now) -> TokenResponse:
    """Checks the emailed code and returns a token that opens administrator data."""
    _require_admin(user)
    result = check_admin_code(db, user, body.code, now)
    db.add(
        AuditLog(
            user_id=user.user_id,
            action="admin.second_factor_verified" if result is CodeCheck.OK else "admin.second_factor_failed",
            entity_type="user",
            entity_id=user.user_id,
            new_value={"result": result.value},
            created_at=now,
        )
    )
    db.commit()  # saves the attempt count and the log even when the code is wrong

    if result is not CodeCheck.OK:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_MESSAGES[result])
    return TokenResponse(access_token=create_access_token(user.user_id, second_factor=True))


def _recovery_user(db: DbSession, body: ForgotPasswordRequest | ResetPasswordRequest) -> User | None:
    """The account a recovery request names, by email or by verified mobile."""
    if body.mobile is not None:
        return db.scalar(select(User).where(User.mobile == body.mobile))
    return db.scalar(select(User).where(User.email == normalize_email(body.email or "")))


@router.post("/auth/forgot-password", status_code=status.HTTP_204_NO_CONTENT)
def forgot_password(
    body: ForgotPasswordRequest, db: DbSession, now: Now, background: BackgroundTasks
) -> Response:
    """Sends a 6-digit reset code to the registered email, or texts it to the verified
    recovery mobile (whichever the request names).

    ALWAYS answers 204, whether or not the email or number has an account, so this form
    can't be used to find out who is registered. Asking again within 60 seconds silently
    sends nothing (the app shows its own countdown).
    """
    user = _recovery_user(db, body)
    if user is not None and user.is_active and reset_wait(db, user, now) == 0:
        code = issue_reset_code(db, user, now)
        db.commit()
        if body.mobile is not None:
            background.add_task(sms.send_sms, *password_reset_sms(user, code))
        else:
            background.add_task(mailer.send_email, *password_reset_email(user, code))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/auth/reset-password", response_model=TokenResponse)
def reset_password(body: ResetPasswordRequest, db: DbSession, now: Now) -> TokenResponse:
    """Checks the emailed code, sets the new password and logs the user in.

    Every token issued before this moment stops working (see deps.get_current_user),
    so anyone else signed in to the account is signed out.
    """
    # ONE message for every failure (unknown email, wrong, expired, too many tries):
    # different messages would reveal which emails have an account.
    refused = HTTPException(status.HTTP_400_BAD_REQUEST, RESET_CODE_REFUSED)

    user = _recovery_user(db, body)
    if user is None or not user.is_active:
        raise refused

    result = check_reset_code(db, user, body.code, now)
    if result is CodeCheck.OK:
        set_new_password(user, body.new_password, now, proved_email=body.email is not None)
    db.commit()  # saves the attempt count even when the code is wrong

    if result is not CodeCheck.OK:
        raise refused
    return TokenResponse(access_token=create_access_token(user.user_id))


@router.get("/me", response_model=MeResponse)
def me(user: CurrentUser, db: DbSession, now: Now) -> MeResponse:
    """CurrentUser, not VerifiedUser: the app needs email_verified to pick the screen."""
    return MeResponse(
        id=user.user_id,
        display_name=user.display_name,
        email=user.email,
        role=user.role,
        email_verified=user.email_verified_at is not None,
        mobile=user.mobile,
        mobile_pending=pending_mobile(db, user, now),
    )


MOBILE_TAKEN = "This number is already used by another account"


def _check_number_can_be_texted(db: DbSession, mobile: str, now) -> None:
    """409 if another account has the number; 429 if it was texted too often today."""
    if db.scalar(select(User.user_id).where(User.mobile == mobile)) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, MOBILE_TAKEN)
    if texts_to_number_today(db, mobile, now) >= MAX_TEXTS_PER_NUMBER_PER_DAY:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "This number got too many codes today. Please try again tomorrow",
            headers={"Retry-After": str(24 * 60 * 60)},
        )


@router.post("/me/mobile", status_code=status.HTTP_204_NO_CONTENT)
def add_mobile(
    body: MobileRequest, user: VerifiedUser, db: DbSession, now: Now, background: BackgroundTasks
) -> Response:
    """Step 1 of adding a recovery mobile: texts a 6-digit code to the number.

    The number is saved only when the code is entered (step 2), so only a number the
    user really has can receive password-reset codes.
    """
    if body.mobile == user.mobile:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    _check_number_can_be_texted(db, body.mobile, now)

    wait = mobile_wait(db, user, now)
    if wait > 0:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Please wait {wait} seconds before asking for a new code",
            headers={"Retry-After": str(wait)},
        )
    if mobile_codes_today(db, user, now) >= MAX_MOBILE_CODES_PER_DAY:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many codes today. Please try again tomorrow",
            headers={"Retry-After": str(24 * 60 * 60)},
        )

    code = issue_mobile_code(db, user, body.mobile, now)
    db.commit()
    background.add_task(sms.send_sms, *mobile_verification_sms(body.mobile, code))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/me/mobile/verify", status_code=status.HTTP_204_NO_CONTENT)
def verify_mobile(body: VerifyCodeRequest, user: VerifiedUser, db: DbSession, now: Now) -> Response:
    """Step 2: the texted code. On success the number becomes the recovery mobile."""
    result, mobile = check_mobile_code(db, user, body.code, now)
    db.commit()  # saves the attempt count even when the code is wrong
    if result is not CodeCheck.OK or mobile is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, CODE_MESSAGES[result])

    user.mobile = mobile
    try:
        db.commit()
    except IntegrityError:  # another account verified this number in the meantime
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, MOBILE_TAKEN) from None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/me/mobile", status_code=status.HTTP_204_NO_CONTENT)
def remove_mobile(user: VerifiedUser, db: DbSession, now: Now) -> Response:
    """Stops password recovery by SMS for this account, and cancels a number still waiting
    for its code (e.g. "Skip for now" after sign-up)."""
    cancel_mobile_codes(db, user, now)
    user.mobile = None
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
