import csv
import hashlib
import io
import json
import os
import secrets
import threading
import time
from datetime import timedelta
from pathlib import Path

from flask import Flask, Response, abort, flash, redirect, render_template, request, session, url_for

from . import db as store
from . import tickets
from .engine import analyze, auto_answer, local_enabled
from .mail import address, imap_ready, smtp_ready, sync_inbox

ROOT = Path(__file__).resolve().parents[1]
_attempts = {}
_lock = threading.Lock()


def mark_repeat(db, result, subject, body, exclude=None):
    found = tickets.refs(subject + "\n" + body)
    if len(found) != 1:
        return
    ref = found[0]
    rows = db.execute("""SELECT id,subject,body FROM messages WHERE
      lower(subject || ' ' || body) LIKE ? OR lower(subject || ' ' || body) LIKE ?""",
      ("%" + ref.lower() + "%", "%" + ref.replace("-", " ").lower() + "%"))
    if any(r["id"] != exclude and ref in tickets.refs(r["subject"] + "\n" + r["body"]) for r in rows):
        if result["priority"] == "normal":
            result["priority"] = "high"
        result["reason"] += " This reference appeared earlier. Check the conversation history."


def create_app(config=None):
    production = os.environ.get("SUPPORT_MODE") == "production"
    secret = os.environ.get("SUPPORT_SECRET", "")
    password = os.environ.get("SUPPORT_PASSWORD", "")
    if production and (len(secret) < 32 or len(password) < 12):
        raise RuntimeError("Production requires SUPPORT_SECRET (32+ chars) and SUPPORT_PASSWORD (12+ chars).")
    app = Flask(__name__)
    app.config.update(SECRET_KEY=secret or secrets.token_hex(32),
                      PASSWORD=password or "demo-pass",
                      DATABASE=os.environ.get("SUPPORT_DB", str(ROOT / "instance" / "support.sqlite3")),
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=production, MAX_CONTENT_LENGTH=2 * 1024 * 1024,
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
                      DEMO=not production and os.environ.get("SUPPORT_DEMO", "1") == "1")
    if config:
        app.config.update(config)
    path = app.config["DATABASE"]
    store.init(path)

    def ingest(db, key, sender, subject, body, received, auto_eligible=False, reply_message_id=""):
        if db.execute("SELECT 1 FROM messages WHERE source_key=?", (key,)).fetchone():
            return False
        knowledge = store.rows(db, "SELECT * FROM knowledge WHERE enabled=1")
        result = analyze(subject, body, knowledge, os.environ.get("AI_ENABLED") == "1" and not key.startswith("demo:"),
                         local_allowed=not key.startswith("demo:"))
        ticket = tickets.match(db, subject, body, sender)
        if result["category"] in ("service", "general"):
            suggestion = tickets.suggestion(ticket, sender)
            if suggestion:
                result.update(draft=suggestion, engine="ticket_snapshot",
                              reason="Snapshot matches the sender address. Verify identity and the live record before sending.",
                              citations=[])
        mark_repeat(db, result, subject, body)
        cur = db.execute("""INSERT OR IGNORE INTO messages
          (source_key,sender,subject,body,received,category,priority,draft,rationale,citations,engine,created,reply_message_id)
          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          (key, sender, subject, body, received, result["category"], result["priority"],
           result["draft"], result["reason"], json.dumps(result["citations"]), result["engine"], store.now(), reply_message_id))
        if not cur.rowcount:
            return False
        mid = cur.lastrowid
        store.audit(db, "ingest", "message_received", mid, result["engine"])
        if (auto_eligible and store.setting(db, "auto_reply") == "on" and smtp_ready()):
            answer = auto_answer(body, subject, knowledge)
            recent = db.execute("""SELECT 1 FROM outbox WHERE lower(recipient)=lower(?)
              AND origin='auto' AND state IN ('queued','sending','sent','uncertain')
              AND datetime(updated) > datetime('now','-1 day') LIMIT 1""", (sender,)).fetchone()
            if answer and not recent and not sender.lower().endswith((".test", ".invalid")):
                queue(db, mid, sender, subject, answer, "auto")
                db.execute("UPDATE messages SET status='queued',draft=?,version=version+1 WHERE id=?",
                           (answer, mid))
                store.audit(db, "policy", "auto_queued", mid, "Exact approved FAQ")
        return True

    def queue(db, mid, sender, subject, draft, origin="manual"):
        address(sender)
        row = db.execute("SELECT source_key FROM messages WHERE id=?", (mid,)).fetchone()
        if row["source_key"].startswith("demo:") or sender.lower().endswith((".test", ".invalid")):
            raise ValueError("Demo recipients cannot be emailed.")
        db.execute("""INSERT INTO outbox(message_id,recipient,subject,body,updated,origin) VALUES (?,?,?,?,?,?)
          ON CONFLICT(message_id) DO UPDATE SET recipient=excluded.recipient,subject=excluded.subject,
          body=excluded.body,updated=excluded.updated,origin=excluded.origin,state='queued'
          WHERE outbox.state='failed'""", (mid, sender, subject, draft, store.now(), origin))

    app.extensions["ingest"] = ingest
    if app.config["DEMO"]:
        with store.connect(path) as db:
            if not db.execute("SELECT 1 FROM settings WHERE key='seeded'").fetchone():
                sample = json.loads((ROOT / "data/sample.json").read_text(encoding="utf-8"))
                tickets.load(db, sample["open_tickets_export"])
                if not db.execute("SELECT 1 FROM knowledge LIMIT 1").fetchone():
                    db.execute("""INSERT INTO knowledge(title,content,trigger,enabled,auto_reply)
                      VALUES (?,?,?,1,0)""", (
                        "Demo · Installation booking",
                        "Thank you for your installation inquiry. Please use your service booking channel "
                        "to request a visit with your appliance model and location.",
                        sample["inbox"][22]["body"]))
                for m in sample["inbox"]:
                    ingest(db, "demo:" + m["id"], m["id"] + "@example.test",
                           m["subject"], m["body"], m["received"])
                store.save_setting(db, "seeded", "1")
                store.audit(db, "system", "demo_seeded")

    @app.before_request
    def protect():
        if request.endpoint in ("static", "health"):
            return
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(32)
        if request.method == "POST":
            token = request.form.get("csrf", "")
            if not secrets.compare_digest(token.encode(), session["csrf"].encode()):
                abort(400)
        if request.endpoint != "login" and not session.get("authenticated"):
            return redirect(url_for("login"))

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        response.headers["Cache-Control"] = "no-store"
        if production:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.context_processor
    def shared():
        with store.connect(path) as db:
            name = store.setting(db, "workspace")
            pending = db.execute("SELECT count(*) FROM messages WHERE status='review'").fetchone()[0]
        return {"workspace": name, "pending_count": pending, "csrf": session.get("csrf", ""),
                "demo": app.config["DEMO"], "ai_on": local_enabled() or (os.environ.get("AI_ENABLED") == "1" and bool(os.environ.get("OPENAI_API_KEY"))),
                "imap_on": imap_ready(), "smtp_on": smtp_ready()}

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            ip = request.remote_addr or "unknown"
            with _lock:
                recent = [t for t in _attempts.get(ip, []) if time.monotonic() - t < 300]
                if len(recent) >= 10:
                    return render_template("login.html", error="Too many attempts. Try again in five minutes."), 429
                if not secrets.compare_digest(request.form.get("password", "").encode(), app.config["PASSWORD"].encode()):
                    _attempts[ip] = recent + [time.monotonic()]
                    return render_template("login.html", error="Incorrect password."), 401
                _attempts.pop(ip, None)
            session.clear()
            session["authenticated"] = True
            session["csrf"] = secrets.token_urlsafe(32)
            session.permanent = True
            with store.connect(path) as db:
                store.audit(db, "operator", "signed_in")
            return redirect(url_for("overview"))
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    def overview():
        with store.connect(path) as db:
            counts = {r["status"]: r["n"] for r in store.rows(db, "SELECT status,count(*) n FROM messages GROUP BY status")}
            priorities = store.rows(db, "SELECT * FROM messages WHERE status='review' ORDER BY CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 ELSE 2 END, id DESC LIMIT 6")
            activity = store.rows(db, "SELECT * FROM audit ORDER BY id DESC LIMIT 6")
            categories = store.rows(db, "SELECT category,count(*) n FROM messages GROUP BY category ORDER BY n DESC")
        return render_template("overview.html", counts=counts, priorities=priorities, activity=activity, categories=categories)

    @app.get("/inbox")
    def inbox():
        status = request.args.get("status", "")
        query = request.args.get("q", "")[:200]
        params = []
        clauses = []
        if status in ("review", "approved", "escalated", "queued", "sending", "sent", "uncertain", "closed", "failed"):
            clauses.append("status=?")
            params.append(status)
        if query:
            clauses.append("(subject LIKE ? OR sender LIKE ? OR body LIKE ?)")
            params.extend(["%" + query + "%"] * 3)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        try:
            page = max(1, int(request.args.get("page", 1)))
        except ValueError:
            page = 1
        with store.connect(path) as db:
            total = db.execute("SELECT count(*) FROM messages" + where, params).fetchone()[0]
            pages = max(1, (total + 24) // 25)
            page = min(page, pages)
            items = store.rows(db, "SELECT * FROM messages" + where + " ORDER BY id DESC LIMIT 25 OFFSET ?", params + [(page - 1) * 25])
        return render_template("inbox.html", items=items, status=status, q=query, page=page, pages=pages, total=total)

    @app.get("/export")
    def export():
        with store.connect(path) as db:
            data = store.rows(db, "SELECT * FROM messages ORDER BY id")
            store.audit(db, "operator", "messages_exported", detail=str(len(data)))
        return Response(json.dumps(data, ensure_ascii=False, indent=2), mimetype="application/json",
                        headers={"Content-Disposition": "attachment; filename=support-messages.json"})

    @app.route("/inbox/<int:mid>", methods=["GET", "POST"])
    def message(mid):
        with store.connect(path) as db:
            row = db.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
            if not row:
                abort(404)
            m = dict(row)
            if request.method == "POST":
                action = request.form.get("action")
                version = request.form.get("version", "")
                if action == "reopen" and m["status"] in ("failed", "escalated", "closed") and str(m["version"]) == version:
                    if m["status"] == "failed":
                        failed = db.execute("SELECT 1 FROM outbox WHERE message_id=? AND state='failed'", (mid,)).fetchone()
                        if not failed:
                            abort(409)
                    db.execute("UPDATE messages SET status='review',version=version+1 WHERE id=?", (mid,))
                    store.audit(db, "operator", "message_reopened", mid)
                    flash("Message reopened for review.", "success")
                    return redirect(url_for("message", mid=mid))
                if str(m["version"]) != version or m["status"] not in ("review", "approved"):
                    flash("This message changed. Reload before editing.", "error")
                    return redirect(url_for("message", mid=mid))
                draft = request.form.get("draft", "").strip()
                if action == "escalate":
                    destination = request.form.get("destination", "").strip()
                    if not destination or len(destination) > 200:
                        flash("Enter an escalation destination or reason (up to 200 characters).", "error")
                        return redirect(url_for("message", mid=mid))
                    changed = db.execute("UPDATE messages SET status='escalated',version=version+1 WHERE id=? AND version=?",
                                         (mid, m["version"])).rowcount
                    if not changed:
                        abort(409)
                    store.audit(db, "operator", "message_escalated", mid, destination)
                    flash("Escalation recorded.", "success")
                    return redirect(url_for("message", mid=mid))
                if action == "regenerate":
                    knowledge = store.rows(db, "SELECT * FROM knowledge WHERE enabled=1")
                    result = analyze(m["subject"], m["body"], knowledge,
                                     os.environ.get("AI_ENABLED") == "1" and not m["source_key"].startswith("demo:"))
                    ticket = tickets.match(db, m["subject"], m["body"], m["sender"])
                    suggestion = tickets.suggestion(ticket, m["sender"])
                    if suggestion and result["category"] in ("service", "general"):
                        result.update(draft=suggestion, engine="ticket_snapshot", citations=[],
                                      reason="Verify the customer and current service record before sending.")
                    mark_repeat(db, result, m["subject"], m["body"], mid)
                    changed = db.execute("""UPDATE messages SET draft=?,category=?,priority=?,rationale=?,
                      citations=?,engine=?,status='review',version=version+1 WHERE id=? AND version=?""",
                      (result["draft"], result["category"], result["priority"], result["reason"],
                       json.dumps(result["citations"]), result["engine"], mid, m["version"])).rowcount
                    if not changed:
                        abort(409)
                    store.audit(db, "operator", "draft_regenerated", mid, result["engine"])
                    flash("Draft regenerated using the current knowledge base.", "success")
                    return redirect(url_for("message", mid=mid))
                if action in ("save", "approve", "queue") and (not draft or len(draft) > 4000):
                    flash("Enter a reply of up to 4,000 characters.", "error")
                elif action in ("approve", "queue") and request.form.get("verified") != "yes":
                    flash("Confirm the recipient and facts before approval.", "error")
                elif action == "queue" and not smtp_ready():
                    flash("Outbound email is disabled or unconfigured.", "error")
                elif action == "queue" and m["status"] != "approved":
                    flash("Approve the draft before queuing delivery.", "error")
                elif action in ("save", "approve", "queue", "close"):
                    if action == "queue" and draft != m["draft"]:
                        flash("Save and approve edits before queuing.", "error")
                        return redirect(url_for("message", mid=mid))
                    new_status = {"save": "review", "approve": "approved", "queue": "queued", "close": "closed"}[action]
                    changed = db.execute("UPDATE messages SET draft=?,status=?,version=version+1 WHERE id=? AND version=?",
                                         (draft or m["draft"], new_status, mid, m["version"])).rowcount
                    if not changed:
                        abort(409)
                    if action == "queue":
                        try:
                            queue(db, mid, m["sender"], m["subject"], draft)
                        except ValueError as e:
                            db.rollback()
                            flash(str(e), "error")
                            return redirect(url_for("message", mid=mid))
                    store.audit(db, "operator", "message_" + new_status, mid)
                    flash("Message " + new_status + ".", "success")
                return redirect(url_for("message", mid=mid))
            ids = json.loads(m["citations"])
            knowledge = [dict(r) for r in db.execute("SELECT * FROM knowledge") if r["id"] in ids]
            ticket = tickets.match(db, m["subject"], m["body"], m["sender"])
            events = store.rows(db, "SELECT * FROM audit WHERE message_id=? ORDER BY id DESC", (mid,))
        return render_template("message.html", m=m, knowledge=knowledge, events=events, ticket=ticket)

    @app.route("/tickets", methods=["GET", "POST"])
    def ticket_list():
        if request.method == "POST":
            try:
                upload = request.files.get("file")
                if not upload:
                    raise ValueError("Choose a JSON export.")
                payload = json.loads(upload.read().decode("utf-8-sig"))
                if isinstance(payload, dict) and "open_tickets_export" in payload:
                    payload = payload["open_tickets_export"]
                with store.connect(path) as db:
                    count = tickets.load(db, payload)
                    store.audit(db, "operator", "tickets_imported", detail=str(count))
                flash(f"Imported {count} service records.", "success")
            except (ValueError, TypeError, AttributeError, UnicodeError):
                flash("Invalid ticket export. Check the JSON format and references.", "error")
            return redirect(url_for("ticket_list"))
        with store.connect(path) as db:
            items = store.rows(db, "SELECT * FROM tickets ORDER BY ref LIMIT 500")
        return render_template("tickets.html", items=items)

    @app.post("/import")
    def import_messages():
        upload = request.files.get("file")
        if not upload or not upload.filename:
            flash("Choose a CSV or JSON file.", "error")
            return redirect(url_for("inbox"))
        try:
            content = upload.read().decode("utf-8-sig")
            if upload.filename.lower().endswith(".csv"):
                entries = list(csv.DictReader(io.StringIO(content)))
            else:
                data = json.loads(content)
                entries = data["inbox"] if isinstance(data, dict) else data
            if not isinstance(entries, list) or len(entries) > 500:
                raise ValueError("Import must contain at most 500 messages.")
            validated = []
            for m in entries:
                sender = address(m.get("sender", ""))
                subject, body = str(m.get("subject", "")), str(m.get("body", ""))
                received = str(m.get("received") or store.now())
                if not subject or not body or len(subject) > 500 or len(body) > 50000:
                    raise ValueError("Each message needs a subject and body within size limits.")
                key = hashlib.sha256(json.dumps([sender.lower(), subject, body, received]).encode()).hexdigest()
                validated.append(("import:" + key, sender, subject, body, received))
            with store.connect(path) as db:
                n = sum(int(ingest(db, *item)) for item in validated)
                store.audit(db, "operator", "import_completed", detail=str(n))
            flash(f"Imported {n} new messages.", "success")
        except (ValueError, TypeError, KeyError, AttributeError, UnicodeError) as e:
            flash("Import failed. Use sender, subject, body and received columns. " + str(e)[:120], "error")
        return redirect(url_for("inbox"))

    @app.post("/sync")
    def sync():
        try:
            count = sync_inbox(path, ingest)
            flash(f"Synced {count} new messages.", "success")
        except Exception:
            flash("Mailbox sync failed. Check the server's IMAP configuration.", "error")
        return redirect(url_for("inbox"))

    @app.route("/knowledge", methods=["GET", "POST"])
    def knowledge():
        with store.connect(path) as db:
            if request.method == "POST":
                title = request.form.get("title", "").strip()
                content = request.form.get("content", "").strip()
                trigger = request.form.get("trigger", "").strip()
                auto = request.form.get("auto_reply") == "on"
                if not title or not content or len(title) > 150 or len(content) > 3000 or len(trigger) > 500 or (auto and not trigger):
                    flash("Provide a title, answer and an exact trigger for automatic replies.", "error")
                else:
                    kid = request.form.get("id", "")
                    values = (title, content, trigger, int(request.form.get("enabled") == "on"), int(auto))
                    if kid.isdigit():
                        db.execute("UPDATE knowledge SET title=?,content=?,trigger=?,enabled=?,auto_reply=? WHERE id=?", values + (int(kid),))
                    else:
                        db.execute("INSERT INTO knowledge(title,content,trigger,enabled,auto_reply) VALUES (?,?,?,?,?)", values)
                    store.audit(db, "operator", "knowledge_saved")
                    flash("Knowledge article saved.", "success")
                    return redirect(url_for("knowledge"))
            items = store.rows(db, "SELECT * FROM knowledge ORDER BY id DESC")
        edit_id = request.args.get("edit", type=int)
        edit = next((k for k in items if k["id"] == edit_id), None)
        return render_template("knowledge.html", items=items, edit=edit)

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        with store.connect(path) as db:
            if request.method == "POST":
                name = request.form.get("workspace", "").strip()
                auto = request.form.get("auto_reply") == "on"
                if not name or len(name) > 80:
                    flash("Enter a workspace name up to 80 characters.", "error")
                elif auto and not (smtp_ready() and imap_ready()):
                    flash("Configure IMAP and outbound SMTP before enabling automatic replies.", "error")
                else:
                    store.save_setting(db, "workspace", name)
                    store.save_setting(db, "auto_reply", "on" if auto else "off")
                    store.audit(db, "operator", "settings_saved")
                    flash("Settings saved.", "success")
                    return redirect(url_for("settings"))
            auto = store.setting(db, "auto_reply") == "on"
        return render_template("settings.html", auto=auto)

    @app.get("/activity")
    def activity():
        with store.connect(path) as db:
            events = store.rows(db, "SELECT * FROM audit ORDER BY id DESC LIMIT 250")
            outbox = store.rows(db, "SELECT id,message_id,state,updated FROM outbox ORDER BY id DESC LIMIT 100")
        return render_template("activity.html", events=events, outbox=outbox)

    @app.post("/outbox/<int:oid>/resolve")
    def resolve(oid):
        state = request.form.get("state")
        if state not in ("sent", "failed") or request.form.get("confirmed") != "yes":
            abort(400)
        with store.connect(path) as db:
            row = db.execute("SELECT * FROM outbox WHERE id=? AND state IN ('uncertain','sending')", (oid,)).fetchone()
            if not row:
                abort(409)
            db.execute("UPDATE outbox SET state=?,updated=? WHERE id=?", (state, store.now(), oid))
            db.execute("UPDATE messages SET status=?,version=version+1 WHERE id=?", (state, row["message_id"]))
            store.audit(db, "operator", "delivery_reconciled_" + state, row["message_id"])
        flash("Delivery record reconciled.", "success")
        return redirect(url_for("activity"))

    return app
