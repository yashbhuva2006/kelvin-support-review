import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from supportdesk.app import create_app
from supportdesk import db as store
from supportdesk.engine import analyze, auto_answer
from supportdesk.mail import drain_one, sync_inbox
from supportdesk.privacy import redact


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "test.sqlite3")
        self.env = patch.dict(os.environ, {"AI_ENABLED": "0", "OLLAMA_ENABLED": "0", "MAIL_SEND_ENABLED": "0"}, clear=False)
        self.env.start()
        self.app = create_app({"TESTING": True, "DATABASE": self.path,
                               "PASSWORD": "test-password", "SECRET_KEY": "test-secret"})
        with store.connect(self.path) as db:
            ingest = self.app.extensions["ingest"]
            ingest(db, "demo:test1", "test1@example.test", "Test request", "Please help.", "2026-01-01")
            ingest(db, "demo:test2", "test2@example.test", "Safety test", "There is smoke.", "2026-01-02")
        self.client = self.app.test_client()
        self.client.get("/login")
        with self.client.session_transaction() as s:
            token = s["csrf"]
        self.client.post("/login", data={"csrf": token, "password": "test-password"})
        with self.client.session_transaction() as s:
            self.token = s["csrf"]

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def post(self, url, **data):
        return self.client.post(url, data={"csrf": self.token, **data}, follow_redirects=True)

    def test_connected_pages_and_export(self):
        for url in ("/", "/inbox", "/inbox/1", "/tickets", "/knowledge", "/activity", "/settings"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        exported = self.client.get("/export").get_json()
        self.assertEqual(len(exported), 2)
        self.assertTrue(any(m["category"] == "safety" and m["priority"] == "urgent" for m in exported))
        self.assertEqual(self.client.post("/settings", data={"workspace": "Bad"}).status_code, 400)
        self.post("/settings", workspace="Acme Support")
        self.assertIn(b"Acme Support", self.client.get("/").data)

    def test_import_dedup_and_knowledge_regeneration(self):
        entries = [{"sender": "customer@example.com", "subject": "Hours",
                    "body": "When are you open?", "received": "2026-01-01T00:00:00Z"}]
        def upload():
            import io
            return self.client.post("/import", data={"csrf": self.token,
                "file": (io.BytesIO(json.dumps(entries).encode()), "mail.json")},
                content_type="multipart/form-data", follow_redirects=True)
        upload()
        upload()
        self.post("/knowledge", title="Hours", content="Our published hours are 9 to 5.",
                  trigger="When are you open?", enabled="on")
        with store.connect(self.path) as db:
            rows = store.rows(db, "SELECT * FROM messages WHERE sender='customer@example.com'")
        self.assertEqual(len(rows), 1)
        m = rows[0]
        self.post(f"/inbox/{m['id']}", action="regenerate", version=str(m["version"]))
        with store.connect(self.path) as db:
            row = db.execute("SELECT * FROM messages WHERE id=?", (m["id"],)).fetchone()
        self.assertEqual(row["engine"], "knowledge")
        self.assertIn("9 to 5", row["draft"])

    def test_approval_and_demo_delivery_block(self):
        self.post("/inbox/1", action="approve", version="1", draft="Hello")
        with store.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM messages WHERE id=1").fetchone()[0], "review")
        self.post("/inbox/1", action="approve", version="1", draft="Hello", verified="yes")
        with patch.dict(os.environ, {"MAIL_SEND_ENABLED": "1", "SMTP_HOST": "smtp.example.com",
                                     "SMTP_FROM": "support@example.com"}):
            self.post("/inbox/1", action="queue", version="2", draft="Hello", verified="yes")
        with store.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM messages WHERE id=1").fetchone()[0], "approved")
            self.assertEqual(db.execute("SELECT count(*) FROM outbox").fetchone()[0], 0)

    def test_escalation_and_reopen(self):
        self.post("/inbox/1", action="escalate", version="1", destination="Service operations")
        with store.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM messages WHERE id=1").fetchone()[0], "escalated")
            self.assertEqual(db.execute("SELECT detail FROM audit WHERE action='message_escalated'").fetchone()[0],
                             "Service operations")
        self.post("/inbox/1", action="reopen", version="2")
        with store.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM messages WHERE id=1").fetchone()[0], "review")

    def test_auto_policy_and_cancellation(self):
        knowledge = [{"id": 1, "enabled": 1, "auto_reply": 1, "trigger": "When are you open?",
                      "content": "See our published opening hours.", "title": "Hours"}]
        self.assertIsNone(auto_answer("When are you open? My password leaked", "Help", knowledge))
        self.assertIsNone(auto_answer("When are you open?", "Smoke", knowledge))
        self.assertEqual(auto_answer("Hello there", "Hello", []),
                         "Thank you for contacting us. We have received your message.")
        self.assertIsNone(auto_answer("Please refund my payment", "Refund", []))
        self.assertEqual(auto_answer("When are you open?", "Hours", knowledge), knowledge[0]["content"])
        with store.connect(self.path) as db:
            db.execute("INSERT INTO knowledge(title,content,trigger,enabled,auto_reply) VALUES (?,?,?,?,?)",
                       ("Hours", knowledge[0]["content"], knowledge[0]["trigger"], 1, 1))
            store.save_setting(db, "auto_reply", "on")
        with patch.dict(os.environ, {"MAIL_SEND_ENABLED": "1", "SMTP_HOST": "smtp.example.com",
                                     "SMTP_FROM": "support@example.com"}):
            with store.connect(self.path) as db:
                self.app.extensions["ingest"](db, "imap:test:1:1", "customer@example.com",
                    "Hours", "When are you open?", "2026-01-01", auto_eligible=True)
                store.save_setting(db, "auto_reply", "off")
            with patch("supportdesk.mail.deliver") as send:
                self.assertTrue(drain_one(self.path))
                send.assert_not_called()
        with store.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM outbox").fetchone()[0], 0)

    def test_ai_failure_and_redaction(self):
        self.assertNotIn("1234 5678 9012", redact("Aadhaar 1234 5678 9012"))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fake"}):
            with patch("supportdesk.engine.openai_draft", side_effect=OSError("offline")):
                result = analyze("Hours", "When are you open?", [], ai_enabled=True)
        self.assertEqual(result["engine"], "rules")
        self.assertIn("Manual review", result["reason"])

    def test_structured_ai_draft(self):
        knowledge = [{"id": 7, "enabled": 1, "title": "Opening hours", "content": "Open 9 to 5.", "trigger": ""}]
        response = {"category": "general", "priority": "normal", "draft": "We open 9 to 5.",
                    "citations": [7], "reason": "Published hours."}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fake"}):
            with patch("supportdesk.engine.openai_draft", return_value=response):
                result = analyze("Opening hours", "What are your hours?", knowledge, True)
        self.assertEqual(result["engine"], "openai")
        self.assertEqual(result["citations"], [7])
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fake"}):
            with patch("supportdesk.engine.openai_draft", return_value={**response, "citations": [999]}):
                self.assertEqual(analyze("Opening hours", "What are your hours?", knowledge, True)["engine"], "rules")

    def test_imap_initialization_and_new_mail(self):
        from email.message import EmailMessage
        from unittest.mock import MagicMock
        msg = EmailMessage()
        msg["From"] = "customer@example.com"
        msg["Subject"] = "Service request"
        msg.set_content("When is my repair?")
        client = MagicMock()
        client.select.return_value = ("OK", [b"2"])
        client.response.return_value = ("UIDVALIDITY", [b"123"])
        client.uid.side_effect = [("OK", [b"1"]), ("OK", [b"1 2"]),
                                  ("OK", [(b"2 (BODY[])", msg.as_bytes())])]
        with patch.dict(os.environ, {"IMAP_HOST": "imap.example.com", "IMAP_USER": "user",
                                     "IMAP_PASSWORD": "fake", "IMAP_BACKFILL": "0"}):
            with patch("supportdesk.mail.imaplib.IMAP4_SSL") as factory:
                factory.return_value.__enter__.return_value = client
                self.assertEqual(sync_inbox(self.path, self.app.extensions["ingest"]), 0)
                self.assertEqual(sync_inbox(self.path, self.app.extensions["ingest"]), 1)
        with store.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages WHERE sender=?",
                                        ("customer@example.com",)).fetchone()[0], 1)

    def test_ticket_matching_and_delivery(self):
        import io
        payload = {"exported_at": "2026-01-01", "tickets": [
            {"ticket": "SR-12345", "product": "Washer", "status": "scheduled",
             "visit_date": "2026-01-03", "slot": "10:00-13:00", "customer_email": "customer@example.com"}]}
        self.client.post("/tickets", data={"csrf": self.token,
            "file": (io.BytesIO(json.dumps(payload).encode()), "tickets.json")},
            content_type="multipart/form-data")
        with store.connect(self.path) as db:
            self.app.extensions["ingest"](db, "import:test", "customer@example.com",
                "Service SR-12345", "When is my appointment?", "2026-01-01")
            m = dict(db.execute("SELECT * FROM messages WHERE source_key='import:test'").fetchone())
        self.assertIn("2026-01-03", m["draft"])
        self.post(f"/inbox/{m['id']}", action="approve", version="1", draft=m["draft"], verified="yes")
        with patch.dict(os.environ, {"MAIL_SEND_ENABLED": "1", "SMTP_HOST": "smtp.example.com",
                                     "SMTP_FROM": "support@example.com"}):
            self.post(f"/inbox/{m['id']}", action="queue", version="2", draft=m["draft"], verified="yes")
            with patch("supportdesk.mail.deliver") as send:
                self.assertTrue(drain_one(self.path))
                send.assert_called_once()
                self.assertFalse(drain_one(self.path))
        with store.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT status FROM messages WHERE id=?", (m["id"],)).fetchone()[0], "sent")


if __name__ == "__main__":
    unittest.main()
