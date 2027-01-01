"""Account-private conversations. Every contributing file must remain visible."""
import json
import secrets
import time

from .db import db, VISIBLE

READABLE = f"""ch.user_id=:u AND NOT EXISTS (
    SELECT 1 FROM chat_files cf WHERE cf.chat_id=ch.id
    AND NOT EXISTS (SELECT 1 FROM files f WHERE f.id=cf.file_id AND {VISIBLE}))"""


def listing(uid):
    with db() as c:
        rows = c.execute(f"""SELECT ch.id,ch.title,ch.model,ch.updated,
            (SELECT count(*) FROM turns WHERE chat_id=ch.id) AS count
            FROM chats ch WHERE {READABLE} ORDER BY ch.updated DESC""", {"u": uid})
        return [dict(row) for row in rows]


def find(c, uid, token):
    return c.execute(f"SELECT * FROM chats ch WHERE ch.id=:id AND {READABLE}",
                     {"u": uid, "id": token}).fetchone()


def load(token, scope):
    if not token:
        return []
    uid, ids, model = scope
    with db() as c:
        chat = find(c, uid, token)
        if not chat or chat["model"] != model or json.loads(chat["selection"]) != list(ids):
            return []
        rows = c.execute("""SELECT question,answer FROM turns WHERE chat_id=?
                            ORDER BY id DESC LIMIT 2""", (token,)).fetchall()
        return [(r["question"][:350], r["answer"][:450], token) for r in reversed(rows)]


def visible(uid, turns):
    if not turns:
        return True
    with db() as c:
        return find(c, uid, turns[-1][2]) is not None


def remember(scope, previous, question, answer, hits, mode):
    uid, ids, model = scope
    now = time.time()
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if previous:
            token = previous[-1][2]
            if not find(c, uid, token):
                return None
            c.execute("UPDATE chats SET updated=? WHERE id=?", (now, token))
        else:
            token = secrets.token_urlsafe(24)
            c.execute("INSERT INTO chats VALUES(?,?,?,?,?,?)",
                      (token, uid, model, json.dumps(ids), question[:100], now))
        files = set(ids).union(h["file_id"] for h in hits)
        c.executemany("INSERT OR IGNORE INTO chat_files VALUES(?,?)",
                      [(token, fid) for fid in files])
        if not find(c, uid, token):
            c.execute("DELETE FROM chats WHERE id=?", (token,))
            return None
        # Store only references to passages. Rebuild the source list on open.
        refs = [(h["file_id"], h["id"]) for h in hits]
        c.execute("""INSERT INTO turns(chat_id,question,answer,mode,sources)
                     VALUES(?,?,?,?,?)""", (token, question, answer, mode, json.dumps(refs)))
        return token


def sources(hits):
    return [{"n": n, "chunk_id": h["id"], "file_id": h["file_id"], "name": h["name"],
             "page": h["page"], "text": h["text"]} for n, h in enumerate(hits, 1)]


def read(uid, token):
    with db() as c:
        chat = find(c, uid, token)
        if not chat:
            return None
        messages = []
        for row in c.execute("SELECT * FROM turns WHERE chat_id=? ORDER BY id", (token,)):
            hits = []
            for fid, cid in json.loads(row["sources"]):
                hit = c.execute(f"""SELECT c.id,c.file_id,c.page,c.text,f.name FROM chunks c
                    JOIN files f ON f.id=c.file_id WHERE c.id=:cid AND f.id=:fid AND {VISIBLE}""",
                    {"u": uid, "fid": fid, "cid": cid}).fetchone()
                if not hit:
                    return None
                hits.append(hit)
            messages.append({"question": row["question"], "answer": row["answer"],
                             "mode": row["mode"], "sources": sources(hits)})
        if not find(c, uid, token):
            return None
        return {"id": token, "model": chat["model"], "file_ids": json.loads(chat["selection"]),
                "turns": messages}
