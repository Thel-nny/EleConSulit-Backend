import uuid
from typing import Literal

from pydantic import BaseModel, Field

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
