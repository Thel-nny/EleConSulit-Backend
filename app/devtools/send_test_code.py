"""Sends a test message with the CURRENT .env settings, to check code delivery works.

    python -m app.devtools.send_test_code --email you@example.com
    python -m app.devtools.send_test_code --mobile 09171234567
"""

import argparse
import logging
import sys

from app.core.config import settings
from app.core.email import send_email
from app.core.sms import send_sms
from app.services.accounts import normalize_mobile


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", help="send a test email here")
    parser.add_argument("--mobile", help="send a test SMS here (Philippine mobile)")
    args = parser.parse_args()
    if not args.email and not args.mobile:
        parser.error("give --email, --mobile, or both")

    logging.basicConfig(level=logging.INFO)
    for problem in settings.delivery_problems():
        print(f"warning: {problem}")

    ok = True
    if args.email:
        sent = send_email(args.email, "EleConSulit test email", "Email delivery works. Code: 123456")
        print(f"email ({settings.email_backend}): {'sent' if sent else 'FAILED, see the error above'}")
        ok &= sent
    if args.mobile:
        mobile = normalize_mobile(args.mobile)
        if mobile is None:
            print(f"not a Philippine mobile number: {args.mobile}")
            return 1
        sent = send_sms(mobile, "EleConSulit test message. SMS delivery works.")
        print(f"sms ({settings.sms_backend}): {'sent' if sent else 'FAILED, see the error above'}")
        ok &= sent
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
