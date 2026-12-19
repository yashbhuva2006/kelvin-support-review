"""Read-only service snapshots. Email equality is a hint, not identity verification."""
import re
from datetime import date, time

from .mail import address

REF = re.compile(r"(?<![\w-])([A-Z]{2,8})[- ](\d{3,12})(?![\w-])", re.I)


def refs(text):
    return list(dict.fromkeys(m.group(1).upper() + "-" + m.group(2) for m in REF.finditer(text)))


def load(db, payload):
    entries = payload.get("tickets", []) if isinstance(payload, dict) else payload
    stamp = str(payload.get("exported_at", "Unknown"))[:60] if isinstance(payload, dict) else "Unknown"
    if not isinstance(entries, list) or len(entries) > 5000:
        raise ValueError("Provide a list of up to 5,000 tickets.")
    parsed = []
    for item in entries:
        ref = str(item.get("ticket", "")).upper()
        if refs(ref) != [ref]:
            raise ValueError("Invalid ticket reference.")
        owner = address(item["customer_email"]).lower() if item.get("customer_email") else ""
        parsed.append((ref, str(item.get("product") or "")[:150], str(item.get("status") or "")[:50],
                       str(item.get("visit_date") or "")[:20], str(item.get("slot") or "")[:30], owner, stamp))
    db.executemany("""INSERT INTO tickets VALUES (?,?,?,?,?,?,?) ON CONFLICT(ref) DO UPDATE SET
      product=excluded.product,status=excluded.status,visit_date=excluded.visit_date,
      slot=excluded.slot,customer_email=excluded.customer_email,exported_at=excluded.exported_at""", parsed)
    return len(parsed)


def match(db, subject, body, sender):
    found = refs(subject + "\n" + body)
    if len(found) != 1:
        return None
    row = db.execute("SELECT * FROM tickets WHERE ref=?", (found[0],)).fetchone()
    return dict(row) if row else None


def suggestion(ticket, sender):
    if not ticket or not ticket["customer_email"] or ticket["customer_email"].lower() != sender.lower():
        return None
    if ticket["status"] == "scheduled":
        try:
            day = date.fromisoformat(ticket["visit_date"]).isoformat()
            slot = ticket["slot"]
            if not re.fullmatch(r"\d{2}:\d{2}-\d{2}:\d{2}", slot):
                return None
            start, end = (time.fromisoformat(x) for x in slot.split("-"))
            if start >= end:
                return None
            return f"The service snapshot lists a visit on {day} between {slot}. Please confirm the current appointment with our team."
        except ValueError:
            return None
    return None
