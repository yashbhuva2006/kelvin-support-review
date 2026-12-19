"""Local support inbox triage. No network calls or outbound email."""
import argparse
import json
import re
from collections import Counter
from datetime import date, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TICKET = re.compile(r"(?<![\w-])SR[ -]?(\d{5})(?![\w-])", re.I)
GOV_ID = re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")
PHONE = re.compile(r"(?<!\w)(?:\+\d{1,3}[ -]?)?\d{5}[ -]?\d{5}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")

ROUTES = {
    "verify_then_review": ("Verify & review", "standard", "Verify the customer and check the live service record before approving the draft."),
    "priority_review": ("Priority follow-up", "high", "Review the conversation and service history. Assign an owner for the follow-up."),
    "privacy_team": ("Privacy review", "high", "Restrict access to the message and follow the approved identity-document process."),
    "urgent_safety": ("Urgent safety", "urgent", "Refer immediately to the product safety team. Confirm the customer receives approved safety guidance."),
    "operations_escalation": ("Conduct escalation", "high", "Refer the allegation to the operations owner for investigation."),
    "operations_review": ("Service operations", "standard", "Check the live service record and resolve the requested action before confirming it."),
    "billing_review": ("Billing review", "standard", "Verify the return and payment status in the billing system."),
    "finance": ("Finance", "standard", "Refer the supplier invoice to accounts payable."),
    "no_support_reply": ("No support reply", "low", "Log the sales pitch as outside the support queue."),
    "manual_review": ("Manual review", "standard", "Check the request and any missing or ambiguous references before replying."),
}


def valid_visit(ticket):
    """Only use well-formed dates and time ranges in a proposed reply."""
    try:
        day = ticket["visit_date"]
        slot = ticket["slot"]
        if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            return False
        if not isinstance(slot, str) or not re.fullmatch(r"\d{2}:\d{2}-\d{2}:\d{2}", slot):
            return False
        date.fromisoformat(day)
        start, end = (time.fromisoformat(part) for part in slot.split("-"))
        return start < end
    except (KeyError, TypeError, ValueError):
        return False


def redact(text):
    text = GOV_ID.sub("[REDACTED_GOV_ID]", text)
    text = PHONE.sub("[REDACTED_PHONE]", text)
    return EMAIL.sub("[REDACTED_EMAIL]", text)


def ticket_ids(text):
    return list(dict.fromkeys("SR-" + m.group(1) for m in TICKET.finditer(text)))


def process(data):
    export = data["open_tickets_export"]
    tickets = {}
    for t in export["tickets"]:
        if t["ticket"] in tickets:
            raise ValueError("Duplicate ticket in export: " + t["ticket"])
        tickets[t["ticket"]] = {key: t.get(key) for key in
                                ("ticket", "product", "status", "visit_date", "slot")}
    seen = Counter()
    results = []
    ids = set()
    for m in sorted(data["inbox"], key=lambda x: (x["received"], x["id"])):
        if m["id"] in ids:
            raise ValueError("Duplicate message ID")
        ids.add(m["id"])
        raw = m["subject"] + "\n" + m["body"]
        s = raw.lower()
        refs = ticket_ids(raw)
        ref = refs[0] if len(refs) == 1 else None
        ticket = tickets.get(ref)
        prior = seen[ref] if ref else 0
        if ref:
            seen[ref] += 1
        flags = []
        if re.search(r"aadhaar|aadhar|\[redacted_gov_id\]|passport|pan card", s) or GOV_ID.search(raw):
            flags.append("sensitive_id")
        if re.search(r"burning|smoke|electric shock|fire|sparking", s):
            flags.append("safety")
        if re.search(r"consumer forum|third visit|leaking again|third mail|very disappointed", s):
            flags.append("complaint")
        if re.search(r"rude|extra in cash|asked for.*cash|technician behaviour", s):
            flags.append("conduct")
        if prior:
            flags.append("repeat_ticket")
        if len(refs) > 1:
            flags.append("multiple_tickets")
        if ref and not ticket:
            flags.append("ticket_not_found")
        if ticket and ticket["status"] == "closed":
            flags.append("closed_ticket")
        if "safety" in flags:
            category, route = "product_safety", "urgent_safety"
            draft = "Please stop using the appliance. If it is safe to do so, unplug it and keep it unplugged until our safety team has reviewed it."
        elif "sensitive_id" in flags:
            category, route = "privacy", "privacy_team"
            draft = "Thank you for contacting us. Our team will review your request. Please avoid sending identity documents by email."
        elif "conduct" in flags:
            category, route = "technician_conduct", "operations_escalation"
            draft = "Thank you for reporting this. We take your concern seriously and will refer it to our operations team for review."
        elif "complaint" in flags or "repeat_ticket" in flags:
            category, route = "follow_up", "priority_review"
            draft = "We are sorry you have had to follow up. Our team will review the history and check the latest update."
        elif re.search(r"invoice.*payment|payment reminder|compressor spares", s):
            category, route = "supplier_invoice", "finance"
            draft = None
        elif re.search(r"partnership|we run an ai|show you how", s):
            category, route = "sales_pitch", "no_support_reply"
            draft = None
        elif re.search(r"refund|money back", s):
            category, route = "refund", "billing_review"
            draft = "Thank you for following up on your refund. Our billing team will check the return and payment status."
        elif re.search(r"cancel", s):
            category, route = "cancellation", "operations_review"
            draft = "We have received your cancellation request. Our team will check the service record before confirming any change."
        elif re.search(r"installation|install", s):
            category, route = "installation", "manual_review"
            draft = "Thank you for your installation inquiry. Our team will check the booking options for your appliance."
        elif ref and ticket and ticket["status"] in ("scheduled", "awaiting_part"):
            category, route = "service_status", "verify_then_review"
            if ticket["status"] == "scheduled" and valid_visit(ticket):
                draft = (f"The available record lists a visit on {ticket['visit_date']} "
                         f"between {ticket['slot']}. Please confirm the current appointment "
                         "with our team before making arrangements.")
            elif ticket["status"] == "awaiting_part":
                draft = "The available record shows that a part is pending. Our team will check the latest update."
            else:
                category, route = "unresolved", "manual_review"
                flags.append("invalid_visit_details")
                draft = "Thank you for your message. Our team will check the appointment details."
        elif ticket and ticket["status"] == "unassigned":
            category, route = "service_status", "operations_review"
            draft = "We are sorry for the wait. Our team will check technician availability and follow up."
        else:
            category, route = "unresolved", "manual_review"
            draft = "Thank you for your message. Our team will review the request and check the details."
        label, priority, next_action = ROUTES[route]
        if "sensitive_id" in flags and route != "privacy_team":
            next_action += " Restrict access and follow the identity-document process as well."
        results.append({
            "id": m["id"], "received": m["received"], "subject": redact(m["subject"]),
            "preview": redact(m["body"]), "ticket_refs": refs, "category": category,
            "route": route, "flags": flags, "snapshot": ticket if ref else None,
            "route_label": label, "priority": priority, "next_action": next_action,
            "draft": draft, "review_required": True,
        })
    return {"exported_at": export["exported_at"], "messages": results}


def render(report):
    # Escape script delimiters even when the source contains HTML or instructions.
    payload = json.dumps(report, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    template = (ROOT / "review.html").read_text(encoding="utf-8")
    return template.replace("/*REPORT_DATA*/null", payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "data/sample.json")
    parser.add_argument("--out", type=Path, default=ROOT / "output")
    args = parser.parse_args()
    report = process(json.loads(args.input.read_text(encoding="utf-8-sig")))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (args.out / "review.html").write_text(render(report), encoding="utf-8")
    print(f"Processed {len(report['messages'])} messages. Review: {args.out / 'review.html'}")


if __name__ == "__main__":
    main()
