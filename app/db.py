import os, sqlite3
from contextlib import contextmanager
from pathlib import Path

DATA = Path(os.getenv("DATA_DIR", "data"))
(DATA / "files").mkdir(parents=True, exist_ok=True)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE, salt BLOB, pw BLOB);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER, expires REAL);
CREATE TABLE IF NOT EXISTS login_attempts(ip TEXT, email TEXT, attempted REAL);
CREATE INDEX IF NOT EXISTS attempts_time ON login_attempts(attempted);
CREATE INDEX IF NOT EXISTS attempts_ip ON login_attempts(ip);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER, name TEXT,
  status TEXT DEFAULT 'processing');
CREATE TABLE IF NOT EXISTS trash(file_id INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE, removed INTEGER);
CREATE TABLE IF NOT EXISTS shares(file_id INTEGER, user_id INTEGER, PRIMARY KEY(file_id, user_id));
CREATE TABLE IF NOT EXISTS organization(
  user_id INTEGER, file_id INTEGER, folder TEXT DEFAULT '', favorite INTEGER DEFAULT 0,
  PRIMARY KEY(user_id,file_id));
CREATE TABLE IF NOT EXISTS activity(
  id INTEGER PRIMARY KEY, actor INTEGER, file_id INTEGER, action TEXT, created INTEGER);
CREATE TABLE IF NOT EXISTS chats(
  id TEXT PRIMARY KEY, user_id INTEGER, model TEXT, selection TEXT, title TEXT, updated REAL);
CREATE INDEX IF NOT EXISTS chats_by_user ON chats(user_id, updated);
CREATE TABLE IF NOT EXISTS chat_files(
  chat_id TEXT REFERENCES chats(id) ON DELETE CASCADE, file_id INTEGER,
  PRIMARY KEY(chat_id, file_id));
CREATE TABLE IF NOT EXISTS turns(
  id INTEGER PRIMARY KEY, chat_id TEXT REFERENCES chats(id) ON DELETE CASCADE,
  question TEXT, answer TEXT, mode TEXT, sources TEXT);
CREATE INDEX IF NOT EXISTS turns_by_chat ON turns(chat_id, id);
CREATE TABLE IF NOT EXISTS links(file_id INTEGER, user_id INTEGER, digest TEXT UNIQUE,
  expires INTEGER, accepted INTEGER DEFAULT 0, PRIMARY KEY(file_id, user_id));
CREATE TABLE IF NOT EXISTS chunks(id INTEGER PRIMARY KEY, file_id INTEGER, page INTEGER, text TEXT, vec BLOB);
CREATE INDEX IF NOT EXISTS chunks_by_file ON chunks(file_id, id);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text);
"""

@contextmanager
def db():
    con = sqlite3.connect(DATA / "app.db", timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        with con:
            yield con
    finally:
        con.close()

with db() as c:
    c.executescript(SCHEMA)

    # Upgrade existing databases without changing previously granted access.
    c.execute("BEGIN IMMEDIATE")
    for table, columns in {
        "sessions": {"public_id": "TEXT", "device": "TEXT DEFAULT 'Earlier session'"},
        "shares": {"can_download": "INTEGER NOT NULL DEFAULT 1", "can_ask": "INTEGER NOT NULL DEFAULT 1"},
        "links": {"can_download": "INTEGER NOT NULL DEFAULT 1", "can_ask": "INTEGER NOT NULL DEFAULT 1"},
    }.items():
        existing = {column["name"] for column in c.execute(f"PRAGMA table_info({table})")}
        for name, definition in columns.items():
            if name not in existing:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    c.execute("UPDATE sessions SET public_id=hex(randomblob(16)) WHERE public_id IS NULL")


ACTIVE = "f.id NOT IN (SELECT file_id FROM trash)"


def access_rule(permission=None):
    # Each live grant can independently authorize an action.
    extra = f" AND {permission}=1" if permission else ""
    return ACTIVE + f""" AND (f.owner_id = :u
        OR f.id IN (SELECT file_id FROM shares WHERE user_id=:u{extra})
        OR f.id IN (SELECT file_id FROM links WHERE user_id=:u AND accepted=1{extra}
                    AND expires > CAST(strftime('%s','now') AS INTEGER)))"""


VISIBLE = access_rule()
DOWNLOAD = access_rule("can_download")
ASK = access_rule("can_ask")
