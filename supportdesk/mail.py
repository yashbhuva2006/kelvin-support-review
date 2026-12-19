import email
import hashlib
import imaplib
import os
import re
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.policy import default
from email.utils import parseaddr

from .db import audit, connect, now, rows, setting
from .engine import auto_answer


def address(value):
    if not isinstance(value, str) or "\r" in value or "\n" in value:
        raise ValueError("Invalid email address")
    addr = parseaddr(value)[1]
    if not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", addr):
        raise ValueError("Invalid email address")
    return addr


def imap_ready():
    return all(os.environ.get(k) for k in ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD"))


def smtp_ready():
    return os.environ.get("MAIL_SEND_ENABLED") == "1" and all(
        os.environ.get(k) for k in ("SMTP_HOST", "SMTP_FROM"))


def sync_inbox(path, ingest):
    if not imap_ready():
        raise ValueError("IMAP is not configured")
    lock_key = "sync_lease"
    token = str(time.time_ns())
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT value FROM settings WHERE key=?", (lock_key,)).fetchone()
        if row and time.time() - float(row["value"].split(":")[0]) < 900:
            raise ValueError("Another mailbox sync is active")
        db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (lock_key, str(time.time()) + ":" + token))
    try:
        return _sync_inbox(path, ingest)
    finally:
        with connect(path) as db:
            db.execute("DELETE FROM settings WHERE key=? AND value LIKE ?", (lock_key, "%:" + token))


def _sync_inbox(path, ingest):
    if not imap_ready():
        raise ValueError("IMAP is not configured")
    host, user = os.environ["IMAP_HOST"], os.environ["IMAP_USER"]
    folder = os.environ.get("IMAP_FOLDER", "INBOX")
    account = hashlib.sha256((host + "|" + user + "|" + folder).encode()).hexdigest()[:24]
    cursor_key = "imap_cursor:" + account
    count = 0
    with imaplib.IMAP4_SSL(host, int(os.environ.get("IMAP_PORT", "993")), timeout=30) as client:
        client.login(user, os.environ["IMAP_PASSWORD"])
        typ, _ = client.select(folder, readonly=True)
        if typ != "OK":
            raise ValueError("Cannot open IMAP folder")
        validity = client.response("UIDVALIDITY")[1][0]
        if not validity:
            raise ValueError("Missing IMAP UIDVALIDITY")
        epoch = validity.decode()
        with connect(path) as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (cursor_key,)).fetchone()
            cutoff_row = db.execute("SELECT value FROM settings WHERE key=?", (cursor_key + ":cutoff",)).fetchone()
        previous = row["value"].split(":") if row else []
        if previous and (len(previous) != 2 or previous[0] != epoch):
            raise ValueError("Mailbox UID validity changed. Review the cursor before reconnecting.")
        last = int(previous[1]) if previous else 0
        typ, data = client.uid("search", None, "ALL")
        if typ != "OK":
            raise ValueError("IMAP search failed")
        all_uids = sorted(int(x) for x in data[0].split())
        cutoff = int(cutoff_row["value"]) if cutoff_row else max(all_uids, default=0)
        if not cutoff_row:
            with connect(path) as db:
                db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (cursor_key + ":cutoff", str(cutoff)))
        if not previous and os.environ.get("IMAP_BACKFILL") != "1":
            with connect(path) as db:
                db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",
                           (cursor_key, epoch + ":" + str(max(all_uids, default=0))))
                audit(db, "worker", "mailbox_initialized", detail="Existing mail skipped")
            return 0
        uids = [uid for uid in all_uids if uid > last][:100]
        for uid in uids:
            typ, fetched = client.uid("fetch", str(uid), "(BODY.PEEK[])")
            if typ != "OK":
                raise ValueError("IMAP fetch failed")
            raw = next((part[1] for part in fetched if isinstance(part, tuple)), None)
            if raw is None:
                raise ValueError("Empty IMAP response")
            msg = email.message_from_bytes(raw, policy=default)
            try:
                sender = address(str(msg.get("From", "")))
            except ValueError:
                with connect(path) as db:
                    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (cursor_key, epoch + ":" + str(uid)))
                    audit(db, "worker", "mailbox_message_skipped", detail="Invalid sender")
                continue
            part = msg.get_body(preferencelist=("plain", "html")) if msg.is_multipart() else msg
            body = str(part.get_content()) if part else ""
            oversized = len(body) > 50000
            body = body[:50000]
            automated = (str(msg.get("Auto-Submitted", "no")).lower() != "no"
                         or bool(msg.get("List-Id")) or bool(msg.get("Precedence")))
            message_id = str(msg.get("Message-ID", ""))
            if not re.fullmatch(r"<[A-Za-z0-9.!#$%&'*+/=?^_{|}~-]+@[A-Za-z0-9.-]+>", message_id):
                message_id = ""
            own = os.environ.get("SMTP_FROM", "").lower()
            with connect(path) as db:
                added = ingest(db, "imap:" + account + ":" + epoch + ":" + str(uid),
                               sender, str(msg.get("Subject", "(No subject)")), body,
                               now(), auto_eligible=not automated and not oversized and sender.lower() != own
                               and uid > cutoff, reply_message_id=message_id)
                db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",
                           (cursor_key, epoch + ":" + str(uid)))
                count += int(added)
    return count


def deliver(recipient, subject, body, reply_message_id=""):
    if not smtp_ready():
        raise ValueError("Outbound mail is disabled")
    sender = address(os.environ["SMTP_FROM"])
    msg = EmailMessage()
    msg["From"], msg["To"] = sender, address(recipient)
    msg["Subject"] = "Re: " + " ".join(subject.splitlines())[:200].removeprefix("Re: ")
    msg["Auto-Submitted"] = "auto-replied"
    if reply_message_id and re.fullmatch(r"<[A-Za-z0-9.!#$%&'*+/=?^_{|}~-]+@[A-Za-z0-9.-]+>", reply_message_id):
        msg["In-Reply-To"] = reply_message_id
        msg["References"] = reply_message_id
    msg.set_content(body)
    context = ssl.create_default_context()
    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT", "587")), timeout=30) as smtp:
        smtp.ehlo()
        smtp.starttls(context=context)
        smtp.ehlo()
        if os.environ.get("SMTP_USER"):
            smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)


def drain_one(path):
    if not smtp_ready():
        return False
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT * FROM outbox WHERE state='queued' ORDER BY id LIMIT 1").fetchone()
        if not row:
            return False
        item = dict(row)
        item["reply_message_id"] = db.execute("SELECT reply_message_id FROM messages WHERE id=?",
                                             (item["message_id"],)).fetchone()[0]
        if item["origin"] == "auto":
            message = db.execute("SELECT subject,body FROM messages WHERE id=?", (item["message_id"],)).fetchone()
            knowledge = rows(db, "SELECT * FROM knowledge WHERE enabled=1")
            answer = auto_answer(message["body"], message["subject"], knowledge)
            if setting(db, "auto_reply") != "on" or answer != item["body"]:
                db.execute("DELETE FROM outbox WHERE id=?", (item["id"],))
                db.execute("UPDATE messages SET status='review',version=version+1 WHERE id=?", (item["message_id"],))
                audit(db, "worker", "auto_queue_cancelled", item["message_id"])
                return True
        db.execute("UPDATE outbox SET state='sending',updated=? WHERE id=?", (now(), item["id"]))
        db.execute("UPDATE messages SET status='sending' WHERE id=?", (item["message_id"],))
    try:
        deliver(item["recipient"], item["subject"], item["body"], item["reply_message_id"])
    except Exception:
        # SMTP may have accepted the message before the connection failed.
        state = "uncertain"
    else:
        state = "sent"
    with connect(path) as db:
        db.execute("UPDATE outbox SET state=?,updated=? WHERE id=?", (state, now(), item["id"]))
        db.execute("UPDATE messages SET status=? WHERE id=?", (state, item["message_id"]))
        audit(db, "worker", "delivery_" + state, item["message_id"])
    return True
