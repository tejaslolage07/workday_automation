"""SQLite storage. One short-lived connection per operation (cheap for SQLite, thread-safe)."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at TEXT NOT NULL);
-- the user's standardised Workday answers (personal, address, experience, disclosures, ...)
CREATE TABLE IF NOT EXISTS profiles (
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  data TEXT NOT NULL, updated_at TEXT NOT NULL);
-- the resume itself lives in the database (BLOB), as requested
CREATE TABLE IF NOT EXISTS resumes (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  filename TEXT NOT NULL, content_type TEXT NOT NULL, content BLOB NOT NULL,
  uploaded_at TEXT NOT NULL, is_active INTEGER NOT NULL DEFAULT 1);
-- answers to tenant-specific application questions, learned over time
CREATE TABLE IF NOT EXISTS answer_bank (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  question TEXT NOT NULL, norm_question TEXT NOT NULL, answer TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'user', created_at TEXT NOT NULL,
  UNIQUE(user_id, norm_question));
-- one Workday account per (user, tenant); the password is encrypted but recoverable
CREATE TABLE IF NOT EXISTS workday_accounts (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  tenant TEXT NOT NULL, host TEXT NOT NULL, email TEXT NOT NULL, password_enc TEXT NOT NULL,
  verified INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
  UNIQUE(user_id, tenant));
CREATE TABLE IF NOT EXISTS applications (
  id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  url TEXT NOT NULL, company TEXT, tenant TEXT, job_title TEXT, location TEXT, job_req_id TEXT,
  status TEXT NOT NULL, dry_run INTEGER NOT NULL DEFAULT 1, current_step TEXT,
  error TEXT, started_at TEXT NOT NULL, finished_at TEXT, submitted_at TEXT);
CREATE TABLE IF NOT EXISTS run_events (
  id INTEGER PRIMARY KEY, application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  ts TEXT NOT NULL, level TEXT NOT NULL, step TEXT, message TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_events_app ON run_events(application_id, id);
-- questions the automation could not answer; the run pauses until the user responds
CREATE TABLE IF NOT EXISTS pending_questions (
  id INTEGER PRIMARY KEY, application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  field_key TEXT, label TEXT NOT NULL, widget TEXT NOT NULL, options TEXT, required INTEGER NOT NULL DEFAULT 1,
  answer TEXT, status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL,
  skippable INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS user_settings (
  user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, data TEXT NOT NULL);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init() -> None:
    with connect() as c:
        c.executescript(SCHEMA)
        # databases created before a column existed: add it (CREATE TABLE IF NOT EXISTS leaves old tables alone)
        have = {r["name"] for r in c.execute("PRAGMA table_info(pending_questions)")}
        if "skippable" not in have:
            c.execute("ALTER TABLE pending_questions ADD COLUMN skippable INTEGER NOT NULL DEFAULT 0")


def rows(sql: str, *args) -> list[dict]:
    with connect() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def one(sql: str, *args) -> dict | None:
    with connect() as c:
        r = c.execute(sql, args).fetchone()
        return dict(r) if r else None


def execute(sql: str, *args) -> int:
    with connect() as c:
        return c.execute(sql, args).lastrowid


def jloads(s: str | None, default=None):
    return json.loads(s) if s else default
