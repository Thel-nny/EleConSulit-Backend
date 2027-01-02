from functools import lru_cache
from typing import Literal

from pydantic import NonNegativeInt
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "EleConSulit API"
    environment: str = "development"          # development | staging | production

    # Unset until the due-date offset is approved. Zero means the day after the due date.
    billing_overdue_offset_days: NonNegativeInt | None = None
    database_url: str
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60 * 24

    # Codes (sign-up, password reset) are delivered by email and SMS.
    # "console" prints them in the uvicorn terminal instead of sending (development).
    email_backend: Literal["console", "smtp"] = "console"
    smtp_host: str = ""
    smtp_port: int = 587
    # starttls: port 587 (Gmail, Outlook, Brevo). ssl: port 465. none: local test servers only.
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_user: str = ""
    smtp_password: str = ""
    email_from: str = "EleConSulit <no-reply@example.com>"

    sms_backend: Literal["console", "semaphore"] = "console"
    semaphore_api_key: str = ""
    # Must be a sender name approved in your Semaphore account; empty uses Semaphore's default.
    sms_sender_name: str = ""

    def delivery_problems(self) -> list[str]:
        """Settings that stop codes from reaching users. Logged when the API starts."""
        problems = []
        if self.email_backend == "smtp":
            missing = [k for k in ("smtp_host", "smtp_user", "smtp_password") if not getattr(self, k)]
            if missing:
                problems.append(f"EMAIL_BACKEND=smtp but {', '.join(m.upper() for m in missing)} not set")
        elif self.environment != "development":
            problems.append("EMAIL_BACKEND=console: emails are only printed, never sent")
        if self.sms_backend == "semaphore" and not self.semaphore_api_key:
            problems.append("SMS_BACKEND=semaphore but SEMAPHORE_API_KEY not set")
        elif self.sms_backend == "console" and self.environment != "development":
            problems.append("SMS_BACKEND=console: text messages are only printed, never sent")
        return problems

    admin_email: str
    admin_password: str
    # Demo accounts, seeded only in development. Use real inboxes to receive their codes.
    demo_landlord_email: str = "landlord@demo.local"
    demo_tenant_email: str = "tenant@demo.local"

    upload_dir: str = "uploads"
    ocr_confidence_threshold: float = 60
    cdd_reference_temp_c: float = 24
    weather_offline: bool = False
    # The latest accepted reading is "stale" after this long (device offline, or readings flagged).
    reading_stale_after_minutes: int = 180


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()