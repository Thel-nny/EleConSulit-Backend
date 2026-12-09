import uuid
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.models import Role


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

    @field_validator("email", "first_name", "last_name", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        # Phone keyboards often add a trailing space after autocomplete.
        return value.strip() if isinstance(value, str) else value


class RegisterTenantRequest(_AccountFields):
    join_code: str = Field(min_length=8, max_length=20)  # from the meter's QR sticker


class RegisterLandlordRequest(_AccountFields):
    pass


class ForgotPasswordRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)


class ResetPasswordRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
    # Same rule as sign-up; bcrypt's 72-byte limit is checked in hash_password.
    new_password: str = Field(min_length=8, max_length=72)


class VerifyEmailRequest(BaseModel):
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")
