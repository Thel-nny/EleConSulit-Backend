"""Code delivery settings: SMTP security modes, the SMS gateway call, and startup warnings."""

import httpx
import pytest

from app.core import email as mailer
from app.core import sms
from app.core.config import Settings, settings


class FakeSMTP:
    """Stands in for smtplib.SMTP / SMTP_SSL and records what was done."""

    calls: list[str] = []

    def __init__(self, host: str, port: int, timeout: float) -> None:
        FakeSMTP.calls.append(f"connect {host}:{port}")

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        pass

    def starttls(self) -> None:
        FakeSMTP.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        FakeSMTP.calls.append(f"login {user}")

    def send_message(self, msg) -> None:
        FakeSMTP.calls.append(f"send {msg['To']}")


@pytest.fixture
def smtp(monkeypatch):
    FakeSMTP.calls = []
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mailer.smtplib, "SMTP_SSL", lambda *a, **k: (FakeSMTP.calls.append("ssl"), FakeSMTP(*a, **k))[1])
    monkeypatch.setattr(settings, "email_backend", "smtp")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_user", "bot@example.com")
    monkeypatch.setattr(settings, "smtp_password", "app-password")
    return FakeSMTP.calls


def test_starttls(smtp, monkeypatch):
    monkeypatch.setattr(settings, "smtp_port", 587)
    monkeypatch.setattr(settings, "smtp_security", "starttls")
    assert mailer.send_email("a@test.local", "Hi", "Body") is True
    assert smtp == ["connect smtp.example.com:587", "starttls", "login bot@example.com", "send a@test.local"]


def test_ssl(smtp, monkeypatch):
    monkeypatch.setattr(settings, "smtp_port", 465)
    monkeypatch.setattr(settings, "smtp_security", "ssl")
    assert mailer.send_email("a@test.local", "Hi", "Body") is True
    assert smtp == ["ssl", "connect smtp.example.com:465", "login bot@example.com", "send a@test.local"]


def test_smtp_failure_is_logged_not_raised(monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(settings, "email_backend", "smtp")
    monkeypatch.setattr(mailer.smtplib, "SMTP", refuse)
    assert mailer.send_email("a@test.local", "Hi", "Body") is False


def test_semaphore_request(monkeypatch):
    sent = {}

    def fake_post(url, data, timeout):
        sent.update(url=url, data=data)
        return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(settings, "sms_backend", "semaphore")
    monkeypatch.setattr(settings, "semaphore_api_key", "key-123")
    monkeypatch.setattr(settings, "sms_sender_name", "ELECONSULIT")
    monkeypatch.setattr(sms.httpx, "post", fake_post)

    assert sms.send_sms("+639171234567", "Code: 123456") is True
    assert sent["url"] == sms.SEMAPHORE_URL
    assert sent["data"] == {
        "apikey": "key-123",
        "number": "639171234567",
        "message": "Code: 123456",
        "sendername": "ELECONSULIT",
    }


def test_semaphore_failure_is_logged_not_raised(monkeypatch):
    def fake_post(url, data, timeout):
        return httpx.Response(401, request=httpx.Request("POST", url))

    monkeypatch.setattr(settings, "sms_backend", "semaphore")
    monkeypatch.setattr(sms.httpx, "post", fake_post)
    assert sms.send_sms("+639171234567", "Code: 123456") is False


def make_settings(**values) -> Settings:
    base = {
        "database_url": "sqlite://",
        "jwt_secret": "x",
        "admin_email": "a@b.c",
        "admin_password": "x",
        "email_backend": "console",
        "sms_backend": "console",
        "smtp_host": "",
        "smtp_user": "",
        "smtp_password": "",
        "semaphore_api_key": "",
    }
    return Settings(_env_file=None, **(base | values))


def test_development_console_is_fine():
    assert make_settings(environment="development").delivery_problems() == []


def test_production_console_is_flagged():
    problems = make_settings(environment="production").delivery_problems()
    assert any("EMAIL_BACKEND=console" in p for p in problems)
    assert any("SMS_BACKEND=console" in p for p in problems)


def test_incomplete_smtp_and_semaphore_are_flagged():
    problems = make_settings(email_backend="smtp", smtp_host="smtp.gmail.com", sms_backend="semaphore").delivery_problems()
    assert problems == [
        "EMAIL_BACKEND=smtp but SMTP_USER, SMTP_PASSWORD not set",
        "SMS_BACKEND=semaphore but SEMAPHORE_API_KEY not set",
    ]
