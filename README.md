# DocShare

[![Tests](https://github.com/ShreeyaKamath/DocShare/actions/workflows/tests.yml/badge.svg)](https://github.com/ShreeyaKamath/DocShare/actions/workflows/tests.yml)

DocShare is a local file-sharing app with permission-aware search and document Q&A. Upload PDF, TXT, or Markdown files up to 10 MB, share them with registered users, and trace answers back to source passages.

FastAPI serves a plain HTML, CSS, and JavaScript interface. SQLite FTS5 handles keyword search. FastEmbed generates local embeddings with `BAAI/bge-small-en-v1.5`. Hybrid search combines both rankings using reciprocal rank fusion.

## Quick start

Use Python 3.12 with SQLite FTS5 support.

```sh
git clone https://github.com/ShreeyaKamath/DocShare.git
cd DocShare
python -m venv .venv
```

Activate the environment with `.\.venv\Scripts\Activate.ps1` in PowerShell or `source .venv/bin/activate` on macOS and Linux. Then run:

```sh
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --no-proxy-headers
```

Open [DocShare](http://127.0.0.1:8000), create an account, and upload a document. Once its status is **Ready**, ask a question. The first upload or evaluation downloads the embedding model. Scanned PDFs require OCR before upload.

By default, DocShare shows matching passages with citations. To enable Claude, copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY` before starting the server. This sends questions and retrieved passages to Anthropic and may incur charges. Keep `.env` private.

## Sharing and access

Open **Manage access** on a file you own to review recipients and invitations.

- **Share** grants direct access until revoked.
- **Create link** invites one registered account for 1 minute to 30 days. The recipient must sign in and accept. Expiry runs from creation.
- **Cancel link** preserves direct access. **Revoke all access** removes both grants for that recipient.

Downloads and retrieval use the same visibility rule. DocShare rechecks access after retrieval and before returning an answer. Revocation cannot recall downloaded copies. A localhost link works only on the host machine.

## Docker

```sh
docker build -t docshare .
docker run --rm -p 127.0.0.1:8080:8000 -v docshare-data:/app/data -v docshare-models:/app/models docshare
```

Open [DocShare on port 8080](http://127.0.0.1:8080). The named volumes persist files, SQLite data, and model downloads separately from the Python setup.

## Tests and retrieval evaluation

```sh
python -m pytest
python -m eval.run
```

Tests use temporary storage and mocked embeddings. [GitHub Actions](.github/workflows/tests.yml) builds the image, runs pytest offline, and checks server startup.

The evaluation uses real embeddings and [24 questions over 12 synthetic documents](eval/data.py). The local run produced these results:

| Search | Recall@1 | Recall@3 | MRR |
| --- | ---: | ---: | ---: |
| Keyword | 0.67 | 0.79 | 0.72 |
| Semantic | 0.83 | 1.00 | 0.90 |
| Hybrid | 0.71 | 0.92 | 0.81 |

Semantic search ranked highest on this small dataset. These scores measure retrieval only. They do not establish answer accuracy or performance on other document collections.
