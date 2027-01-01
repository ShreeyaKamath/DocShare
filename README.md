# DocShare

[![Tests](https://github.com/ShreeyaKamath/DocShare/actions/workflows/tests.yml/badge.svg)](https://github.com/ShreeyaKamath/DocShare/actions/workflows/tests.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![SQLite FTS5](https://img.shields.io/badge/SQLite-FTS5-003B57?logo=sqlite&logoColor=white)
![FastEmbed](https://img.shields.io/badge/FastEmbed-6046C7)
![JavaScript](https://img.shields.io/badge/JavaScript-F7DF1E?logo=javascript&logoColor=222222)
![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white)

**DocShare is a self-hosted document sharing and search application.** Owners control who can preview, download, and ask questions about their files. Search and answers use only documents the signed-in user owns or has permission to query.

Upload PDFs, text, Markdown, PNG, or JPEG files up to 10 MB and share them directly or through expiring invitations. **Retrieval-augmented generation (RAG)** runs locally by default. DocShare combines keyword and semantic search to answer questions from up to three permitted passages. No paid API key is required.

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
python -m app.generation --setup
python -m uvicorn app.main:app --reload --no-proxy-headers --no-access-log
```

Open [DocShare](http://127.0.0.1:8000), create an account, and upload a document. Once its status is **Ready**, ask a question. Local OCR runs on uploaded images (up to 16 megapixels) and PDF pages with no extractable text. Check OCR results against the original, especially for formulas, handwriting, or low-resolution scans.

## Workspace

- Select up to 50 ready files with the checkboxes to limit chat. An empty selection searches all files with AI access. Filename and folder filters affect the library view only.
- Choose **Upload files** or drag several documents into the library. Each file has a 10 MB limit. Successful uploads stay in the library if another file fails. Retry just the failed files from the dialog.
- Switch between **Grid** and **List**. Grid previews show the first PDF page, a resized image, or the beginning of a text document. Your browser remembers the layout.
- **Trash** keeps files until you permanently delete them. Moving a file there revokes shares and invitations, hides related chats, and excludes it from search and answers. Restoring the file makes it private and brings back your related chats if all their sources are accessible. Permanent deletion removes the file and dependent chats.
- Star files or move them to a personal folder. Entering a new folder name creates it. Empty folders disappear. These settings are private to your account.
- **Storage** shows the size of your original uploads (including Trash), usage by file type, and the five largest files. It excludes shared files, indexes, and model weights.
- **Activity** shows the latest 100 actions you performed or that occurred on files you own, subject to current access. Tracking starts when this version is installed. Deleted files disappear from history.
- **Dark mode** follows the system setting until you choose a theme in the browser.

## Study tools

- Click a tag or search by keyword to find files. DocShare suggests up to three frequent words from the first five indexed passages. Tags and study tools require **Ask AI** access.
- Open **Study** and choose a ready document. **Create study notes** uses up to six passages. **Compare documents** samples up to three passages from each of two files. The selected model generates the response and the result appears in saved chats.
- DocShare filters out lines without valid citations or with numbers missing from the cited passages. If any selected document lacks a remaining citation, it shows source extracts instead. Notes and comparisons can omit details even in short files. Check the passages to verify each claim.
- **Flashcards** and **Quiz** use up to ten fill-in-the-blank prompts from source sentences. Reveal the answer and open its source, or type the missing word or number for a score. Matching ignores case and surrounding whitespace. Practice runs locally without a language model. Scores last until you leave the exercise.

## Local document Q&A

Setup downloads the search model and verifies the default Qwen weights. Choose a model in **Ask your files**. The selection is saved in the current browser tab. On localhost, select **Download** to install an optional model on the server. For remote users, the server owner installs models with the commands below.

| Local model | Download | Install command |
| --- | ---: | --- |
| [Qwen2.5 1.5B](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF) (default) | 1.12 GB | `python -m app.generation qwen-1.5b` |
| [Qwen2.5 0.5B](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF) | 491 MB | `python -m app.generation qwen-0.5b` |
| [SmolLM2 1.7B](https://huggingface.co/HuggingFaceTB/SmolLM2-1.7B-Instruct-GGUF) | 1.06 GB | `python -m app.generation smollm2` |

All three use quantized GGUF weights on the CPU. Only one generator is cached at a time. Weights stay outside Git in `data/models`. Set `DOCSHARE_MODEL_DIR` in the shell to use another drive.

New uploads use overlapping chunks that respect sentence boundaries where possible. Search corrects common query mistakes using visible vocabulary, reranks passages with smaller semantic windows, and favors distinct pages. Existing files benefit from reranking without reindexing.

### Working with answers

- **Streaming.** Answers appear progressively. Choose **Stop** to interrupt generation. DocShare checks file access before sending each update. Text already delivered cannot be recalled.
- **Saved chats.** Completed exchanges are stored in SQLite, including questions, answers, and references to the source passages. Use **Saved chats** to resume or delete a conversation after signing back in. **New chat** starts fresh without deleting history. Follow-ups use the two most recent turns from the same account, model, and selection.
- **Summaries.** Choose **Summarize** on a ready file to start a conversation about it. Longer files are sampled at up to six positions in reading order, so a summary may omit details.
- **Citations.** Click a numbered citation or open **Sources** to inspect the supporting passage. PDF pages and scans show an overlay when the text matches uniquely. When alignment fails, DocShare shows the extracted passage with a link to the original. A highlight identifies the retrieved passage, not proof that every claim is correct.

If any contributing file becomes inaccessible, the conversation is hidden and its history is excluded from future answers. Deleting a file removes conversations that depend on it. Saved messages are stored as plain text in the local database. Protect the data directory and any backups accordingly.

**Optional Claude integration.** Set `ANTHROPIC_API_KEY` in a private `.env` file to make Claude available to signed-in users. Selecting Claude sends questions and retrieved passages to Anthropic and may incur charges.

## Account security

Select the shield beside **Sign out** to view active sessions, end a specific session, or **Sign out everywhere**. Browser and device labels are approximate. Each session expires after 24 hours. Signing out invalidates the session on the server.

**Change password** requires the current password and a different new password of at least eight characters. DocShare replaces the current session and ends all others. Failed password checks count toward the login rate limit.

## Sharing and access

Open **Manage access** on a file you own to review recipients and invitations.

- All recipients can preview the document. Choose **Download** to allow the original file and **Ask AI** to allow retrieval, summaries, citations, and saved chats. Leave both unchecked for preview only. Recipients can still copy or capture displayed content.
- **Share** grants direct access until revoked. Use **Edit access** to change a direct grant. Existing shares and invitations retain both permissions when upgrading.
- **Create link** invites one registered account for 1 minute to 30 days. The recipient must sign in and accept. Expiry runs from creation.
- **Cancel link** preserves direct access. **Revoke all access** removes both grants for that recipient.

Direct access and accepted, unexpired invitations combine. To remove a permission, remove it from every active grant. DocShare rechecks access during answer generation. Revocation cannot recall previously delivered content. A localhost link works only on the host machine.

## Technology stack

| Component | Technologies | Role |
| --- | --- | --- |
| Web interface | HTML, CSS, JavaScript | File library, sharing controls, and document Q&A |
| API | Python 3.12, FastAPI, Uvicorn | Authentication, login rate limits, and file permissions |
| Storage | SQLite, FTS5, local filesystem | Account records, access grants, keyword index, and uploaded files |
| Document processing | pypdf, PDFium, RapidOCR, Pillow, FastEmbed | Text extraction, local OCR, and embeddings with `BAAI/bge-small-en-v1.5` |
| Hybrid search | NumPy, SQLite FTS5 | Semantic reranking, keyword matching, and page diversity |
| Answer generation | Qwen2.5, SmolLM2, llama-cpp-python, optional Claude API | Local generation by default, with retrieved sources |
| Testing and deployment | pytest, Playwright, Docker Compose, GitHub Actions | Permission tests, browser flows, container builds, and health checks |

## Docker Compose

```sh
docker compose build
docker compose run --rm docshare python -m app.generation --setup
docker compose up -d --wait
docker compose ps
```

Open [DocShare on port 8080](http://127.0.0.1:8080). Compose binds to localhost. Set `DOCSHARE_PORT` to change the host port. The first setup downloads the models. Later starts reuse the `docshare-models` volume. The `docshare-data` volume holds the database and uploads. A Python installation outside Docker has its own data directory.

Use `docker compose down` to stop the service and preserve both volumes. Back up the data volume before an upgrade. To update after pulling changes, run `docker compose up -d --build --wait`.

### Monitoring

- `GET /health/live` checks whether the server responds.
- `GET /health/ready` checks SQLite, the full-text index, and temporary writes in the uploads directory. It returns HTTP 503 if a check fails. Docker uses this probe. It does not load models or contact Claude.
- `docker compose logs -f docshare` shows request methods, route templates, status codes, and durations in milliseconds. The request logger omits query strings, path values, credentials, and request bodies. Keep Uvicorn's default access log disabled to avoid duplicate raw URLs.

## Tests and evaluation

```sh
python -m pytest
python -m eval.run
python -m eval.answers
```

Tests use temporary storage and mock the models. [GitHub Actions](.github/workflows/tests.yml) builds the image, runs pytest offline, checks Compose readiness, and exercises sharing and revocation in Chromium.

Run the browser check from the repository root with port 8277 available.

```sh
python -m pip install -r tests/requirements.txt
python -m playwright install chromium
python tests/browser.py
```

If Microsoft Edge is already installed, skip the Chromium download and run `python tests/browser.py --channel msedge`. The test uses two browser contexts and a temporary database. It checks desktop sharing, mobile chat, citation access, revocation, and sign-out. Model responses are simulated for this test.

The evaluation uses real embeddings and [24 questions over 12 synthetic documents](eval/data.py). The local run produced these results:

| Search | Recall@1 | Recall@3 | MRR |
| --- | ---: | ---: | ---: |
| Keyword | 0.67 | 0.79 | 0.72 |
| Semantic | 0.83 | 1.00 | 0.90 |
| Hybrid | 0.83 | 1.00 | 0.90 |

Hybrid and semantic search tied at the displayed precision on this small dataset. These scores measure retrieval only. They do not establish answer accuracy or performance on other document collections.

### Answer quality

`python -m eval.answers` runs the default local model on eight factual questions in an isolated database. It compares the expected fact with the answer and maps each numbered citation back to a known source document. On a local Qwen2.5 1.5B run, 8/8 answers contained the expected fact with a correct citation, and 9/9 citations pointed to the expected document. This is a limited check of factual grounding. It cannot detect every unsupported statement or evaluate open-ended explanations.
