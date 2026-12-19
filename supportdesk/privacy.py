"""Best-effort masking for model inputs. Review before using real customer data."""
import re

GOV_ID = re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")
PHONE = re.compile(r"(?<!\w)(?:\+\d{1,3}[ -]?)?\d{5}[ -]?\d{5}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")


def redact(text):
    text = GOV_ID.sub("[REDACTED_GOV_ID]", text)
    text = PHONE.sub("[REDACTED_PHONE]", text)
    return EMAIL.sub("[REDACTED_EMAIL]", text)
