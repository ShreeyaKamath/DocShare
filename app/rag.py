import logging, os, re
from . import generation
from difflib import get_close_matches
from functools import lru_cache
import numpy as np
from pypdf import PdfReader
from .db import db, DATA, ASK

@lru_cache
def model():
    from fastembed import TextEmbedding
    return TextEmbedding("BAAI/bge-small-en-v1.5")

def embed(texts):
    v = np.array(list(model().embed(texts)), dtype=np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)

def pages(path):
    from . import ocr
    if path.suffix == ".pdf":
        return [(p.extract_text() or "").strip() or ocr.read_page(path, i)
                for i, p in enumerate(PdfReader(path).pages)]
    if path.suffix in {".png", ".jpg", ".jpeg"}:
        return [ocr.read_image(path)]
    return [path.read_text(encoding="utf-8", errors="ignore")]

def ingest(file_id, path):
    try:
        parts = []
        for n, text in enumerate(pages(path), 1):
            parts.extend((n, chunk) for chunk in chunks(text))
        if not parts:
            raise ValueError("no text found")
        vecs = embed([t for _, t in parts])
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute("SELECT 1 FROM files WHERE id=?", (file_id,)).fetchone():
                return  # deleted while processing
            for (page, text), v in zip(parts, vecs):
                cur = c.execute("INSERT INTO chunks(file_id,page,text,vec) VALUES(?,?,?,?)",
                                (file_id, page, text, v.tobytes()))
                c.execute("INSERT INTO chunks_fts(rowid,text) VALUES(?,?)", (cur.lastrowid, text))
            c.execute("UPDATE files SET status='ready' WHERE id=?", (file_id,))
    except Exception as e:
        logging.warning("Document indexing failed (%s)", type(e).__name__)
        with db() as c:
            c.execute("UPDATE files SET status='failed' WHERE id=?", (file_id,))

def still_visible(user_id, hits):
    ids = {h["file_id"] for h in hits}
    if not ids:
        return True
    with db() as c:
        rows = c.execute(f"SELECT f.id FROM files f WHERE {ASK}", {"u": user_id})
        return ids.issubset(row[0] for row in rows)

STOP = set("a an the this that is are there does do did how i can have my in to on from for with of it be what which where who when why files file document documents about me please explain tell cover covers".split())


def rewrite(question, rows):
    """Fix short topic questions and conservative spelling errors in visible terms."""
    text = " ".join(question.split())
    text = re.sub(r"\b(?:ther|therr)\b(?=\s*\??$)", "there", text, flags=re.I)
    trailing = re.fullmatch(r"(.+?)\s+there\s*\??", text, re.I)
    if trailing and not re.match(r"^(is|are|how|what|why|when|where|who|was|were)\b", text, re.I):
        text = "Is there " + trailing[1] + "?"
    vocab = set()
    for row in rows:
        vocab.update(re.findall(r"\b[a-z]{6,24}\b", row["text"].lower()))
    def correct(match):
        word = match[0]
        if word in vocab or word in STOP:
            return word
        choices = get_close_matches(word, vocab, n=2, cutoff=0.9)
        return choices[0] if len(choices) == 1 else word

    return re.sub(r"\b[a-z]{6,24}\b", correct, text, count=20)


def chunks(text):
    """Keep sentences intact when possible and carry context across boundaries."""
    words = text.split()
    start = 0
    while start < len(words):
        end = min(start + 150, len(words))
        if end < len(words):
            for i in range(end, start + 90, -1):
                if words[i - 1].endswith((".", "!", "?")):
                    end = i
                    break
        yield " ".join(words[start:end])
        if end == len(words):
            break
        start = end - 24


def rerank(rows, question, q, semantic, keyword, k):
    # Re-score the shortlist using smaller windows, so long pages and formulas
    # do not drown out a relevant definition or introduction.
    candidates = list(dict.fromkeys(semantic[:12] + keyword[:8]))
    terms = set(re.findall(r"\w+", question.lower())) - STOP
    broad = re.search(r"\b(is there|are there|about|topic|overview|summari[sz]e|cover|main points)\b",
                      question, re.I)
    if broad:
        for fid in dict.fromkeys(rows[i]["file_id"] for i in candidates[:3]):
            intro = next(i for i, r in rows.items() if r["file_id"] == fid)
            if intro not in candidates:
                candidates.append(intro)
    scores = {}
    windows = []
    for i in candidates:
        row = rows[i]
        words = row["text"].split()
        overlap = len(terms.intersection(re.findall(r"\w+", row["text"].lower()))) / max(1, len(terms))
        similarity = float(np.frombuffer(row["vec"], np.float32) @ q)
        scores[i] = similarity + 0.06 * overlap
        if i in keyword:
            scores[i] += 0.025 / (1 + keyword.index(i))
        if broad and row["page"] == 1:
            scores[i] += 0.045
        if len(words) > 65:
            for start in range(0, len(words) - 20, 50):
                windows.append((i, " ".join(words[start:start + 65])))
    if windows:
        initial = scores.copy()
        vectors = embed([text for _, text in windows])
        for (i, _), similarity in zip(windows, vectors @ q):
            full = float(np.frombuffer(rows[i]["vec"], np.float32) @ q)
            scores[i] = max(scores[i], initial[i] + 0.45 * (float(similarity) - full))

    # Prefer a different page over a second, overlapping chunk of the same page.
    selected = []
    pages_seen = set()
    while candidates and len(selected) < k:
        def priority(i):
            page = (rows[i]["file_id"], rows[i]["page"])
            return scores[i] - (0.08 if page in pages_seen else 0)
        best = max(candidates, key=priority)
        candidates.remove(best)
        row = rows[best]
        if all(row["text"] != hit["text"] for hit in selected):
            selected.append(row)
            pages_seen.add((row["file_id"], row["page"]))
    return selected


def search(user_id, question, k=5, mode="hybrid", include_query=False, file_ids=None):
    with db() as c:
        scope = ""
        params = {"u": user_id}
        if file_ids is not None:
            params.update({f"id{i}": fid for i, fid in enumerate(file_ids)})
            scope = " AND f.id IN (" + ",".join(f":id{i}" for i in range(len(file_ids))) + ")"
        rows = c.execute(f"""SELECT c.*, f.name FROM chunks c JOIN files f ON f.id=c.file_id
                             WHERE {ASK}{scope} ORDER BY c.id""", params).fetchall()
        if not rows:
            return ([], question) if include_query else []
        allowed = {r["id"]: r for r in rows}
        if mode == "hybrid":
            question = rewrite(question, rows)
        query = " OR ".join(f'"{w}"' for w in re.findall(r"\w+", question))
        keyword = [r[0] for r in c.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY rank", (query,))
            if r[0] in allowed] if query else []
    if mode == "keyword":
        hits = [allowed[i] for i in keyword[:k]]
    else:
        q = embed([question])[0]
        semantic = sorted(allowed, key=lambda i: -float(np.frombuffer(allowed[i]["vec"], np.float32) @ q))
        if mode == "semantic":
            hits = [allowed[i] for i in semantic[:k]]
        else:
            hits = rerank(allowed, question, q, semantic, keyword, k)
    if not still_visible(user_id, hits):
        return ([], "") if include_query else []
    return (hits, question) if include_query else hits


def answer(question, hits, key=generation.DEFAULT):
    if not hits:
        return "No readable documents are available to you yet.", "empty"
    if key == "claude" and os.getenv("ANTHROPIC_API_KEY"):
        try:
            return claude_answer(question, hits), "Claude"
        except Exception:
            logging.warning("Claude unavailable. Trying local generation.")
            key = generation.DEFAULT
    try:
        return generation.generate(question, hits, key), generation.MODELS[key].label
    except Exception as exc:
        logging.warning("Local generation failed (%s). Run python -m app.generation.", type(exc).__name__)
        return "Answer generation is unavailable. Open the matching passages below.", "excerpts"

def summary_passages(uid, fid, limit=6):
    """Sample in reading order, including both ends of a long document."""
    with db() as c:
        rows = c.execute(f"""SELECT c.id,c.file_id,c.page,c.text,f.name FROM chunks c
            JOIN files f ON c.file_id=f.id WHERE f.id=:fid AND {ASK}
            ORDER BY c.page,c.id""", {"fid": fid, "u": uid}).fetchall()
    if len(rows) <= limit:
        return rows
    return [rows[round(i * (len(rows)-1) / (limit-1))] for i in range(limit)]


def claude_answer(question, hits, stream=False):
    import anthropic
    context = "\n\n".join(f"[{n}] {generation.source_text(h)}" for n, h in enumerate(hits, 1))
    msg = anthropic.Anthropic().messages.create(
        model="claude-haiku-5-5", max_tokens=1000, system=generation.instructions(question),
        messages=[{"role": "user", "content": f"Sources:\n{context}\n\nQuestion: {question}"}],
        stream=stream)
    if stream:
        return (event.delta.text for event in msg if event.type == "content_block_delta"
                and event.delta.type == "text_delta")
    return "".join(b.text for b in msg.content if b.type == "text")
