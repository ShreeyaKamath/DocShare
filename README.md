# DocShare

[![CI](https://github.com/ShreeyaKamath/DocShare/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/ShreeyaKamath/DocShare/actions/workflows/tests.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![SQLite FTS5](https://img.shields.io/badge/SQLite-FTS5-003B57?logo=sqlite&logoColor=white)
![FastEmbed](https://img.shields.io/badge/FastEmbed-6046C7)
![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

**DocShare is a self-hosted file-sharing app that lets people ask questions about documents and trace answers back to the source.** Owners decide who can preview a file, download the original, or use it in AI chat. Search and answer generation run locally by default, without an API key.

[Quick start](#quick-start) · [Permissions](#permissions) · [How it works](#how-it-works) · [Configuration](#configuration) · [Tests and evaluation](#tests-and-evaluation)

## Quick start

Clone the repository and choose one setup below. The first setup needs internet access to download the embedding model and the default Qwen2.5 1.5B weights (1.12 GB).

```sh
git clone https://github.com/ShreeyaKamath/DocShare.git
cd DocShare
```

### Docker Compose

With Docker running, build the image, prepare the models, and start the service.

```sh
docker compose build
docker compose run --rm docshare python -m app.generation --setup
docker compose up -d --wait
```

Open [DocShare on port 8080](http://127.0.0.1:8080). Compose binds to localhost. Use `docker compose down` to stop the service while keeping the database, uploads, and models.

### Python development

Use Python 3.12 with SQLite FTS5 support. Run `python -m venv .venv`, then activate the environment.

| Shell | Activation command |
| --- | --- |
| PowerShell | `.\.venv\Scripts\Activate.ps1` |
| Bash or Zsh | `source .venv/bin/activate` |

```sh
python -m pip install -r requirements.txt
python -m app.generation --setup
python -m uvicorn app.main:app --reload --no-proxy-headers --no-access-log
```

Open [DocShare on port 8000](http://127.0.0.1:8000) or explore the [interactive API documentation](http://127.0.0.1:8000/docs).

### Try it in two minutes

1. Create an account. Save `Library books are due after 14 days.` in a file named `library.txt`.
2. Choose **Upload files**. Once the file is **Ready**, select its checkbox and ask “When are library books due?”
3. Open a numbered citation or **Sources** to check the answer against the original passage.
4. To test sharing, register a second account in a private browser window. From the owner account, open **Manage access** and share the file with that email.

## Permissions

Every recipient can preview the document. The owner can grant **Download** and **Ask AI** independently for direct shares and invitations.

| Recipient permissions | Preview | Download original | Chat, summaries, and study tools |
| --- | :---: | :---: | :---: |
| Preview only | Yes | No | No |
| Download | Yes | Yes | No |
| Ask AI | Yes | No | Yes |
| Both | Yes | Yes | Yes |

- **Direct shares** remain active until revoked. Invitations are tied to one registered account and expire 1 minute to 30 days after creation.
- **Grants combine.** Canceling an invitation preserves direct access. **Revoke all access** removes both grants. Recipients can still retain content they already viewed or downloaded.
- **Saved chats** become unavailable if the user loses AI access to any contributing document. DocShare rechecks access as it streams answers.
- **Trash** revokes sharing and excludes the file from retrieval. Restoring a file keeps it private. Permanent deletion also removes dependent conversations.

## How it works

FastAPI serves a plain HTML, CSS, and JavaScript interface. SQLite stores accounts, permissions, conversations, and indexed passages. Original files live on disk.

1. **Extract and index.** Upload PDF, TXT, Markdown, PNG, or JPEG files up to 10 MB each. RapidOCR reads images and PDF pages without extractable text. FastEmbed embeds overlapping passages using `BAAI/bge-small-en-v1.5`.
2. **Retrieve.** DocShare checks AI permissions, combines SQLite FTS5 keyword matches with semantic search, and reranks passages. Select up to 50 ready files to narrow chat. An empty selection searches all permitted files. Library filters alone do not limit chat.
3. **Answer.** The selected model uses up to three passages for ordinary questions. Follow-ups can use the two most recent turns. Open a citation to inspect the passage and, when available, its highlighted location.

**Study tools** generate notes from up to six passages or compare two documents using up to three passages each. If citation checks leave a document unrepresented, DocShare shows source extracts. Flashcards and quizzes use words and numbers from the text. Sampling can omit details, and citation checks cannot establish that every claim is correct.

See the [API](app/main.py), [permission rules](app/db.py), [retrieval pipeline](app/rag.py), [model integration](app/generation.py), and [study tools](app/study.py).

## Configuration

Local models run on the CPU through `llama-cpp-python`. Choose an installed model under **Ask your files**. To install another model, run `python -m app.generation qwen-0.5b` or `python -m app.generation smollm2`. For Docker, prefix either command with `docker compose run --rm docshare`.

| Setting | Purpose |
| --- | --- |
| `DATA_DIR` | Database and uploads. Defaults to `data/` for Python. |
| `DOCSHARE_MODEL_DIR` | Local generator weights. Defaults to `DATA_DIR/models` for Python. |
| `DOCSHARE_PORT` | Host port for Compose. Defaults to `8080`. |
| `ANTHROPIC_API_KEY` | Optional. Enables Claude for signed-in users. |

**Privacy.** Keep API keys in a private `.env` file using [.env.example](.env.example) as a template. Selecting Claude sends questions, retrieved passages, and relevant conversation context to Anthropic and may incur charges. Saved messages are stored as plain text. Protect the data directory and backups.

### Operations

Compose stores uploads and SQLite in `docshare-data` and model files in `docshare-models`. Back up the data volume before upgrading. After pulling changes, run `docker compose up -d --build --wait`.

- `GET /health/live` checks whether the server responds.
- `GET /health/ready` checks SQLite, FTS5, and temporary writes to upload storage. It returns HTTP 503 on failure. Model availability is checked separately from readiness.
- `docker compose logs -f docshare` shows request methods, route templates, status codes, and durations.

## Tests and evaluation

Run these commands from the repository root in the activated Python environment.

```sh
python -m pytest
python -m pip install -r tests/requirements.txt
python -m playwright install chromium
python tests/browser.py
```

The browser test uses port 8277, temporary storage, and simulated model responses. It exercises sharing, mobile chat, citations, revocation, and sign-out. [GitHub Actions](.github/workflows/tests.yml) also builds the image and checks Compose readiness.

### Retrieval results

Run `python -m eval.run` after model setup. The following local results use real embeddings and [24 questions over 12 synthetic documents](eval/data.py).

| Search method | Recall@1 | Recall@3 | Mean reciprocal rank |
| --- | ---: | ---: | ---: |
| Keyword | 0.67 | 0.79 | 0.72 |
| Semantic | 0.83 | 1.00 | 0.90 |
| Hybrid | 0.83 | 1.00 | 0.90 |

Semantic and hybrid search both retrieved the expected document in the top three for every question in this small dataset. These scores measure retrieval only.

Run `python -m eval.answers` to check the default local model against [eight factual questions](eval/answers.py). An earlier Qwen2.5 1.5B run matched the expected fact with a correct citation in 8/8 answers. All 9 citations pointed to the expected document. This check does not cover open-ended questions or detect every unsupported claim.
