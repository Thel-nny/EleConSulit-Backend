import hmac
import re
import secrets

from app.core.config import settings

# No 0/O or 1/I/L, so a code read off a sticker can't be mistyped.
JOIN_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
JOIN_CODE_LENGTH = 8
_JOIN_CODE_RE = re.compile(f"^[{JOIN_CODE_ALPHABET}]{{{JOIN_CODE_LENGTH}}}$")


def generate_join_code() -> str:
    """Random 8-character code for a room's QR sticker (about 40 bits)."""
    return "".join(secrets.choice(JOIN_CODE_ALPHABET) for _ in range(JOIN_CODE_LENGTH))


def format_join_code(code: str) -> str:
    """ABCD2345 -> ABCD-2345, the way it is printed under the QR."""
    return f"{code[:4]}-{code[4:]}"


def normalize_code(text: str) -> str:
    """Cleans user input: ' abcd-2345 ' -> 'ABCD2345'."""
    return re.sub(r"[\s-]", "", text).upper()


def is_join_code(code: str) -> bool:
    """True if an already-normalized code has the right shape (checked before any DB lookup)."""
    return bool(_JOIN_CODE_RE.match(code))


def generate_email_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_code(code: str) -> str:
    """HMAC-SHA256 with the server secret. Only this is stored, never the code.

    A plain SHA-256 of a 6-digit code could be reversed by trying all million codes;
    without the secret that is not possible.
    """
    return hmac.new(settings.jwt_secret.encode(), code.encode(), "sha256").hexdigest()


def verify_code(code: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_code(normalize_code(code)), stored_hash)
