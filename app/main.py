import hashlib, hmac, json, logging, math, os, secrets, sqlite3, time
from contextlib import closing
from io import BytesIO
from pypdf import PdfReader
from pathlib import Path
from dotenv import load_dotenv
load_dotenv()
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse, Response
from pydantic import BaseModel, Field
from . import generation, memory, monitoring, rag, study
from typing import Literal
from .db import db, DATA, VISIBLE, ACTIVE, DOWNLOAD, ASK

app = FastAPI(title="DocShare")
app.add_middleware(monitoring.RequestLog)
app.include_router(monitoring.router)


class AnswerStream(StreamingResponse):
    """Release the local model lock even if the client closes mid-answer."""
    def __init__(self, events):
        self.events = events
        super().__init__(events, media_type="application/x-ndjson",
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def __call__(self, scope, receive, send):
        with closing(self.events):
            await super().__call__(scope, receive, send)

class Creds(BaseModel):
    email: str = Field(min_length=3)
    password: str = Field(min_length=8)

class Email(BaseModel):
    email: str

class Grant(Email):
    can_download: bool = Field(default=True, strict=True)
    can_ask: bool = Field(default=True, strict=True)

class PasswordChange(BaseModel):
    current: str = Field(min_length=1)
    new: str = Field(min_length=8, max_length=4096)

class LinkInvite(Grant):
    minutes: int = Field(default=1440, ge=1, le=43200, strict=True)

class LinkToken(BaseModel):
    token: str = Field(min_length=43, max_length=43)

class Question(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    model: str = generation.DEFAULT
    file_ids: list[int] | None = Field(default=None, min_length=1, max_length=50)
    conversation: str | None = Field(default=None, max_length=64)
    task: Literal["notes", "compare"] | None = None
    summary: bool = False
    stream: bool = False

class Organization(BaseModel):
    folder: str = Field(default="", max_length=60)
    favorite: bool = False

def record(c, uid, fid, action):
    c.execute("INSERT INTO activity(actor,file_id,action,created) VALUES(?,?,?,?)",
              (uid, fid, action, int(time.time())))

def hashed(pw, salt):
    return hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)

def user(authorization: str = Header("")):
    with db() as c:
        row = c.execute("SELECT user_id FROM sessions WHERE token=? AND expires>?",
                        (authorization.removeprefix("Bearer "), time.time())).fetchone()
    if not row:
        raise HTTPException(401, "Please log in")
    return row[0]

def login_token(c, uid, request):
    agent = request.headers.get("user-agent", "")
    browser = next((name for match, name in (("Edg/", "Edge"), ("Firefox/", "Firefox"),
                    ("Chrome/", "Chrome"), ("Safari/", "Safari")) if match in agent), "Browser")
    system = next((name for name in ("Android", "iPhone", "iPad", "Windows", "Mac OS", "Linux")
                   if name in agent), "unknown device")
    c.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
    token = secrets.token_urlsafe(32)
    c.execute("INSERT INTO sessions(token,user_id,expires,public_id,device) VALUES(?,?,?,?,?)",
              (token, uid, time.time() + 86400, secrets.token_hex(16), f"{browser} on {system}"))
    return {"token": token}

@app.post("/api/register")
def register(x: Creds, request: Request):
    salt = secrets.token_bytes(16)
    try:
        with db() as c:
            cur = c.execute("INSERT INTO users(email,salt,pw) VALUES(?,?,?)",
                            (x.email.lower(), salt, hashed(x.password, salt)))
            return login_token(c, cur.lastrowid, request)
    except sqlite3.IntegrityError:
        raise HTTPException(409, "That email is already registered")

LOGIN_WINDOW = 300
EMAIL_LIMIT = 5
IP_LIMIT = 30

def reserve_login(ip, email):
    # Count in-flight checks too, without holding a write lock during scrypt.
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        now = time.time()
        c.execute("DELETE FROM login_attempts WHERE attempted <= ?", (now - LOGIN_WINDOW,))
        rows = c.execute("SELECT email, attempted FROM login_attempts WHERE ip=? ORDER BY attempted",
                         (ip,)).fetchall()
        same_email = [r for r in rows if r["email"] == email]
        blocked_until = max((group[0]["attempted"] + LOGIN_WINDOW
                             for group, limit in ((rows, IP_LIMIT), (same_email, EMAIL_LIMIT))
                             if len(group) >= limit), default=0)
        if blocked_until > now:
            seconds = math.ceil(blocked_until - now)
            raise HTTPException(429, f"Too many login attempts. Try again in {seconds} seconds.",
                                headers={"Retry-After": str(seconds)})
        c.execute("INSERT INTO login_attempts VALUES(?,?,?)", (ip, email, now))

@app.post("/api/login")
def login(x: Creds, request: Request):
    ip = request.client.host if request.client else "unknown"
    email = x.email.lower()
    reserve_login(ip, email)
    with db() as c:
        u = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if not u or not hmac.compare_digest(u["pw"], hashed(x.password, u["salt"])):
            raise HTTPException(401, "Wrong email or password")
        # A password change during scrypt must not mint a session for the old password.
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM users WHERE id=? AND pw=?", (u["id"], u["pw"])).fetchone():
            raise HTTPException(401, "Wrong email or password")
        c.execute("DELETE FROM login_attempts WHERE ip=? AND email=?", (ip, email))
        return login_token(c, u["id"], request)


@app.get("/api/sessions")
def active_sessions(authorization: str = Header(""), uid=Depends(user)):
    with db() as c:
        rows = c.execute("""SELECT public_id AS id, device, expires, token=? AS current
                            FROM sessions WHERE user_id=? AND expires>? ORDER BY current DESC, expires DESC""",
                         (authorization.removeprefix("Bearer "), uid, time.time()))
        return [dict(row) for row in rows]

@app.delete("/api/sessions/{sid}")
def end_session(sid: str, uid=Depends(user)):
    with db() as c:
        if not c.execute("DELETE FROM sessions WHERE user_id=? AND public_id=?", (uid, sid)).rowcount:
            raise HTTPException(404, "Session unavailable")
    return {"ok": True}

@app.post("/api/logout")
def logout(everywhere: bool = False, authorization: str = Header(""), uid=Depends(user)):
    with db() as c:
        if everywhere:
            c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        else:
            c.execute("DELETE FROM sessions WHERE token=?", (authorization.removeprefix("Bearer "),))
    return {"ok": True}

@app.post("/api/password")
def password(x: PasswordChange, request: Request, authorization: str = Header(""), uid=Depends(user)):
    with db() as c:
        account = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    ip = request.client.host if request.client else "unknown"
    reserve_login(ip, account["email"])
    if not hmac.compare_digest(account["pw"], hashed(x.current, account["salt"])):
        raise HTTPException(403, "Incorrect current password")
    if x.current == x.new:
        raise HTTPException(400, "Choose a different password")
    salt = secrets.token_bytes(16)
    digest = hashed(x.new, salt)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        if user(authorization) != uid:
            raise HTTPException(401, "Please log in")
        c.execute("UPDATE users SET salt=?,pw=? WHERE id=?", (salt, digest, uid))
        c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        c.execute("DELETE FROM login_attempts WHERE ip=? AND email=?", (ip, account["email"]))
        return login_token(c, uid, request)

@app.get("/api/files")
def files(uid=Depends(user), trash: bool = False):
    rule = "f.owner_id=:u AND f.id IN (SELECT file_id FROM trash)" if trash else VISIBLE
    with db() as c:
        rows = c.execute(f"""SELECT f.id,f.name,f.status,f.owner_id=:u AS mine,
                ({DOWNLOAD}) AS can_download, ({ASK}) AS can_ask,
                CASE WHEN ({ASK}) THEN (SELECT group_concat(text,' ') FROM
                    (SELECT text FROM chunks WHERE file_id=f.id ORDER BY id LIMIT 5)) END AS sample,
                coalesce(o.folder,'') AS folder, coalesce(o.favorite,0) AS favorite
                FROM files f LEFT JOIN organization o ON o.file_id=f.id AND o.user_id=:u
                WHERE {rule}""",
                         {"u": uid}).fetchall()
    result = []
    for r in rows:
        try:
            size = disk_path(r).stat().st_size
        except FileNotFoundError:
            size = 0
        item = dict(r, size=size)
        item["tags"] = study.tags(item.pop("sample") or "")
        result.append(item)
    return result

@app.put("/api/files/{fid}/organization")
def organize(fid: int, x: Organization, uid=Depends(user)):
    with db() as c:
        get_file(c, fid, uid)
        c.execute("INSERT OR REPLACE INTO organization VALUES(?,?,?,?)",
                  (uid, fid, x.folder.strip(), x.favorite))
    return {"ok": True}

@app.get("/api/activity")
def activity(uid=Depends(user)):
    with db() as c:
        rows = c.execute(f"""SELECT a.action,a.created,f.name,u.email AS actor
            FROM activity a JOIN files f ON f.id=a.file_id JOIN users u ON u.id=a.actor
            WHERE (a.actor=:u OR f.owner_id=:u) AND {VISIBLE}
            ORDER BY a.id DESC LIMIT 100""", {"u": uid}).fetchall()
    return [dict(r) for r in rows]

@app.post("/api/files")
def upload(file: UploadFile, bg: BackgroundTasks, uid=Depends(user)):
    name = Path(file.filename or "").name
    ext = Path(name).suffix.lower()
    if ext not in {".pdf", ".txt", ".md", ".png", ".jpg", ".jpeg"}:
        raise HTTPException(400, "Upload a PDF, TXT, MD, PNG or JPEG file")
    body = file.file.read(10_000_001)
    if len(body) > 10_000_000:
        raise HTTPException(413, "File is larger than 10 MB")
    if ext == ".pdf":
        try:
            pdf = PdfReader(BytesIO(body))
            if pdf.is_encrypted or not len(pdf.pages):
                raise ValueError
        except Exception as exc:
            raise HTTPException(400, "Upload a valid, unencrypted PDF with pages") from exc
    elif ext in {".png", ".jpg", ".jpeg"}:
        from .ocr import validate_image
        try:
            validate_image(body, ext)
        except Exception as exc:
            raise HTTPException(400, "Use a valid PNG or JPEG up to 16 megapixels.") from exc
    else:
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise HTTPException(400, "Upload UTF-8 text") from exc
        if not text.strip() or "\x00" in text:
            raise HTTPException(400, "Upload a nonempty text document")
    with db() as c:
        fid = c.execute("INSERT INTO files(owner_id,name) VALUES(?,?)", (uid, name)).lastrowid
        path = DATA / "files" / f"{fid}{ext}"
        path.write_bytes(body)
        record(c, uid, fid, "Uploaded")
    bg.add_task(rag.ingest, fid, path)
    return {"id": fid}

def get_file(c, fid, uid, owner=False, rule=VISIBLE):
    if owner:
        rule = ACTIVE + " AND f.owner_id = :u"
    f = c.execute(f"SELECT * FROM files f WHERE f.id=:f AND {rule}", {"f": fid, "u": uid}).fetchone()
    if not f:
        raise HTTPException(404, "File not found")
    return f

def disk_path(f):
    return DATA / "files" / f"{f['id']}{Path(f['name']).suffix.lower()}"

@app.get("/api/files/{fid}/thumbnail")
def thumbnail(fid: int, uid=Depends(user)):
    from .ocr import thumbnail_bytes
    with db() as c:
        path = disk_path(get_file(c, fid, uid))
    try:
        if path.suffix in {".txt", ".md"}:
            with path.open(encoding="utf-8-sig") as source:
                preview = source.read(400)
            media_type = "text/plain"
        else:
            preview = thumbnail_bytes(path)
            media_type = "image/jpeg"
    except Exception:
        return Response(status_code=204)
    with db() as c:
        get_file(c, fid, uid)
    return Response(preview, media_type=media_type, headers={"Cache-Control": "private, no-store"})

@app.get("/api/files/{fid}/pages/{page}")
def preview_page(fid: int, page: int, uid=Depends(user)):
    from .ocr import render_preview
    with db() as c:
        path = disk_path(get_file(c, fid, uid))
    try:
        if page < 1:
            raise ValueError
        if path.suffix in {".txt", ".md"}:
            text = path.read_text(encoding="utf-8-sig")
            count = math.ceil(len(text) / 3000)
            if page > count:
                raise ValueError
            body = text[(page-1)*3000:page*3000]
            kind = "text/plain"
        else:
            body, count = render_preview(path, page, 1600)
            kind = "image/jpeg"
    except Exception as exc:
        raise HTTPException(404, "Preview unavailable") from exc
    with db() as c:
        get_file(c, fid, uid)
        if page == 1:
            record(c, uid, fid, "Previewed")
    return Response(body, media_type=kind, headers={"Cache-Control": "private, no-store",
                                                    "X-Page-Count": str(count)})

@app.get("/api/files/{fid}/download")
def download(fid: int, preview: bool = False, uid=Depends(user)):
    with db() as c:
        f = get_file(c, fid, uid, rule=DOWNLOAD)
        record(c, uid, fid, "Previewed" if preview else "Downloaded")
    return FileResponse(disk_path(f), filename=f["name"], headers={"Cache-Control": "private, no-store"})

@app.get("/api/files/{fid}/citations/{cid}")
def citation(fid: int, cid: int, uid=Depends(user)):
    from .highlight import render
    with db() as c:
        file = get_file(c, fid, uid, rule=ASK)
        chunk = c.execute("SELECT * FROM chunks WHERE file_id=? AND id=?", (fid, cid)).fetchone()
        if not chunk:
            raise HTTPException(404, "Passage not found")
    path = disk_path(file)
    if path.suffix in {".txt", ".md"}:
        return Response(status_code=204)
    try:
        image = render(path, chunk["page"], chunk["text"])
    except Exception as exc:
        logging.warning("Could not align citation (%s)", type(exc).__name__)
        image = None
    with db() as c:
        get_file(c, fid, uid, rule=ASK)
    if not image:
        return Response(status_code=204)
    return Response(image, media_type="image/png", headers={"Cache-Control": "private, no-store"})

@app.post("/api/files/{fid}/trash")
def move_to_trash(fid: int, uid=Depends(user)):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        get_file(c, fid, uid, owner=True)
        c.execute("INSERT INTO trash VALUES(?,?)", (fid, int(time.time())))
        c.execute("DELETE FROM shares WHERE file_id=?", (fid,))
        c.execute("DELETE FROM links WHERE file_id=?", (fid,))
        record(c, uid, fid, "Moved to Trash")
    return {"ok": True}

def trashed_file(c, fid, uid):
    row = c.execute("""SELECT f.* FROM files f JOIN trash t ON t.file_id=f.id
                       WHERE f.id=? AND f.owner_id=?""", (fid, uid)).fetchone()
    if not row:
        raise HTTPException(404, "File not found")
    return row

@app.post("/api/files/{fid}/restore")
def restore(fid: int, uid=Depends(user)):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        trashed_file(c, fid, uid)
        c.execute("DELETE FROM trash WHERE file_id=?", (fid,))
        record(c, uid, fid, "Restored")
    return {"ok": True}

@app.delete("/api/files/{fid}")
def delete(fid: int, uid=Depends(user), from_trash: bool = False):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        f = trashed_file(c, fid, uid) if from_trash else get_file(c, fid, uid, owner=True)
        c.execute("DELETE FROM chats WHERE id IN (SELECT chat_id FROM chat_files WHERE file_id=?)", (fid,))
        c.execute("DELETE FROM organization WHERE file_id=?", (fid,))
        c.execute("DELETE FROM activity WHERE file_id=?", (fid,))
        c.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE file_id=?)", (fid,))
        for table, col in (("chunks", "file_id"), ("shares", "file_id"), ("links", "file_id"), ("files", "id")):
            c.execute(f"DELETE FROM {table} WHERE {col}=?", (fid,))
    disk_path(f).unlink(missing_ok=True)
    return {"ok": True}

def target(c, email):
    u = c.execute("SELECT id FROM users WHERE email=?", (email.lower(),)).fetchone()
    if not u:
        raise HTTPException(404, "No user with that email")
    return u[0]

@app.get("/api/files/{fid}/access")
def file_access(fid: int, uid=Depends(user)):
    with db() as c:
        get_file(c, fid, uid, owner=True)
        rows = c.execute("""
            SELECT u.email, u.id = :owner AS owner, s.user_id IS NOT NULL AS direct,
                   l.accepted, l.expires, s.can_download, s.can_ask,
                   l.can_download AS link_download, l.can_ask AS link_ask
            FROM users u
            LEFT JOIN shares s ON s.user_id=u.id AND s.file_id=:fid
            LEFT JOIN links l ON l.user_id=u.id AND l.file_id=:fid
                AND l.expires > CAST(strftime('%s','now') AS INTEGER)
            WHERE u.id=:owner OR s.user_id IS NOT NULL OR l.user_id IS NOT NULL
            ORDER BY owner DESC, u.email
        """, {"owner": uid, "fid": fid}).fetchall()
    return [dict(row) for row in rows]

@app.post("/api/files/{fid}/share")
def share(fid: int, x: Grant, uid=Depends(user)):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        get_file(c, fid, uid, owner=True)
        recipient = target(c, x.email)
        if recipient == uid:
            raise HTTPException(400, "Choose another account")
        c.execute("INSERT OR REPLACE INTO shares(file_id,user_id,can_download,can_ask) VALUES(?,?,?,?)",
                  (fid, recipient, x.can_download, x.can_ask))
        record(c, uid, fid, "Shared")
    return {"ok": True}

@app.post("/api/files/{fid}/revoke")
def revoke(fid: int, x: Email, uid=Depends(user)):
    with db() as c:
        get_file(c, fid, uid, owner=True)
        recipient = target(c, x.email)
        c.execute("DELETE FROM shares WHERE file_id=? AND user_id=?", (fid, recipient))
        c.execute("DELETE FROM links WHERE file_id=? AND user_id=?", (fid, recipient))
        record(c, uid, fid, "Revoked access")
    return {"ok": True}

def link_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()

@app.post("/api/files/{fid}/link")
def create_link(fid: int, x: LinkInvite, uid=Depends(user)):
    token = secrets.token_urlsafe(32)
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        get_file(c, fid, uid, owner=True)
        recipient = target(c, x.email)
        if recipient == uid:
            raise HTTPException(400, "Choose another account")
        expires = int(time.time()) + 60 * x.minutes
        c.execute("INSERT OR REPLACE INTO links(file_id,user_id,digest,expires,can_download,can_ask) VALUES(?,?,?,?,?,?)",
                  (fid, recipient, link_digest(token), expires, x.can_download, x.can_ask))
        record(c, uid, fid, "Created invitation")
    return {"path": "/#invite=" + token, "expires": expires}

@app.post("/api/links/accept")
def accept_link(x: LinkToken, uid=Depends(user)):
    with db() as c:
        result = c.execute("""UPDATE links SET accepted=1 WHERE digest=? AND user_id=?
                              AND expires > CAST(strftime('%s','now') AS INTEGER)""",
                           (link_digest(x.token), uid))
        if not result.rowcount:
            raise HTTPException(404, "Link unavailable. Check your account or ask for a new link.")
        fid = c.execute("SELECT file_id FROM links WHERE digest=?", (link_digest(x.token),)).fetchone()[0]
        record(c, uid, fid, "Accepted invitation")
    return {"ok": True}

@app.post("/api/files/{fid}/cancel-link")
def cancel_link(fid: int, x: Email, uid=Depends(user)):
    with db() as c:
        get_file(c, fid, uid, owner=True)
        c.execute("DELETE FROM links WHERE file_id=? AND user_id=?", (fid, target(c, x.email)))
        record(c, uid, fid, "Canceled invitation")
    return {"ok": True}

@app.get("/api/models")
def models(uid=Depends(user)):
    options = [{"id": key, "label": spec.label, "size": spec.size,
                "installed": generation.installed(key)} for key, spec in generation.MODELS.items()]
    if os.getenv("ANTHROPIC_API_KEY"):
        options.append({"id": "claude", "label": "Claude (paid, external)", "installed": True})
    return options

@app.post("/api/models/{key}/install")
def install_model(key: str, request: Request, uid=Depends(user)):
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "Ask the server owner to install this model locally.")
    if key not in generation.MODELS:
        raise HTTPException(404, "Unknown model")
    try:
        generation.model_path(key)
    except Exception as exc:
        raise HTTPException(503, "Could not install model. Check the connection and disk space.") from exc
    return {"installed": True}

@app.get("/api/chats")
def chats(uid=Depends(user)):
    return memory.listing(uid)

@app.get("/api/chats/{token}")
def open_chat(token: str, uid=Depends(user)):
    chat = memory.read(uid, token)
    if chat is None:
        raise HTTPException(404, "Conversation unavailable")
    return chat

@app.delete("/api/chats/{token}")
def delete_chat(token: str, uid=Depends(user)):
    with db() as c:
        if not c.execute("DELETE FROM chats WHERE id=? AND user_id=?", (token, uid)).rowcount:
            raise HTTPException(404, "Conversation unavailable")
    return {"ok": True}


@app.get("/api/files/{fid}/practice/{index}")
def practice(fid: int, index: int, reveal: bool = False, uid=Depends(user)):
    with db() as c:
        get_file(c, fid, uid, rule=ASK)
    deck = study.cards(rag.summary_passages(uid, fid))
    if not 0 <= index < len(deck):
        raise HTTPException(404, "No practice card available. Try a document with longer sentences.")
    prompt, answer, hit = deck[index]
    with db() as c:
        get_file(c, fid, uid, rule=ASK)
    result = {"prompt": prompt, "count": len(deck)}
    if reveal:
        result.update(answer=answer, source=memory.sources([hit])[0])
    return result


@app.post("/api/ask")
def ask(x: Question, authorization: str = Header(""), uid=Depends(user)):
    cloud = x.model == "claude" and os.getenv("ANTHROPIC_API_KEY")
    if not cloud and x.model not in generation.MODELS:
        raise HTTPException(400, "Unknown model")
    if not cloud and x.model != generation.DEFAULT and not generation.installed(x.model):
        raise HTTPException(409, "Install this model before asking a question.")
    ids = sorted(set(x.file_ids or []))
    if x.task and x.summary:
        raise HTTPException(400, "Choose one study action")
    if x.task == "compare" and len(ids) != 2:
        raise HTTPException(400, "Select two different files to compare")
    if x.task == "notes" and len(ids) != 1:
        raise HTTPException(400, "Select one file for study notes")
    if x.summary and len(ids) != 1:
        raise HTTPException(400, "Choose one file to summarize")
    if ids:
        with db() as c:
            for fid in ids:
                get_file(c, fid, uid, rule=ASK)
    scope = (uid, tuple(ids), x.model)
    turns = [] if x.summary or x.task else memory.load(x.conversation, scope)
    query = x.question
    if turns:
        query += " " + turns[-1][0]
    if x.task == "compare":
        hits, names = [], []
        for label, fid in zip("AB", ids):
            passages = rag.summary_passages(uid, fid, limit=3)
            if not passages:
                raise HTTPException(409, "Both documents must have readable passages")
            names.append(label + " · " + passages[0]["name"].replace("%20", " "))
            hits.extend(dict(h, label=f"Document {label}: ") for h in passages)
        x.question = "Compare " + " and ".join(names)
        question = generation.COMPARE
    elif x.summary or x.task == "notes":
        hits = rag.summary_passages(uid, ids[0])
        question = generation.SUMMARY if x.summary else generation.NOTES
        if hits:
            title = "Summary of " if x.summary else "Study notes for "
            x.question = title + hits[0]["name"].replace("%20", " ")
    else:
        hits, question = rag.search(uid, query, k=3, include_query=True, file_ids=ids or None)
    if turns:
        if not memory.visible(uid, turns):
            return {"answer": "Access changed. Please ask again.", "sources": []}
        history = "\n".join(f"Earlier question: {q[:180]}\nEarlier reply: {a[:230]}" for q, a, _ in turns)
        question = (f"Background for resolving pronouns only:\n{history}\n"
                    "Answer only the new question below, using the numbered passages. "
                    "Do not repeat the earlier reply.\nNew question: " + x.question)
    def allowed():
        try:
            user(authorization)
        except HTTPException:
            return False
        return rag.still_visible(uid, hits) and memory.visible(uid, turns)

    def finish(answer, mode):
        denied = {"answer": "Document access changed. Please ask again.", "sources": []}
        if not allowed():
            return denied
        if x.task and hits:
            points = study.cited_points(answer, hits)
            if points:
                answer = points
            else:
                answer, mode = study.extracts(hits), "Source extracts"
        token = None
        if hits and mode != "excerpts":
            token = memory.remember(scope, turns, x.question, answer, hits, mode)
            if not token:
                return denied
        return {"answer": answer, "mode": mode, "conversation": token,
                "sources": memory.sources(hits)}

    if not x.stream:
        return finish(*rag.answer(question, hits, x.model))

    def events():
        if not hits:
            yield json.dumps(finish(*rag.answer(question, hits, x.model))) + "\n"
            return
        mode = "Claude" if cloud else generation.MODELS[x.model].label
        parts = []
        try:
            if not allowed():
                yield json.dumps({"error": "Access changed."}) + "\n"
                return
            chunks = (rag.claude_answer(question, hits, stream=True) if cloud
                      else generation.completion(question, hits, x.model))
            with closing(chunks):
                for part in chunks:
                    if not allowed():
                        yield json.dumps({"error": "Access changed. Response stopped."}) + "\n"
                        return
                    parts.append(part)
                    if not x.task:
                        yield json.dumps({"delta": part}) + "\n"
            answer = generation.clean_citations("".join(parts).strip(), hits)
            if not answer:
                raise ValueError("Empty response")
        except Exception as exc:
            logging.warning("Generation interrupted (%s)", type(exc).__name__)
            answer, mode = "Generation unavailable. Review the source passages below.", "excerpts"
        yield json.dumps(finish(answer, mode)) + "\n"

    return AnswerStream(events())

@app.get("/")
def home():
    return FileResponse("static/index.html")
