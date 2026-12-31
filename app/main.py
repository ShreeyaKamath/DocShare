import hashlib, hmac, math, os, secrets, sqlite3, time
from io import BytesIO
from pypdf import PdfReader
from pathlib import Path
from dotenv import load_dotenv
load_dotenv()
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from . import generation, rag
from .db import db, DATA, VISIBLE

app = FastAPI(title="DocShare")

class Creds(BaseModel):
    email: str = Field(min_length=3)
    password: str = Field(min_length=8)

class Email(BaseModel):
    email: str

class LinkInvite(Email):
    minutes: int = Field(default=1440, ge=1, le=43200, strict=True)

class LinkToken(BaseModel):
    token: str = Field(min_length=43, max_length=43)

class Question(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    model: str = generation.DEFAULT

def hashed(pw, salt):
    return hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)

def user(authorization: str = Header("")):
    with db() as c:
        row = c.execute("SELECT user_id FROM sessions WHERE token=? AND expires>?",
                        (authorization.removeprefix("Bearer "), time.time())).fetchone()
    if not row:
        raise HTTPException(401, "Please log in")
    return row[0]

def login_token(c, uid):
    token = secrets.token_urlsafe(32)
    c.execute("INSERT INTO sessions VALUES(?,?,?)", (token, uid, time.time() + 86400))
    return {"token": token}

@app.post("/api/register")
def register(x: Creds):
    salt = secrets.token_bytes(16)
    try:
        with db() as c:
            cur = c.execute("INSERT INTO users(email,salt,pw) VALUES(?,?,?)",
                            (x.email.lower(), salt, hashed(x.password, salt)))
            return login_token(c, cur.lastrowid)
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
        c.execute("DELETE FROM login_attempts WHERE ip=? AND email=?", (ip, email))
        return login_token(c, u["id"])

@app.get("/api/files")
def files(uid=Depends(user)):
    with db() as c:
        rows = c.execute(f"SELECT f.id,f.name,f.status,f.owner_id=:u AS mine FROM files f WHERE {VISIBLE}",
                         {"u": uid}).fetchall()
    return [dict(r) for r in rows]

@app.post("/api/files")
def upload(file: UploadFile, bg: BackgroundTasks, uid=Depends(user)):
    name = Path(file.filename or "").name
    ext = Path(name).suffix.lower()
    if ext not in {".pdf", ".txt", ".md"}:
        raise HTTPException(400, "Upload a PDF, TXT or MD file")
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
    bg.add_task(rag.ingest, fid, path)
    return {"id": fid}

def get_file(c, fid, uid, owner=False):
    rule = "f.owner_id = :u" if owner else VISIBLE
    f = c.execute(f"SELECT * FROM files f WHERE f.id=:f AND {rule}", {"f": fid, "u": uid}).fetchone()
    if not f:
        raise HTTPException(404, "File not found")
    return f

def disk_path(f):
    return DATA / "files" / f"{f['id']}{Path(f['name']).suffix.lower()}"

@app.get("/api/files/{fid}/download")
def download(fid: int, uid=Depends(user)):
    with db() as c:
        f = get_file(c, fid, uid)
    return FileResponse(disk_path(f), filename=f["name"], headers={"Cache-Control": "private, no-store"})

@app.delete("/api/files/{fid}")
def delete(fid: int, uid=Depends(user)):
    with db() as c:
        f = get_file(c, fid, uid, owner=True)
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
                   l.accepted, l.expires
            FROM users u
            LEFT JOIN shares s ON s.user_id=u.id AND s.file_id=:fid
            LEFT JOIN links l ON l.user_id=u.id AND l.file_id=:fid
                AND l.expires > CAST(strftime('%s','now') AS INTEGER)
            WHERE u.id=:owner OR s.user_id IS NOT NULL OR l.user_id IS NOT NULL
            ORDER BY owner DESC, u.email
        """, {"owner": uid, "fid": fid}).fetchall()
    return [dict(row) for row in rows]

@app.post("/api/files/{fid}/share")
def share(fid: int, x: Email, uid=Depends(user)):
    with db() as c:
        get_file(c, fid, uid, owner=True)
        c.execute("INSERT OR IGNORE INTO shares VALUES(?,?)", (fid, target(c, x.email)))
    return {"ok": True}

@app.post("/api/files/{fid}/revoke")
def revoke(fid: int, x: Email, uid=Depends(user)):
    with db() as c:
        get_file(c, fid, uid, owner=True)
        recipient = target(c, x.email)
        c.execute("DELETE FROM shares WHERE file_id=? AND user_id=?", (fid, recipient))
        c.execute("DELETE FROM links WHERE file_id=? AND user_id=?", (fid, recipient))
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
        c.execute("INSERT OR REPLACE INTO links(file_id,user_id,digest,expires) VALUES(?,?,?,?)",
                  (fid, recipient, link_digest(token), expires))
    return {"path": "/#invite=" + token, "expires": expires}

@app.post("/api/links/accept")
def accept_link(x: LinkToken, uid=Depends(user)):
    with db() as c:
        result = c.execute("""UPDATE links SET accepted=1 WHERE digest=? AND user_id=?
                              AND expires > CAST(strftime('%s','now') AS INTEGER)""",
                           (link_digest(x.token), uid))
        if not result.rowcount:
            raise HTTPException(404, "Link unavailable. Check your account or ask for a new link.")
    return {"ok": True}

@app.post("/api/files/{fid}/cancel-link")
def cancel_link(fid: int, x: Email, uid=Depends(user)):
    with db() as c:
        get_file(c, fid, uid, owner=True)
        c.execute("DELETE FROM links WHERE file_id=? AND user_id=?", (fid, target(c, x.email)))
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

@app.post("/api/ask")
def ask(x: Question, uid=Depends(user)):
    cloud = x.model == "claude" and os.getenv("ANTHROPIC_API_KEY")
    if not cloud and x.model not in generation.MODELS:
        raise HTTPException(400, "Unknown model")
    if not cloud and x.model != generation.DEFAULT and not generation.installed(x.model):
        raise HTTPException(409, "Install this model before asking a question.")
    hits, question = rag.search(uid, x.question, k=3, include_query=True)
    answer, mode = rag.answer(question, hits, x.model)
    # A generated answer can mix sources. Discard it all if any access changed.
    if not rag.still_visible(uid, hits):
        return {"answer": "Document access changed. Please ask again.", "sources": []}
    return {"answer": answer, "mode": mode,
            "sources": [{"n": n, "file_id": h["file_id"], "name": h["name"], "page": h["page"],
                         "text": h["text"]}
                        for n, h in enumerate(hits, 1)]}

@app.get("/")
def home():
    return FileResponse("static/index.html")
