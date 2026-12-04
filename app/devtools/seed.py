"""Create the admin account (and demo accounts in development).

Run from the backend root:  python -m app.devtools.seed
Safe to run more than once: existing emails are skipped.
"""

from sqlalchemy import select

from app.core.config import settings
from app.core.security import hash_password
from app.db import SessionLocal
from app.models import Role, User

# Demo accounts exist ONLY when ENVIRONMENT=development. Never in pilot/production.
DEMO_USERS = [
    ("landlord@demo.local", "Demo", "Landlord", Role.LANDLORD),
    ("tenant@demo.local", "Demo", "Tenant", Role.TENANT),
]
DEMO_PASSWORD = "demo12345"


def _ensure(db, email: str, first: str, last: str, role: Role, password: str) -> None:
    email = email.strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        print(f"exists   {email}")
        return
    db.add(
        User(
            email=email,
            password_hash=hash_password(password),
            first_name=first,
            last_name=last,
            role=role,
        )
    )
    print(f"created  {email} ({role.value})")


def main() -> None:
    with SessionLocal() as db:
        _ensure(db, settings.admin_email, "System", "Admin", Role.ADMIN, settings.admin_password)
        if settings.environment == "development":
            for email, first, last, role in DEMO_USERS:
                _ensure(db, email, first, last, role, DEMO_PASSWORD)
        db.commit()


if __name__ == "__main__":
    main()
