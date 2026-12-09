import logging
import smtplib
from email.message import EmailMessage

from app.core.config import settings

logger = logging.getLogger(__name__)


def send_email(to: str, subject: str, body: str) -> bool:
    """Runs as a background task, after the response is sent. Returns True if sent.

    EMAIL_BACKEND=console prints the email in the uvicorn terminal (development).
    EMAIL_BACKEND=smtp sends it for real. A failure is logged, never raised: the
    user can tap "Resend code".
    """
    if settings.email_backend == "console":
        print(f"----- EMAIL -----\nTo: {to}\nSubject: {subject}\n\n{body}\n-----------------", flush=True)
        return True

    msg = EmailMessage()
    msg["From"] = settings.email_from
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)

    try:
        smtp_class = smtplib.SMTP_SSL if settings.smtp_security == "ssl" else smtplib.SMTP
        with smtp_class(settings.smtp_host, settings.smtp_port, timeout=15) as server:
            if settings.smtp_security == "starttls":
                server.starttls()
            if settings.smtp_user:
                server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError):
        logger.exception("Could not send email %r", subject)
        return False
