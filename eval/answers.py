"""Evaluate local answers against known facts and source IDs, without user data."""
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from eval.data import DATA

# Source number, question, acceptable forms of the expected fact.
CASES = [
    (1, "How long may students borrow books?", r"\b(14|fourteen) days\b"),
    (2, "What time do the hostel gates close?", r"\b10(:00)?\s*p\.?m"),
    (3, "What attendance percentage is required?", r"\b75\s*(%|percent)"),
    (4, "What is the revaluation fee per paper?", r"\b500\b"),
    (6, "Which day does lab CS-407 meet?", r"\bthursdays?\b"),
    (7, "When do scholarship applications close?", r"\b(31(st)? (of )?august|august 31(st)?)\b"),
    (11, "What payment method does the canteen accept?", r"\bupi\b"),
    (12, "When does route 12 leave the main gate?", r"\b5:15\s*p\.?m"),
]


def score(answer, sources, expected, pattern):
    citations = [int(n) for n in re.findall(r"\[(\d+)\]", answer)]
    correct = sum(1 for n in citations if 1 <= n <= len(sources) and sources[n-1] == expected)
    fact = bool(re.search(pattern, answer, re.I))
    return fact, bool(fact and correct), correct, len(citations)


def evaluate(folder):
    os.environ.setdefault("DOCSHARE_MODEL_DIR", str(Path(os.getenv("DATA_DIR", "data")) / "models"))
    os.environ["DATA_DIR"] = folder
    os.environ["ANTHROPIC_API_KEY"] = ""
    from app import rag
    from app.db import db
    for doc, (text, _) in enumerate(DATA, 1):
        path = Path(folder) / f"{doc}.txt"
        path.write_text(text, encoding="utf-8")
        with db() as c:
            c.execute("INSERT INTO files(id,owner_id,name) VALUES(?,1,?)", (doc, path.name))
        rag.ingest(doc, path)
    with db() as c:
        if c.execute("SELECT count(*) FROM files WHERE status='ready'").fetchone()[0] != len(DATA):
            raise RuntimeError("Index incomplete")
    facts = grounded = correct = total = 0
    for doc, question, pattern in CASES:
        hits, query = rag.search(1, question, k=3, include_query=True)
        answer, mode = rag.answer(query, hits)
        if mode in {"excerpts", "empty"}:
            raise RuntimeError("No generated answer")
        sources = [h["file_id"] for h in hits]
        fact, supported, good, count = score(answer, sources, doc, pattern)
        facts += fact
        grounded += supported
        correct += good
        total += count
        print(f"{question} {answer!a} sources={sources} expected={doc}", flush=True)
    print(f"{mode} | Fact matches {facts}/{len(CASES)} | Cited facts {grounded}/{len(CASES)}")
    print(f"Correct citations {correct}/{total}" if total else "No citations produced")


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        evaluate(folder)
