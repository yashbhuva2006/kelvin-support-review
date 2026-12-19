"""Configure a Gmail test mailbox locally. Does not send mail."""
import getpass
import imaplib
import json
import os
import smtplib
import ssl
from pathlib import Path


def main():
    email = input("Gmail address: ").strip()
    if not email.lower().endswith(("@gmail.com", "@googlemail.com")):
        raise SystemExit("Enter a Gmail address.")
    password = getpass.getpass("Google app password (hidden): ").replace(" ", "")
    if not password:
        raise SystemExit("No password entered.")
    try:
        with imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=30) as imap:
            imap.login(email, password)
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(email, password)
    except Exception:
        raise SystemExit("Gmail authentication failed. Check the app password and account settings.")
    path = Path(__file__).resolve().parent / "instance" / "mail.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    config = {"IMAP_HOST": "imap.gmail.com", "IMAP_PORT": "993", "IMAP_USER": email,
              "IMAP_PASSWORD": password, "SMTP_HOST": "smtp.gmail.com", "SMTP_PORT": "587",
              "SMTP_USER": email, "SMTP_PASSWORD": password, "SMTP_FROM": email,
              "MAIL_SEND_ENABLED": "1"}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(config, f)
    print("Gmail authentication verified. Configuration saved locally in instance/mail.json.")
    print("Restart the dashboard and worker. Enable automatic replies in Settings when ready.")


if __name__ == "__main__":
    main()
