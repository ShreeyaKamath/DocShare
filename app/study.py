"""Local keyword tags and fill-in-the-blank practice from indexed text."""
import re
from collections import Counter

COMMON = set("""
about after again also always among another around because been before being below
between both could does each every example first following from have here into just
more most must only other over same should some such than that their them then there
these they this those through under using very what when where which while will with
would your page chapter section document figure table given students general
""".split())


def terms(text):
    return [w for w in re.findall(r"\b[^\W\d_]{4,32}\b", text.lower()) if w not in COMMON]


def tags(text):
    return [term for term, _ in Counter(terms(text)).most_common(3)]


def cards(hits):
    """Prefer dates and quantities, then recurring terms. Avoid duplicate answers."""
    counts = Counter(terms(" ".join(h["text"] for h in hits)))
    used = set()
    groups = []
    for hit in hits:
        group = []
        for sentence in re.split(r"(?<=[.!?])\s+", hit["text"]):
            if not 5 <= len(sentence.split()) <= 42 or "____" in sentence:
                continue
            numbers = re.findall(r"\b\d+(?:[.,]\d+)*\b", sentence)
            words = sorted(terms(sentence), key=lambda w: counts[w], reverse=True)
            for word in numbers + words:
                if word in used:
                    continue
                pattern = re.compile(r"\b" + re.escape(word) + r"\b", re.I)
                match = pattern.search(sentence)
                if match:
                    group.append((pattern.sub("____", sentence), match[0], hit))
                    used.add(word)
                    break
            if len(group) == 5:
                break
        groups.append(group)
    # Rotate through different passages before reusing the same one.
    return [g[i] for i in range(5) for g in groups if i < len(g)][:10]


def cited_points(answer, hits):
    """Keep cited lines only. Citation presence does not prove factual support."""
    lines, files = [], set()
    for line in answer.splitlines():
        refs = [int(n) for n in re.findall(r"\[(\d{1,3})\]", line)]
        if not refs or not all(1 <= n <= len(hits) for n in refs):
            continue
        claim = re.sub(r"\[\d+\]", "", line)
        evidence = " ".join(hits[n-1]["text"] for n in refs)
        if not numbers_in(claim).issubset(numbers_in(evidence)):
            continue
        files.update(hits[n-1]["file_id"] for n in refs)
        lines.append(line.strip().replace("**", ""))
    if files == {h["file_id"] for h in hits}:
        return "\n\n".join(lines)
    return None


def numbers_in(text):
    return set(re.findall(r"\b\d+(?:[.,]\d+)*\b", text))


def extracts(hits):
    """Show exact text when generation omits a document or usable citations."""
    points = []
    for n, hit in enumerate(hits, 1):
        label = hit["label"] if "label" in hit.keys() else ""
        text = hit["text"]
        if len(text) > 280:
            text = text[:280].rsplit(" ", 1)[0] + "…"
        points.append(f"{label}{text} [{n}]")
    return "\n\n".join(points)
