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
CREATE TABLE IF NOT EXISTS shares(file_id INTEGER, user_id INTEGER, PRIMARY KEY(file_id, user_id));
CREATE TABLE IF NOT EXISTS organization(
  user_id INTEGER, file_id INTEGER, folder TEXT DEFAULT '', favorite INTEGER DEFAULT 0,
  PRIMARY KEY(user_id,file_id));
CREATE TABLE IF NOT EXISTS activity(
  id INTEGER PRIMARY KEY, actor INTEGER, file_id INTEGER, action TEXT, created INTEGER);
CREATE TABLE IF NOT EXISTS links(file_id INTEGER, user_id INTEGER, digest TEXT UNIQUE,
  expires INTEGER, accepted INTEGER DEFAULT 0, PRIMARY KEY(file_id, user_id));
CREATE TABLE IF NOT EXISTS chunks(id INTEGER PRIMARY KEY, file_id INTEGER, page INTEGER, text TEXT, vec BLOB);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text);
"""

@contextmanager
def db():
    con = sqlite3.connect(DATA / "app.db", timeout=30)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()

with db() as c:
    c.executescript(SCHEMA)

# The single definition of "who can see a file", used by download AND retrieval.
VISIBLE = """(f.owner_id = :u OR f.id IN (SELECT file_id FROM shares WHERE user_id = :u)
    OR f.id IN (SELECT file_id FROM links WHERE user_id = :u AND accepted = 1
                AND expires > CAST(strftime('%s','now') AS INTEGER)))"""
