import os, tempfile
from uuid import uuid4
os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["ANTHROPIC_API_KEY"] = ""
import numpy as np
import pytest
from app.db import db
from fastapi.testclient import TestClient
from app import rag
from app.generation import generate as generate_local
from app.main import app

rag.embed = lambda texts: np.ones((len(texts), 4), dtype=np.float32) / 2  # no model download
client = TestClient(app)

@pytest.fixture(autouse=True)
def offline_generator(monkeypatch):
    def generate(question, hits, key):
        return " ".join(h["text"] for h in hits)
    monkeypatch.setattr(rag.generation, "generate", generate)

def signup(email):
    r = client.post("/api/register", json={"email": email, "password": "password123"})
    return {"Authorization": "Bearer " + r.json()["token"]}

def test_share_and_revoke():
    a, b = signup("a@x.com"), signup("b@x.com")
    fid = client.post("/api/files", headers=a, files={"file": ("s.txt", b"the secret code is mango")}).json()["id"]
    sources = lambda: client.post("/api/ask", headers=b, json={"question": "secret code"}).json()["sources"]
    assert sources() == []
    assert client.get(f"/api/files/{fid}/download", headers=b).status_code == 404
    client.post(f"/api/files/{fid}/share", headers=a, json={"email": "b@x.com"})
    assert sources()
    client.post(f"/api/files/{fid}/revoke", headers=a, json={"email": "b@x.com"})
    assert sources() == []

def test_access_changes(monkeypatch):
    owner, reader, other = [signup(x + "@test.com") for x in ("owner", "reader", "other")]
    secret = "private mango record"
    fid = client.post("/api/files", headers=owner, files={"file": ("secret.txt", secret)}).json()["id"]
    url = f"/api/files/{fid}"
    recipient = {"email": "reader@test.com"}
    client.post("/api/files", headers=reader, files={"file": ("own.md", "public mango")})
    with db() as c:
        uid = c.execute("SELECT id FROM users WHERE email=?", (recipient["email"],)).fetchone()[0]

    def ask():
        return client.post("/api/ask", headers=reader, json={"question": "mango"}).json()

    def denied():
        assert client.get(url + "/download", headers=reader).status_code == 404
        assert fid not in [f["id"] for f in client.get("/api/files", headers=reader).json()]
        for mode in ("keyword", "semantic", "hybrid"):
            hits = rag.search(uid, "mango", mode=mode)
            assert hits and all(h["file_id"] != fid for h in hits)
        result = ask()
        assert secret not in result["answer"]
        assert all(s["file_id"] != fid for s in result["sources"])

    denied()
    assert client.post(url + "/share", headers=owner, json=recipient).status_code == 200
    for headers in (other, reader):
        assert client.delete(url, headers=headers).status_code == 404
        assert client.post(url + "/share", headers=headers, json={"email": "other@test.com"}).status_code == 404
        assert client.post(url + "/revoke", headers=headers, json=recipient).status_code == 404
    assert client.get(url + "/download", headers=other).status_code == 404
    assert client.get(url + "/download", headers=reader).text == secret
    assert secret in ask()["answer"]

    def revoke_during_answer(question, hits, key):
        assert client.post(url + "/revoke", headers=owner, json=recipient).status_code == 200
        return secret, "Local Qwen"

    with monkeypatch.context() as patch:
        patch.setattr(rag, "answer", revoke_during_answer)
        result = ask()
        assert secret not in result["answer"]
        assert not result["sources"]
    denied()
    assert client.get(url + "/download", headers=owner).text == secret

    assert client.post(url + "/share", headers=owner, json=recipient).status_code == 200
    embed = rag.embed

    def revoke_during_search(texts):
        assert client.post(url + "/revoke", headers=owner, json=recipient).status_code == 200
        return embed(texts)

    monkeypatch.setattr(rag, "embed", revoke_during_search)
    assert not rag.search(uid, "mango")


@pytest.mark.parametrize("name,body,status", [
    ("bad.exe", b"text", 400),
    ("empty.md", b"   ", 400),
    ("broken.pdf", b"not a PDF", 400),
    ("binary.txt", bytes([255, 0]), 400),
    ("large.txt", b"x" * 10_000_001, 413),
], ids=["extension", "blank", "pdf", "encoding", "oversized"])
def test_invalid_upload(name, body, status):
    headers = signup(name + "@upload.test")
    response = client.post("/api/files", headers=headers, files={"file": (name, body)})
    assert response.status_code == status
    assert client.get("/api/files", headers=headers).json() == []


def test_login_limit_and_expiry(monkeypatch):
    from types import SimpleNamespace
    from app import main
    clock = [2_000_000_000]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))
    email = "limited@test.com"
    signup(email)
    local = TestClient(app, client=("192.0.2.1", 1000))
    credentials = {"email": email, "password": "password123"}
    for _ in range(5):
        assert local.post("/api/login", json={"email": email.upper(), "password": "incorrect"}).status_code == 401
    clock[0] += 10
    blocked = local.post("/api/login", json=credentials)
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "290"
    assert client.post("/api/login", json=credentials).status_code == 200
    assert local.post("/api/login", json=credentials).status_code == 429
    clock[0] += 290
    assert local.post("/api/login", json=credentials).status_code == 200


def test_login_success_resets_failures():
    email = "reset@test.com"
    signup(email)
    for _ in range(2):
        for _ in range(4):
            assert client.post("/api/login", json={"email": email, "password": "incorrect"}).status_code == 401
        assert client.post("/api/login", json={"email": email, "password": "password123"}).status_code == 200


def test_ip_limit_across_unknown_emails():
    local = TestClient(app, client=("192.0.2.2", 1000))
    for i in range(31):
        r = local.post("/api/login", json={"email": f"unknown{i}@test.com", "password": "incorrect"})
        assert r.status_code == (401 if i < 30 else 429)


def test_concurrent_login_limit():
    from concurrent.futures import ThreadPoolExecutor
    local = TestClient(app, client=("192.0.2.3", 1000))

    def attempt(_):
        return local.post("/api/login", json={"email": "pending@test.com", "password": "incorrect"}).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert sorted(results) == [401] * 5 + [429] * 3


@pytest.fixture
def invitation():
    suffix = uuid4().hex
    email = suffix + "@reader.test"
    owner, reader = signup(suffix + "@owner.test"), signup(email)
    fid = client.post("/api/files", headers=owner, files={"file": ("note.txt", b"purple iris")}).json()["id"]
    return owner, reader, {"email": email}, f"/api/files/{fid}"


def issue(owner, recipient, url):
    response = client.post(url + "/link", headers=owner, json={**recipient, "minutes": 10})
    assert response.status_code == 200
    return {"token": response.json()["path"].split("#invite=")[1]}


def test_link_expiry(invitation):
    owner, reader, recipient, url = invitation
    link = issue(owner, recipient, url)
    assert client.post("/api/links/accept", json=link).status_code == 401
    assert client.post("/api/links/accept", headers=owner, json=link).status_code == 404

    def check(allowed):
        assert bool(client.get("/api/files", headers=reader).json()) == allowed
        assert client.get(url + "/download", headers=reader).status_code == (200 if allowed else 404)
        answer = client.post("/api/ask", headers=reader, json={"question": "iris"}).json()
        assert bool(answer["sources"]) == allowed
        assert ("purple iris" in answer["answer"]) == allowed

    check(False)
    assert client.post("/api/links/accept", headers=reader, json=link).status_code == 200
    check(True)
    for path in ("/link", "/cancel-link"):
        assert client.post(url + path, headers=reader, json=recipient).status_code == 404
    with db() as c:
        c.execute("UPDATE links SET expires=strftime('%s','now') WHERE file_id=?", (url.split("/")[-1],))
    check(False)
    assert client.post("/api/links/accept", headers=reader, json=link).status_code == 404


def test_direct_share_survives_link_expiry(invitation):
    owner, reader, recipient, url = invitation
    link = issue(owner, recipient, url)
    assert client.post("/api/links/accept", headers=reader, json=link).status_code == 200
    assert client.post(url + "/share", headers=owner, json=recipient).status_code == 200
    with db() as c:
        c.execute("UPDATE links SET expires=0 WHERE file_id=?", (url.split("/")[-1],))
    assert client.post("/api/links/accept", headers=reader, json=link).status_code == 404
    assert client.get(url + "/download", headers=reader).status_code == 200


def test_replace_cancel_and_revoke_link(invitation):
    owner, reader, recipient, url = invitation
    for minutes in (0, 43201):
        assert client.post(url + "/link", headers=owner, json={**recipient, "minutes": minutes}).status_code == 422
    first = issue(owner, recipient, url)
    second = issue(owner, recipient, url)
    def accept(link):
        return client.post("/api/links/accept", headers=reader, json=link).status_code
    assert accept(first) == 404
    assert accept(second) == 200
    assert client.post(url + "/share", headers=owner, json=recipient).status_code == 200
    assert client.post(url + "/cancel-link", headers=owner, json=recipient).status_code == 200
    assert accept(second) == 404
    assert client.get(url + "/download", headers=reader).status_code == 200
    third = issue(owner, recipient, url)
    assert accept(third) == 200
    assert client.post(url + "/revoke", headers=owner, json=recipient).status_code == 200
    assert accept(third) == 404
    assert client.get(url + "/download", headers=reader).status_code == 404
    last = issue(owner, recipient, url)
    assert client.delete(url, headers=owner).status_code == 200
    assert accept(last) == 404


def test_access_list_owner_only(invitation):
    owner, reader, recipient, url = invitation
    path = url + "/access"
    assert client.get(path).status_code == 401
    stranger = signup("outsider@access.test")
    assert client.get(path, headers=stranger).status_code == 404
    initial = client.get(path, headers=owner).json()
    assert len(initial) == 1 and initial[0]["owner"]
    assert initial[0]["email"].endswith("@owner.test")
    assert client.post(url + "/share", headers=owner, json=recipient).status_code == 200
    assert client.get(path, headers=reader).status_code == 404
    people = client.get(path, headers=owner).json()
    assert people[1] == {**recipient, "owner": 0, "direct": 1, "accepted": None, "expires": None,
                         "can_download": 1, "can_ask": 1, "link_download": None, "link_ask": None}
    other = client.post("/api/files", headers=owner, files={"file": ("other.txt", b"other")}).json()["id"]
    assert client.get(f"/api/files/{other}/access", headers=owner).json() == initial
    client.post(url + "/revoke", headers=owner, json=recipient)
    assert client.get(path, headers=owner).json() == initial


def test_access_list_links(invitation):
    owner, reader, recipient, url = invitation
    def people():
        return client.get(url + "/access", headers=owner).json()

    link = issue(owner, recipient, url)
    pending = people()[1]
    assert set(pending) == {"email", "owner", "direct", "accepted", "expires",
                            "can_download", "can_ask", "link_download", "link_ask"}
    assert pending["email"] == recipient["email"] and pending["expires"] > 0
    assert pending["accepted"] == pending["direct"] == 0
    assert client.post("/api/links/accept", headers=reader, json=link).status_code == 200
    assert client.get(url + "/access", headers=reader).status_code == 404
    assert people()[1]["accepted"] == 1
    client.post(url + "/share", headers=owner, json=recipient)
    assert len(people()) == 2 and people()[1]["direct"] == 1
    client.post(url + "/cancel-link", headers=owner, json=recipient)
    assert people()[1]["expires"] is None
    client.post(url + "/revoke", headers=owner, json=recipient)
    issue(owner, recipient, url)
    with db() as c:
        c.execute("UPDATE links SET expires=0 WHERE file_id=?", (url.split("/")[-1],))
    assert len(people()) == 1


def test_local_rag_uses_only_visible_context(monkeypatch):
    owner = signup("owner@rag.test")
    stranger = signup("other@rag.test")
    for headers, text in [(owner, b"orchid grows here"), (stranger, b"orchid hidden secret")]:
        client.post("/api/files", headers=headers, files={"file": ("garden.txt", text)})

    def generate(question, hits, key):
        assert question == "orchid"
        assert [hit["text"] for hit in hits] == ["orchid grows here"]
        return "It grows here [1]."

    monkeypatch.setattr(rag.generation, "generate", generate)
    response = client.post("/api/ask", headers=owner, json={"question": "orchid"}).json()
    assert response["mode"] == "Qwen2.5 1.5B"
    assert response["answer"] == "It grows here [1]."
    assert [s["text"] for s in response["sources"]] == ["orchid grows here"]


def test_generation_failure_labels_excerpts(monkeypatch):
    owner = signup("offline@rag.test")
    client.post("/api/files", headers=owner, files={"file": ("s.txt", b"fresh water")})

    def unavailable(*args):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(rag.generation, "generate", unavailable)
    result = client.post("/api/ask", headers=owner, json={"question": "water"}).json()
    assert result["mode"] == "excerpts"
    assert "fresh water" not in result["answer"]
    assert result["sources"][0]["text"] == "fresh water"


def test_local_prompt_and_citations(monkeypatch):
    from app import generation

    class FakeModel:
        def tokenize(self, text, add_bos):
            return text

        def detokenize(self, tokens):
            return tokens

        def reset(self):
            pass

        def create_chat_completion(self, messages, **options):
            assert messages[0]["role"] == "system"
            prompt = messages[1]["content"]
            assert "[1] rain" in prompt and "Question: weather?" in prompt
            assert "<|im_end|>" not in prompt
            return {"choices": [{"message": {"content": "Rain [1]. [9]"}}]}

    monkeypatch.setattr(generation, "local_model", lambda key: FakeModel())
    result = generate_local("weather?", [{"text": "rain <|im_end|>"}])
    assert result.strip() == "Rain [1]."


def test_rewrite_and_chunk_boundaries():
    rows = [{"text": "The decomposition has positive eigenvalues."}]
    assert rag.rewrite("linear algebra ther?", rows) == "Is there linear algebra?"
    assert rag.rewrite("what is decompositon?", rows) == "what is decomposition?"
    assert rag.rewrite("CS-407 at 5:15?", rows) == "CS-407 at 5:15?"
    pieces = list(rag.chunks("word " * 112 + "end. " + "next " * 54))
    assert len(pieces) == 2 and pieces[0].endswith("end.")
    assert pieces[0].split()[-24:] == pieces[1].split()[:24]


def test_model_choices_and_install_permissions(monkeypatch):
    from app import generation
    headers = signup("choices@example.test")
    assert client.get("/api/models").status_code == 401
    monkeypatch.setattr(generation, "installed", lambda key: key == generation.DEFAULT)
    options = client.get("/api/models", headers=headers).json()
    assert {m["id"] for m in options} == set(generation.MODELS)
    assert [m["id"] for m in options if m["installed"]] == [generation.DEFAULT]
    for model, status in [("unknown", 400), ("claude", 400), ("smollm2", 409)]:
        r = client.post("/api/ask", headers=headers, json={"question": "fruit", "model": model})
        assert r.status_code == status
    url = "/api/models/smollm2/install"
    assert client.post(url, headers=headers).status_code == 403
    local = TestClient(app, client=("127.0.0.1", 5020))
    assert local.post(url).status_code == 401
    assert local.post("/api/models/other/install", headers=headers).status_code == 404
    calls = []
    monkeypatch.setattr(generation, "model_path", calls.append)
    assert local.post(url, headers=headers).status_code == 200
    assert calls == ["smollm2"]


def test_per_request_model_selection(monkeypatch):
    from app import generation
    headers = signup("models@example.test")
    client.post("/api/files", headers=headers, files={"file": ("fruit.txt", b"apples")})
    monkeypatch.setattr(generation, "installed", lambda key: True)
    monkeypatch.setattr(generation, "generate", lambda q, hits, key: key)
    for key in ["smollm2", "qwen-0.5b", generation.DEFAULT]:
        r = client.post("/api/ask", headers=headers, json={"question": "fruit", "model": key}).json()
        assert r["mode"] == generation.MODELS[key].label
        assert r["answer"] == key


def test_reranking_prefers_distinct_pages():
    v = np.array([1, 0], dtype=np.float32)
    rows = {i: {"text": text, "page": page, "vec": v.tobytes(), "file_id": 1}
            for i, (page, text) in enumerate([(2, "detail"), (2, "detail two"), (1, "introduction")])}
    hits = rag.rerank(rows, "Is there algebra?", v, [0, 1, 2], [], 2)
    assert [h["page"] for h in hits] == [1, 2]


def test_scoped_chat_and_followup(invitation, monkeypatch):
    owner, reader, recipient, url = invitation
    first = int(url.split("/")[-1])
    second = client.post("/api/files", headers=owner, files={"file": ("b.txt", b"orange lily")}).json()["id"]
    prompts = []

    def generate(question, hits, key):
        prompts.append(question)
        return hits[0]["text"]

    monkeypatch.setattr(rag.generation, "generate", generate)
    def ask(headers, ids, token=None):
        return client.post("/api/ask", headers=headers, json={
            "question": "What color is it?", "file_ids": ids, "conversation": token})

    assert ask(reader, [first]).status_code == 404
    assert ask(owner, []).status_code == 422
    result = ask(owner, [first]).json()
    assert [s["file_id"] for s in result["sources"]] == [first]
    token = result["conversation"]
    ask(owner, [first], token)
    assert "purple iris" in prompts[-1]
    ask(owner, [second], token)
    assert "purple iris" not in prompts[-1]
    assert len(ask(owner, [first, second]).json()["sources"]) == 2
    client.post(url + "/share", headers=owner, json=recipient)
    ask(reader, [first], token)
    assert "purple iris" not in prompts[-1]
    old = ask(reader, None).json()["conversation"]
    client.post(url + "/revoke", headers=owner, json=recipient)
    assert ask(reader, [first], old).status_code == 404
    client.post("/api/files", headers=reader, files={"file": ("green.txt", b"green pine")})
    response = ask(reader, None, old)
    assert "purple iris" not in prompts[-1] and "purple iris" not in response.text


def test_private_folders_activity_and_sizes(invitation):
    owner, reader, recipient, url = invitation
    prefs = {"folder": "Botany", "favorite": True}
    def listing(who):
        return client.get("/api/files", headers=who).json()
    def history(who):
        return client.get("/api/activity", headers=who).json()

    assert client.get("/api/activity").status_code == 401
    assert client.put(url + "/organization", headers=reader, json=prefs).status_code == 404
    assert listing(owner)[0]["size"] == len(b"purple iris")
    assert history(owner)[0]["action"] == "Uploaded"
    client.post(url + "/share", headers=owner, json=recipient)
    assert client.put(url + "/organization", headers=reader, json=prefs).status_code == 200
    assert listing(reader)[0]["favorite"] and listing(reader)[0]["folder"] == "Botany"
    assert not listing(owner)[0]["favorite"] and not listing(owner)[0]["folder"]
    client.get(url + "/download", headers=reader)
    assert [r["action"] for r in history(owner)] == ["Downloaded", "Shared", "Uploaded"]
    assert [r["action"] for r in history(reader)] == ["Downloaded"]
    client.post(url + "/revoke", headers=owner, json=recipient)
    assert not listing(reader) and not history(reader)
    assert history(owner)[0]["action"] == "Revoked access"


def test_image_validation_and_ocr(monkeypatch):
    from io import BytesIO
    from PIL import Image
    from app import ocr
    headers = signup("ocr@example.test")
    def send(name, body):
        return client.post("/api/files", headers=headers, files={"file": (name, body)})

    assert send("fake.jpg", b"fake").status_code == 400
    monkeypatch.setattr(ocr, "recognize", lambda image: "blue jay")
    for fmt in ("PNG", "JPEG", "PDF"):
        stream = BytesIO()
        Image.new("RGB", (100, 100), "white").save(stream, fmt)
        if fmt == "PNG":
            assert send("fake.jpg", stream.getvalue()).status_code == 400
        fid = send("scan." + fmt.lower(), stream.getvalue()).json()["id"]
        r = client.post("/api/ask", headers=headers, json={"question": "bird", "file_ids": [fid]})
        assert r.json()["sources"][0]["text"] == "blue jay"
        preview = client.get(f"/api/files/{fid}/thumbnail", headers=headers)
        assert preview.headers["content-type"] == "image/jpeg"
        assert max(Image.open(BytesIO(preview.content)).size) <= 480


def test_answer_evaluation_checks_source_identity():
    from eval.answers import score
    assert score("14 days [1]", [2, 1], 1, "14 days") == (True, False, 0, 1)
    assert score("14 days [2]", [2, 1], 1, "14 days") == (True, True, 1, 1)
    assert score("10 days [2]", [2, 1], 1, "14 days") == (False, False, 1, 1)
    assert score("14 days [0] [7]", [1], 1, "14 days") == (True, False, 0, 2)


def test_saved_chat_is_private_and_deleted_with_file(invitation):
    owner, reader, recipient, url = invitation
    fid = int(url.split("/")[-1])
    req = {"question": "flower?", "file_ids": [fid]}
    first = client.post("/api/ask", headers=owner, json=req).json()
    token = first["conversation"]
    path = "/api/chats/" + token
    assert client.get("/api/chats").status_code == 401
    assert client.get(path, headers=reader).status_code == 404
    assert client.delete(path, headers=reader).status_code == 404
    assert client.get("/api/chats", headers=reader).json() == []
    second = client.post("/api/ask", headers=owner, json={**req, "conversation": token}).json()
    assert second["conversation"] == token
    title = client.get("/api/chats", headers=owner).json()[0]
    assert title["count"] == 2 and title["title"] == req["question"]
    saved = client.get(path, headers=owner).json()
    assert saved["file_ids"] == [fid] and len(saved["turns"]) == 2
    assert saved["turns"][0]["sources"] == first["sources"]
    client.delete(url, headers=owner)
    assert client.get(path, headers=owner).status_code == 404
    with db() as c:
        assert not c.execute("SELECT 1 FROM turns WHERE chat_id=?", (token,)).fetchone()


def test_reader_cannot_reopen_revoked_chat_or_citation(invitation):
    owner, reader, recipient, url = invitation
    client.post(url + "/share", headers=owner, json=recipient)
    data = client.post("/api/ask", headers=reader, json={"question": "iris"}).json()
    cid = data["sources"][0]["chunk_id"]
    chat = "/api/chats/" + data["conversation"]
    assert client.get(chat, headers=reader).status_code == 200
    client.post(url + "/revoke", headers=owner, json=recipient)
    assert client.get("/api/chats", headers=reader).json() == []
    assert client.get(chat, headers=reader).status_code == 404
    assert client.get(url + f"/citations/{cid}", headers=reader).status_code == 404


def test_stream_stops_after_revocation(invitation, monkeypatch):
    import json
    owner, reader, recipient, url = invitation
    client.post(url + "/share", headers=owner, json=recipient)

    def stream(*args):
        yield "First"
        client.post(url + "/revoke", headers=owner, json=recipient)
        yield "private answer"

    monkeypatch.setattr(rag.generation, "completion", stream)
    r = client.post("/api/ask", headers=reader, json={"question": "iris", "stream": True})
    events = [json.loads(line) for line in r.iter_lines()]
    assert events[0] == {"delta": "First"} and "error" in events[-1]
    assert "private answer" not in r.text
    with db() as c:
        assert not c.execute("SELECT 1 FROM chat_files WHERE file_id=?", (url.split("/")[-1],)).fetchone()


def test_one_click_summary_is_scoped_and_streamed(invitation, monkeypatch):
    import json
    owner, reader, _, url = invitation
    fid = int(url.split("/")[-1])
    request = {"question": "summary", "summary": True, "stream": True}
    assert client.post("/api/ask", headers=owner, json=request).status_code == 400
    request["file_ids"] = [fid]
    assert client.post("/api/ask", headers=reader, json=request).status_code == 404

    def stream(question, hits, key):
        assert question == rag.generation.SUMMARY
        assert [h["file_id"] for h in hits] == [fid]
        yield "An iris"
        yield " [1]."

    monkeypatch.setattr(rag.generation, "completion", stream)
    r = client.post("/api/ask", headers=owner, json=request)
    events = [json.loads(line) for line in r.iter_lines()]
    assert [event["delta"] for event in events[:-1]] == ["An iris", " [1]."]
    assert events[-1]["answer"] == "An iris [1]."
    path = "/api/chats/" + events[-1]["conversation"]
    assert client.delete(path, headers=owner).status_code == 200
    assert client.get(path, headers=owner).status_code == 404


def test_citation_alignment_requires_unique_match():
    from app.highlight import locate
    assert locate("a red\nrose blooms", "red rose") == (2, 10)
    assert locate("red rose red rose", "red rose") is None
    assert locate("red rose", "blue rose") is None


def test_interrupted_response_closes_generator():
    import asyncio
    from app.main import AnswerStream
    closed = []

    def events():
        try:
            yield "part"
            yield "more"
        finally:
            closed.append(True)

    async def disconnected(self, scope, receive, send):
        assert next(self.events) == "part"
        raise asyncio.CancelledError

    from unittest.mock import patch
    with patch("app.main.StreamingResponse.__call__", disconnected):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(AnswerStream(events())({}, None, None))
    assert closed == [True]


def test_summary_samples_beginning_and_end(invitation):
    owner, reader, _, url = invitation
    fid = int(url.split("/")[-1])
    with db() as c:
        uid = c.execute("SELECT owner_id FROM files WHERE id=?", (fid,)).fetchone()[0]
        for page in range(2, 13):
            c.execute("INSERT INTO chunks(file_id,page,text) VALUES(?,?,?)", (fid, page, f"Page {page}"))
    hits = rag.summary_passages(uid, fid)
    assert len(hits) == 6 and hits[0]["page"] == 1 and hits[-1]["page"] == 12
    assert not rag.summary_passages(-1, fid)


def test_trash_and_private_restore(invitation):
    owner, reader, recipient, url = invitation
    fid = int(url.split("/")[-1])
    assert client.get(url + "/thumbnail", headers=reader).status_code == 404
    link = issue(owner, recipient, url)
    client.post(url + "/share", headers=owner, json=recipient)
    preview = client.get(url + "/thumbnail", headers=reader)
    assert preview.text == "purple iris" and "no-store" in preview.headers["cache-control"]
    assert client.post(url + "/trash", headers=reader).status_code == 404
    question = {"question": "purple iris"}
    def chat(headers):
        result = client.post("/api/ask", headers=headers, json=question).json()
        assert result["sources"][0]["file_id"] == fid
        return "/api/chats/" + result["conversation"]

    mine, shared = chat(owner), chat(reader)
    assert client.post(url + "/trash", headers=owner).status_code == 200
    assert client.get("/api/files?trash=true", headers=owner).json()[0]["id"] == fid
    assert not client.get("/api/files?trash=true", headers=reader).json()
    for headers, path in [(owner, mine), (reader, shared)]:
        assert not client.get("/api/files", headers=headers).json()
        assert client.get(path, headers=headers).status_code == 404
        for suffix in ("/download", "/thumbnail", "/access"):
            assert client.get(url + suffix, headers=headers).status_code == 404
        assert not client.post("/api/ask", headers=headers, json=question).json()["sources"]
    assert client.post(url + "/share", headers=owner, json=recipient).status_code == 404
    assert client.post(url + "/restore", headers=reader).status_code == 404
    assert client.delete(url + "?from_trash=true", headers=reader).status_code == 404
    assert client.post(url + "/restore", headers=owner).status_code == 200
    assert client.delete(url + "?from_trash=true", headers=owner).status_code == 404
    assert client.get(mine, headers=owner).status_code == 200
    assert client.get(shared, headers=reader).status_code == 404
    assert client.get(url + "/thumbnail", headers=reader).status_code == 404
    assert client.post("/api/links/accept", headers=reader, json=link).status_code == 404
    assert client.get(url + "/download", headers=owner).content == b"purple iris"
    chat(owner)


def test_permanent_removal_from_trash(invitation):
    from app.db import DATA
    owner, _, _, url = invitation
    fid = int(url.split("/")[-1])
    path = DATA / "files" / f"{fid}.txt"
    assert path.exists()
    assert client.post(url + "/trash", headers=owner).status_code == 200
    assert client.delete(url + "?from_trash=true", headers=owner).status_code == 200
    assert not path.exists()
    assert not client.get("/api/files?trash=true", headers=owner).json()
    assert client.post(url + "/restore", headers=owner).status_code == 404
    with db() as c:
        assert not c.execute("SELECT id FROM chunks WHERE file_id=?", (fid,)).fetchone()


def test_session_controls():
    email = uuid4().hex + "@session.test"
    first, stranger = signup(email), signup(uuid4().hex + "@other.test")
    def login():
        token = client.post("/api/login", json={"email": email, "password": "password123"}).json()["token"]
        return {"Authorization": "Bearer " + token}

    second = login()
    sessions = client.get("/api/sessions", headers=first)
    current, other = sessions.json()
    assert current["current"] and not other["current"]
    for headers in first, second:
        assert headers["Authorization"].split()[1] not in sessions.text
    path = "/api/sessions/" + other["id"]
    assert client.delete(path, headers=stranger).status_code == 404
    assert client.get("/api/files", headers=second).status_code == 200
    assert client.delete(path, headers=first).status_code == 200
    assert client.get("/api/files", headers=second).status_code == 401
    third = login()
    assert client.post("/api/logout", headers=third).status_code == 200
    assert client.get("/api/files", headers=third).status_code == 401
    fourth = login()
    assert client.post("/api/logout?everywhere=true", headers=first).status_code == 200
    for headers in first, fourth:
        assert client.get("/api/files", headers=headers).status_code == 401
    assert client.get("/api/files", headers=stranger).status_code == 200


def test_password_rotation():
    email = uuid4().hex + "@password.test"
    first = signup(email)
    creds = {"email": email, "password": "password123"}
    second = client.post("/api/login", json=creds).json()["token"]
    def change(current, new):
        return client.post("/api/password", headers=first, json={"current": current, "new": new})

    assert change("incorrect", "updated1234").status_code == 403
    assert change("password123", "short").status_code == 422
    assert change("password123", "password123").status_code == 400
    fresh = change("password123", "updated1234").json()["token"]
    for headers in first, {"Authorization": "Bearer " + second}:
        assert client.get("/api/files", headers=headers).status_code == 401
    assert client.get("/api/files", headers={"Authorization": "Bearer " + fresh}).status_code == 200
    assert client.post("/api/login", json=creds).status_code == 401
    assert client.post("/api/login", json={**creds, "password": "updated1234"}).status_code == 200


def test_independent_permissions_and_downgrade(invitation):
    owner, reader, recipient, url = invitation
    fid = int(url.split("/")[-1])
    question = {"question": "iris"}
    def grant(download, ask):
        data = dict(recipient, can_download=download, can_ask=ask)
        assert client.post(url + "/share", headers=owner, json=data).status_code == 200

    assert client.get(url + "/pages/1", headers=reader).status_code == 404
    grant(False, True)
    assert client.get(url + "/pages/1", headers=reader).text == "purple iris"
    assert client.get(url + "/pages/2", headers=reader).status_code == 404
    for path in ("/download", "/download?preview=true"):
        assert client.get(url + path, headers=reader).status_code == 404
    result = client.post("/api/ask", headers=reader, json=question).json()
    chat = "/api/chats/" + result["conversation"]
    citation = url + "/citations/" + str(result["sources"][0]["chunk_id"])
    assert client.get(chat, headers=reader).status_code == 200
    grant(True, False)
    assert client.get(url + "/download", headers=reader).status_code == 200
    assert client.get(chat, headers=reader).status_code == 404
    assert client.get(citation, headers=reader).status_code == 404
    assert not client.post("/api/ask", headers=reader, json=question).json()["sources"]
    for summary in (True, False):
        scoped = dict(question, file_ids=[fid], summary=summary)
        assert client.post("/api/ask", headers=reader, json=scoped).status_code == 404
    grant(False, False)
    assert client.get(url + "/download", headers=reader).status_code == 404
    assert client.get(url + "/thumbnail", headers=reader).text == "purple iris"
    client.post(url + "/revoke", headers=owner, json=recipient)
    assert client.get(url + "/pages/1", headers=reader).status_code == 404


def test_permissions_combine_only_while_link_is_active(invitation):
    owner, reader, recipient, url = invitation
    direct = dict(recipient, can_download=True, can_ask=False)
    link = dict(recipient, can_download=False, can_ask=True)
    def permissions():
        f, = client.get("/api/files", headers=reader).json()
        return f["can_download"], f["can_ask"]

    invitation = client.post(url + "/link", headers=owner, json=link).json()
    client.post(url + "/share", headers=owner, json=direct)
    assert permissions() == (1, 0)
    token = invitation["path"].split("=")[1]
    client.post("/api/links/accept", headers=reader, json={"token": token})
    assert permissions() == (1, 1)
    with db() as c:
        c.execute("UPDATE links SET expires=0 WHERE file_id=?", (url.split("/")[-1],))
    assert permissions() == (1, 0)
    assert not client.post("/api/ask", headers=reader, json={"question": "iris"}).json()["sources"]


def test_stream_stops_on_logout(invitation, monkeypatch):
    owner, _, _, _ = invitation
    def stream(*args):
        yield "First"
        client.post("/api/logout", headers=owner)
        yield "later content"

    monkeypatch.setattr(rag.generation, "completion", stream)
    response = client.post("/api/ask", headers=owner, json={"question": "iris", "stream": True})
    assert "First" in response.text and "later content" not in response.text and "error" in response.text


def test_tags_and_practice_follow_ai_grants(invitation):
    owner, reader, recipient, _ = invitation
    text = "Libraries allow students to borrow books for 14 days. Libraries charge 5 rupees per late day."
    fid = client.post("/api/files", headers=owner, files={"file": ("rules.txt", text)}).json()["id"]
    path = f"/api/files/{fid}"
    card = path + "/practice/0"
    assert client.get(card, headers=reader).status_code == 404
    client.post(path + "/share", headers=owner, json=dict(recipient, can_ask=False))
    assert not client.get("/api/files", headers=reader).json()[0]["tags"]
    assert client.get(card, headers=reader).status_code == 404
    client.post(path + "/share", headers=owner, json=dict(recipient, can_download=False))
    item = client.get("/api/files", headers=reader).json()[0]
    assert item["tags"][0] == "libraries" and "sample" not in item
    prompt = client.get(card, headers=reader).json()
    assert prompt["count"] == 2 and "____" in prompt["prompt"] and "answer" not in prompt
    answer = client.get(card + "?reveal=true", headers=reader).json()
    assert answer["answer"] == "14" and answer["source"]["file_id"] == fid
    client.post(path + "/revoke", headers=owner, json=recipient)
    assert client.get(card + "?reveal=true", headers=reader).status_code == 404
    client.post(path + "/trash", headers=owner)
    assert client.get(card, headers=owner).status_code == 404


def test_compare_requires_both_files_and_checks_saved_chat(invitation, monkeypatch):
    owner, reader, recipient, url = invitation
    first = int(url.split("/")[-1])
    second = client.post("/api/files", headers=reader, files={"file": ("b.txt", "yellow rose")}).json()["id"]
    body = {"question": "Compare", "task": "compare", "file_ids": [first, second]}
    def ask(**changes):
        return client.post("/api/ask", headers=reader, json={**body, **changes})

    assert ask(file_ids=[second, second]).status_code == 400
    assert ask(task="notes").status_code == 400
    assert ask().status_code == 404
    client.post(url + "/share", headers=owner, json=dict(recipient, can_ask=False))
    assert ask().status_code == 404
    client.post(url + "/share", headers=owner, json=recipient)
    def compare(question, hits, key):
        assert question == rag.generation.COMPARE
        assert [h["label"] for h in hits] == ["Document A: ", "Document B: "]
        return "A has a purple iris [1]. B has a yellow rose [2]."

    monkeypatch.setattr(rag.generation, "generate", compare)
    result = ask().json()
    assert "[2]" in result["answer"]
    assert [s["file_id"] for s in result["sources"]] == [first, second]
    chat = "/api/chats/" + result["conversation"]
    assert client.get(chat, headers=reader).status_code == 200
    client.post(url + "/revoke", headers=owner, json=recipient)
    assert client.get(chat, headers=reader).status_code == 404


def test_study_citation_fallback(invitation, monkeypatch):
    owner, reader, _, url = invitation
    fid = int(url.split("/")[-1])
    req = {"question": "Notes", "task": "notes", "file_ids": [fid], "stream": True}
    assert client.post("/api/ask", headers=reader, json=req).status_code == 404
    def generate(question, hits, key):
        assert question == rag.generation.NOTES
        yield "Uncited invention [99]"

    monkeypatch.setattr(rag.generation, "completion", generate)
    reply = client.post("/api/ask", headers=owner, json=req)
    assert "invention" not in reply.text
    assert reply.json()["answer"] == "purple iris [1]"
    assert reply.json()["mode"] == "Source extracts"


def test_practice_deck_avoids_duplicate_answers():
    from app.study import cards
    hit = {"text": "A telescope magnifies the distant planets. A telescope magnifies the distant planets."}
    deck = cards([hit])
    assert len({answer.lower() for _, answer, _ in deck}) == len(deck)
    assert cards([{"text": "Too short."}]) == []


def test_comparison_numbers_require_support_on_each_line():
    from app.study import cited_points
    hits = [{"file_id": 1, "text": "14 days and 5 rupees"},
            {"file_id": 2, "text": "21 days and 3 rupees"}]
    assert not cited_points("14 vs 21 days [1]\n5 vs 3 rupees [2]", hits)
    line = "14 vs 21 days [1] [2]"
    assert cited_points(line, hits) == line


def test_health_probes(monkeypatch):
    import sqlite3
    from app import monitoring

    assert client.get("/health/live").json() == {"status": "alive"}
    assert client.get("/health/ready").json() == {"status": "ready"}

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("private database details")

    monkeypatch.setattr(monitoring, "db", unavailable)
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert client.get("/health/live").status_code == 200


def test_readiness_on_storage_failure(monkeypatch, tmp_path):
    from app import monitoring

    monkeypatch.setattr(monitoring, "DATA", tmp_path / "missing")
    response = client.get("/health/ready")
    assert response.status_code == 503
    assert str(tmp_path) not in response.text


def test_request_log_omits_private_values(caplog):
    import logging

    headers = signup(uuid4().hex + "@logs.test")
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        response = client.get("/api/chats/private-id?note=private-value", headers=headers)
    assert response.status_code == 404
    logs = " ".join(record.getMessage() for record in caplog.records if record.name == "uvicorn.error")
    assert "route=/api/chats/{token} status=404 duration_ms=" in logs
    assert "private-id" not in logs and "private-value" not in logs
    assert headers["Authorization"].split()[1] not in logs
