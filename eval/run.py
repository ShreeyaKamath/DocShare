"""Run from the project root: python -m eval.run"""
import os, tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp()  # never touches your real data
from pathlib import Path
from app import rag
from app.db import db, DATA as STORE
from eval.data import DATA

expected = []
for doc, (text, questions) in enumerate(DATA, 1):
    with db() as c:
        c.execute("INSERT INTO files(id,owner_id,name) VALUES(?,1,?)", (doc, f"{doc}.txt"))
    path = Path(STORE) / f"{doc}.txt"
    path.write_text(text, encoding="utf-8")
    rag.ingest(doc, path)
    with db() as c:
        status = c.execute("SELECT status FROM files WHERE id=?", (doc,)).fetchone()[0]
    if status != "ready":
        raise RuntimeError(f"Could not index {path.name}. Evaluation stopped.")
    expected += [(q, doc) for q in questions]

print(f"{len(DATA)} documents, {len(expected)} questions")
print(f"{'mode':10}{'recall@1':>10}{'recall@3':>10}{'MRR':>8}")
for mode in ("keyword", "semantic", "hybrid"):
    ranks = []
    for question, doc in expected:
        ids = [h["file_id"] for h in rag.search(1, question, k=len(DATA), mode=mode)]
        ranks.append(ids.index(doc) + 1 if doc in ids else 0)
    n = len(ranks)
    r1 = sum(r == 1 for r in ranks) / n
    r3 = sum(0 < r <= 3 for r in ranks) / n
    mrr = sum(1 / r for r in ranks if r) / n
    print(f"{mode:10}{r1:>10.2f}{r3:>10.2f}{mrr:>8.2f}")
