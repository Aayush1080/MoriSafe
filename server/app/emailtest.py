"""Sends one test email through the SMTP account in .env and says plainly what went wrong, if anything.

    python -m app.emailtest you@example.com
"""
import smtplib
import ssl
import sys
from email.message import EmailMessage

from dotenv import load_dotenv

load_dotenv()
from .core import email_ready, settings  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2 or "@" not in sys.argv[1]:
        print("Usage: python -m app.emailtest you@example.com")
        return 2
    s = settings()
    if not email_ready():
        print("SMTP_HOST and SMTP_FROM are not set in .env yet.")
        return 1
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s.smtp_from, sys.argv[1], "MoriSafe test email"
    msg.set_content("If you can read this, MoriSafe can send password reset codes.")
    print(f"Sending through {s.smtp_host}:{s.smtp_port} as {s.smtp_user or '(no login)'} ...")
    try:
        if s.smtp_port == 465:
            smtp = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=20, context=ssl.create_default_context())
        else:
            smtp = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20)
            smtp.starttls(context=ssl.create_default_context())
        with smtp:
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password or "")
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        print(f"The mail server refused the login ({exc.smtp_code}). Check SMTP_USER and SMTP_PASSWORD (Gmail needs an app password, not your normal one).")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"Could not send: {type(exc).__name__}: {exc}")
        return 1
    print("Sent. Check the inbox (and the spam folder).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
