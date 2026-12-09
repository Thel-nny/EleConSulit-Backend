"""Payment-proof files: private storage and short-lived signed download links.

- Files live under settings.upload_dir/payment_proofs with random names, and nothing
  serves that folder directly. The only way to a file is GET /v1/payment-proofs/{id}/file
  with a signed link from POST /v1/payment-proofs/{id}/link.
- Links expire after LINK_TTL and name the user they were made for. The download checks
  again that this user may still see the bill, so a link stops working as soon as a
  tenancy ends or a landlord loses the property.
- Link tokens are signed with their own key and have no "sub"/"iat" claims, so one can
  never be used as a login token (and a login token is never accepted as a link).
"""

import hashlib
import hmac
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
from fastapi import HTTPException, UploadFile, status

from app.core.config import settings

MAX_BYTES = 5 * 1024 * 1024
MAX_PROOFS_PER_BILL = 5
LINK_TTL = timedelta(minutes=5)
FOLDER = "payment_proofs"
_LINK_PURPOSE = "payment-proof-link"


@dataclass(frozen=True)
class FileKind:
    content_type: str
    extension: str


def sniff(head: bytes) -> FileKind | None:
    """What the file really is, from its first bytes (the client's content type is not trusted)."""
    if head.startswith(b"\xff\xd8\xff"):
        return FileKind("image/jpeg", ".jpg")
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return FileKind("image/png", ".png")
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return FileKind("image/webp", ".webp")
    if head.startswith(b"%PDF-"):
        return FileKind("application/pdf", ".pdf")
    return None


def _folder() -> Path:
    return Path(settings.upload_dir).resolve() / FOLDER


async def read_upload(file: UploadFile) -> tuple[bytes, FileKind]:
    """Reads the upload (at most MAX_BYTES) and checks it is a photo or a PDF."""
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The file is too big. The limit is 5 MB")
    if not data:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "The file is empty")
    kind = sniff(data[:16])
    if kind is None:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Upload a photo (JPG, PNG, WebP) or a PDF"
        )
    return data, kind


def save(data: bytes, kind: FileKind) -> str:
    """Writes the file under a random name and returns its storage key."""
    folder = _folder()
    folder.mkdir(parents=True, exist_ok=True)
    key = f"{FOLDER}/{uuid.uuid4().hex}{kind.extension}"
    (folder.parent / key).write_bytes(data)
    return key


def path_of(storage_key: str) -> Path:
    """The file on disk. Refuses any key that would leave the upload folder."""
    base = _folder()
    path = (base.parent / storage_key).resolve()
    if base not in path.parents:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Payment proof not found")
    return path


def delete_quietly(storage_key: str) -> None:
    """Removes a file saved for an upload whose database row was not committed."""
    try:
        path_of(storage_key).unlink(missing_ok=True)
    except (HTTPException, OSError):
        pass


# ---- Signed links -----------------------------------------------------------------------


def _link_key() -> bytes:
    # A key of its own, derived from JWT_SECRET: link tokens and login tokens can't be swapped.
    return hmac.new(settings.jwt_secret.encode(), _LINK_PURPOSE.encode(), hashlib.sha256).digest()


def make_link_token(proof_id: uuid.UUID, user_id: uuid.UUID, now: datetime) -> tuple[str, datetime]:
    expires_at = now + LINK_TTL
    token = jwt.encode(
        {"purpose": _LINK_PURPOSE, "proof": str(proof_id), "user": str(user_id), "exp": expires_at},
        _link_key(),
        algorithm="HS256",
    )
    return token, expires_at


def read_link_token(token: str, proof_id: uuid.UUID, now: datetime) -> uuid.UUID | None:
    """The user the link was made for, or None if the token is invalid, expired or for another file."""
    try:
        claims = jwt.decode(
            token,
            _link_key(),
            algorithms=["HS256"],
            options={"require": ["purpose", "proof", "user", "exp"], "verify_exp": False},
        )
        if claims["purpose"] != _LINK_PURPOSE or claims["proof"] != str(proof_id):
            return None
        # Checked here, not by PyJWT, so tests can move the clock (the Now dependency).
        if datetime.fromtimestamp(int(claims["exp"]), timezone.utc) <= now:
            return None
        return uuid.UUID(claims["user"])
    except (jwt.PyJWTError, ValueError, TypeError, KeyError):
        return None
