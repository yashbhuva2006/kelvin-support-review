import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS messages (
          id INTEGER PRIMARY KEY, source_key TEXT NOT NULL UNIQUE,
          sender TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
          received TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'review',
          category TEXT NOT NULL, priority TEXT NOT NULL, draft TEXT NOT NULL,
          rationale TEXT NOT NULL, citations TEXT NOT NULL DEFAULT '[]',
          engine TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
          reply_message_id TEXT NOT NULL DEFAULT '',
          created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS knowledge (
          id INTEGER PRIMARY KEY, title TEXT NOT NULL, content TEXT NOT NULL,
          trigger TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 1,
          auto_reply INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS tickets (
          ref TEXT PRIMARY KEY, product TEXT NOT NULL, status TEXT NOT NULL,
          visit_date TEXT NOT NULL, slot TEXT NOT NULL, customer_email TEXT NOT NULL,
          exported_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS audit (
          id INTEGER PRIMARY KEY, at TEXT NOT NULL, actor TEXT NOT NULL,
          action TEXT NOT NULL, message_id INTEGER, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS outbox (
          id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL UNIQUE REFERENCES messages(id),
          recipient TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'queued', updated TEXT NOT NULL,
          origin TEXT NOT NULL DEFAULT 'manual');
        CREATE INDEX IF NOT EXISTS idx_messages_status ON messages(status,id);
        CREATE INDEX IF NOT EXISTS idx_outbox_state ON outbox(state,id);
        CREATE INDEX IF NOT EXISTS idx_audit_message ON audit(message_id,id);
        """)
        if "origin" not in {r["name"] for r in db.execute("PRAGMA table_info(outbox)")}:
            db.execute("ALTER TABLE outbox ADD COLUMN origin TEXT NOT NULL DEFAULT 'manual'")
        if "reply_message_id" not in {r["name"] for r in db.execute("PRAGMA table_info(messages)")}:
            db.execute("ALTER TABLE messages ADD COLUMN reply_message_id TEXT NOT NULL DEFAULT ''")
        db.execute("INSERT OR IGNORE INTO settings VALUES ('workspace', 'Support Workspace')")
        db.execute("INSERT OR IGNORE INTO settings VALUES ('auto_reply', 'off')")


def setting(db, key, default=""):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def save_setting(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))


def audit(db, actor, action, message_id=None, detail=""):
    db.execute("INSERT INTO audit(at,actor,action,message_id,detail) VALUES (?,?,?,?,?)",
               (now(), actor, action, message_id, detail))


def rows(db, sql, params=()):
    return [dict(r) for r in db.execute(sql, params).fetchall()]
