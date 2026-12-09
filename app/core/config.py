from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "EleConSulit API"
    environment: str = "development"          # development | staging | production

    database_url: str
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60 * 24

    email_backend: str = "console"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    email_from: str = "EleConSulit <no-reply@example.com>"

    admin_email: str
    admin_password: str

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