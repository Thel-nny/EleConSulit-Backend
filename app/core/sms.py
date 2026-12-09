import logging

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

# Semaphore (semaphore.co) is a Philippine SMS gateway; numbers are local mobiles.
SEMAPHORE_URL = "https://api.semaphore.co/api/v4/messages"


def send_sms(to: str, message: str) -> bool:
    """Runs as a background task, after the response is sent. Returns True if sent.

    `to` is a normalized number like +639171234567 (see accounts.normalize_mobile).
    SMS_BACKEND=console prints the message in the uvicorn terminal (development).
    SMS_BACKEND=semaphore sends it for real. A failure is logged, never raised: the
    user can tap "Resend code".
    """
    if settings.sms_backend == "console":
        print(f"----- SMS -----\nTo: {to}\n\n{message}\n---------------", flush=True)
        return True

    data = {"apikey": settings.semaphore_api_key, "number": to.lstrip("+"), "message": message}
    if settings.sms_sender_name:
        data["sendername"] = settings.sms_sender_name
    try:
        response = httpx.post(SEMAPHORE_URL, data=data, timeout=15)
        response.raise_for_status()
        return True
    except httpx.HTTPError:
        logger.exception("Could not send SMS")
        return False
