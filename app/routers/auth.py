from fastapi import APIRouter, BackgroundTasks, HTTPException, Response, status
from sqlalchemy import select

from app.core import email as mailer
from app.core.clock import Now
from app.core.deps import CurrentUser, DbSession
from app.core.security import create_access_token, verify_password
from app.models import Role, User
from app.schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    MeResponse,
    RegisterLandlordRequest,
    RegisterTenantRequest,
    ResetPasswordRequest,
    TokenResponse,
    VerifyEmailRequest,
)
from app.services.accounts import (
    CodeCheck,
    check_email_code,
    check_reset_code,
    create_account,
    issue_email_code,
    issue_reset_code,
    normalize_email,
    password_reset_email,
    resend_wait,
    reset_wait,
    set_new_password,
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
    room = find_room_by_join_code(db, body.join_code)
    if room is None:
        raise invalid_code()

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
    db.commit()

    background.add_task(mailer.send_email, *verification_email(user, code))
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
    user = create_account(
        db,
        first_name=body.first_name,
        last_name=body.last_name,
        email=body.email,
        password=body.password,
        role=Role.LANDLORD,  # set here, never taken from the request
    )
    code = issue_email_code(db, user, now)
    db.commit()

    background.add_task(mailer.send_email, *verification_email(user, code))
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


@router.post("/auth/forgot-password", status_code=status.HTTP_204_NO_CONTENT)
def forgot_password(
    body: ForgotPasswordRequest, db: DbSession, now: Now, background: BackgroundTasks
) -> Response:
    """Emails a 6-digit reset code.

    ALWAYS answers 204, whether or not the email has an account, so this form can't be
    used to find out who is registered. Asking again within 60 seconds silently sends
    nothing (the app shows its own countdown).
    """
    user = db.scalar(select(User).where(User.email == normalize_email(body.email)))
    if user is not None and user.is_active and reset_wait(db, user, now) == 0:
        code = issue_reset_code(db, user, now)
        db.commit()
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

    user = db.scalar(select(User).where(User.email == normalize_email(body.email)))
    if user is None or not user.is_active:
        raise refused

    result = check_reset_code(db, user, body.code, now)
    if result is CodeCheck.OK:
        set_new_password(user, body.new_password, now)
    db.commit()  # saves the attempt count even when the code is wrong

    if result is not CodeCheck.OK:
        raise refused
    return TokenResponse(access_token=create_access_token(user.user_id))


@router.get("/me", response_model=MeResponse)
def me(user: CurrentUser) -> MeResponse:
    """CurrentUser, not VerifiedUser: the app needs email_verified to pick the screen."""
    return MeResponse(
        id=user.user_id,
        display_name=user.display_name,
        email=user.email,
        role=user.role,
        email_verified=user.email_verified_at is not None,
    )
