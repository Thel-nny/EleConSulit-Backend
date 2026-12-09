import uuid
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models import Role
from app.services.accounts import normalize_mobile


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"


class MeResponse(BaseModel):
    id: uuid.UUID
    display_name: str
    email: str
    role: Role
    # False right after sign-up: the app shows the "enter your code" screen.
    email_verified: bool
    # Verified number for password recovery by SMS (+639XXXXXXXXX), or None.
    mobile: str | None = None
    # A number given (e.g. at sign-up) whose texted code hasn't been entered yet.
    # The app asks for that code once the email is verified.
    mobile_pending: str | None = None


MOBILE_HINT = "Enter a Philippine mobile number, like 0917 123 4567"


def _mobile(value: str | None) -> str | None:
    """Normalizes to +639XXXXXXXXX; a number that can't be one is a 422."""
    if value is None:
        return None
    mobile = normalize_mobile(value)
    if mobile is None:
        raise ValueError(MOBILE_HINT)
    return mobile


# Light check only (no extra library); the emailed code proves the address is real.
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class _AccountFields(BaseModel):
    """Fields every sign-up form sends. There is no role field: each endpoint sets it."""

    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    email: str = Field(max_length=255, pattern=EMAIL_PATTERN)
    # bcrypt's 72-byte limit is checked in hash_password (accented letters use 2+ bytes).
    password: str = Field(min_length=8, max_length=72)
    accepted_terms: bool
    # Optional recovery mobile (Philippine numbers only). It is texted a code and saved
    # to the account only when that code is entered.
    mobile: str | None = Field(default=None, max_length=30)

    @field_validator("email", "first_name", "last_name", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        # Phone keyboards often add a trailing space after autocomplete.
        return value.strip() if isinstance(value, str) else value

    @field_validator("mobile", mode="before")
    @classmethod
    def _blank_mobile(cls, value: object) -> object:
        # An empty "Mobile number (optional)" field means no number.
        return None if isinstance(value, str) and not value.strip() else value

    _check_mobile = field_validator("mobile")(_mobile)


class RegisterTenantRequest(_AccountFields):
    join_code: str = Field(min_length=8, max_length=20)  # from the meter's QR sticker


class RegisterLandlordRequest(_AccountFields):
    pass


class _RecoveryContact(BaseModel):
    """Exactly one: the registered email, or the verified recovery mobile."""

    email: str | None = Field(default=None, min_length=3, max_length=255)
    mobile: str | None = Field(default=None, max_length=30)

    _check_mobile = field_validator("mobile")(_mobile)

    @model_validator(mode="after")
    def _one_contact(self):
        if (self.email is None) == (self.mobile is None):
            raise ValueError("Send either email or mobile")
        return self


class ForgotPasswordRequest(_RecoveryContact):
    pass


class ResetPasswordRequest(_RecoveryContact):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    # Same rule as sign-up; bcrypt's 72-byte limit is checked in hash_password.
    new_password: str = Field(min_length=8, max_length=72)


class MobileRequest(BaseModel):
    mobile: str = Field(max_length=30)

    _check_mobile = field_validator("mobile")(_mobile)


class VerifyCodeRequest(BaseModel):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class VerifyEmailRequest(BaseModel):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
