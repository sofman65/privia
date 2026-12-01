# Privia Backend

The FastAPI backend for **Privia**: ask questions about financial reports and regulations, and get answers with citations.

Async FastAPI on PostgreSQL + pgvector (one database for app data and vectors), JWT authentication, Alembic migrations, an ingestion worker that turns PDFs and EU legislation into cited, searchable chunks, and a pluggable ChatEngine abstraction that separates the API layer from any inference backend.

---

## Tech stack

| Layer | Technology |
|---|---|
| Framework | FastAPI 0.115 (async) |
| Language | Python 3.12, type-annotated |
| ORM | SQLAlchemy 2.0 async (asyncpg) |
| Migrations | Alembic 1.16 |
| Database | PostgreSQL 17 + pgvector |
| Auth | JWT (python-jose), PBKDF2 password hashing |
| Validation | Pydantic 2.12 + pydantic-settings |
| API docs | Scalar (OpenAPI) |
| Containerization | Docker (Python 3.12-slim) |

---

## Project structure

```
backend/
├── app/
│   ├── __init__.py
│   ├── main.py                     # FastAPI app factory, CORS, startup
│   ├── api/
│   │   ├── __init__.py
│   │   ├── router.py               # Central API router (/api prefix)
│   │   └── routes/
│   │       ├── auth.py             # /login, /signup, /me
│   │       ├── chat.py             # /query, /stream, /ws/chat
│   │       ├── conversations.py    # CRUD: list, get, update, delete
│   │       ├── health.py           # /health
│   │       └── scalar.py           # /scalar (API docs UI)
│   ├── core/
│   │   ├── config.py               # pydantic-settings (env vars)
│   │   ├── database.py             # Engine, SessionLocal, Base
│   │   ├── deps.py                 # FastAPI dependencies (get_db, get_current_user)
│   │   ├── logging.py              # Structured logging setup
│   │   └── security.py             # JWT encode/decode, password hashing
│   ├── engine/
│   │   ├── __init__.py             # get_engine() factory
│   │   ├── base.py                 # Abstract ChatEngine interface
│   │   ├── stub.py                 # StubChatEngine (no-model fallback)
│   │   ├── context.py              # ChatContext, HistoryMessage
│   │   └── response.py             # ChatResponse dataclass
│   ├── models/
│   │   ├── __init__.py             # Re-exports User, Conversation, Message
│   │   ├── user.py
│   │   ├── conversation.py
│   │   └── message.py
│   └── schemas/
│       ├── __init__.py             # Re-exports all Pydantic schemas
│       ├── auth.py                 # LoginResponse, SignupRequest, UserProfile
│       ├── conversation.py         # ConversationOut, ConversationListItem, etc.
│       └── query.py                # QueryRequest, QueryResponse
├── alembic/
│   ├── env.py                      # Migration environment (imports all models)
│   ├── script.py.mako
│   └── versions/
│       └── 2e6c151298f6_initial.py # Initial schema
├── tests/
│   ├── conftest.py                 # TestClient fixture
│   ├── test_auth_me.py
│   └── test_health.py
├── alembic.ini
├── requirements.txt                # Pinned dependencies
├── Dockerfile
├── .env.example
└── README.md
```

---

## API endpoints

### Auth

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/api/auth/login` | Public | Login with email/password (form data), issue JWT cookie |
| `POST` | `/api/auth/signup` | Public | Register a new account |
| `GET` | `/api/auth/me` | Bearer or cookie | Return current user profile |
| `POST` | `/api/auth/logout` | Cookie | Clear the auth cookie |
| `GET` | `/api/auth/oauth/github/login` | Public | Start GitHub OAuth |
| `GET` | `/api/auth/oauth/github/callback` | Public | Complete GitHub OAuth |
| `GET` | `/api/auth/oauth/google/login` | Public | Start Google OAuth |
| `GET` | `/api/auth/oauth/google/callback` | Public | Complete Google OAuth |

### Chat

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/api/query` | Bearer | Send a question, get a complete answer |
| `POST` | `/api/stream` | Bearer | Send a question, receive SSE token stream |
| `WS` | `/api/ws/chat` | Cookie | WebSocket streaming chat |

### Conversations

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/api/conversations` | Bearer | List all conversations for current user |
| `GET` | `/api/conversations/{id}` | Bearer | Get conversation with messages |
| `PATCH` | `/api/conversations/{id}` | Bearer | Update conversation (e.g. title) |
| `DELETE` | `/api/conversations/{id}` | Bearer | Delete conversation and messages |

### Documents

All scoped to the caller's organization (other organizations' documents return 404).

| Method | Path | Auth | Description |
|---|---|---|---|
| `POST` | `/api/documents` | Bearer | Upload a PDF or EU-legislation XHTML (multipart `file`, optional `title`, `doc_type`, `company`, `period`, `source_url`). **202** queued, **200** if the same file already exists, 413/415 on size/type |
| `GET` | `/api/documents` | Bearer | List documents with ingestion status |
| `GET` | `/api/documents/{id}` | Bearer | Status, attempts, last error and stage, versions |
| `GET` | `/api/documents/{id}/chunks` | Bearer | Inspect chunks (`limit`, `offset`) |
| `POST` | `/api/documents/{id}/retry` | Bearer | Replay a failed document (409 if not failed) |
| `DELETE` | `/api/documents/{id}` | Bearer | Delete document, file, parse and chunks |

### System

| Method | Path | Auth | Description |
|---|---|---|---|
| `GET` | `/api/health` | Public | Health check (status, version, uptime) |
| `GET` | `/scalar` | Public | Interactive API documentation |

---

## Database schema

```
organizations                       tenant boundary
├── id, name, created_at

users
├── id, email (unique), full_name, password_hash, role
├── organization_id  FK → organizations.id   (personal org created at signup)
└── provider, provider_account_id, avatar_url (OAuth)

conversations
├── id, title, created_at, updated_at
├── user_id   FK → users.id  ON DELETE CASCADE
└── status    'empty' | 'active'
    UNIQUE (user_id) WHERE status = 'empty'   -- at most one empty chat per user

messages
├── id, role, content, created_at
├── conversation_id  FK → conversations.id  ON DELETE CASCADE
└── mode, sources JSONB, confidence          -- assistant metadata; citations survive reloads
```

```
documents                           one upload per organization, and its ingestion job
├── organization_id, uploaded_by, title, doc_type, company, period, source_url
├── filename, source_format ('pdf' | 'eurlex_xhtml'), size_bytes, content_hash
│   UNIQUE (organization_id, content_hash)    -- same file = same document
├── status ('pending' | 'processing' | 'ready' | 'failed'), attempts,
│   next_attempt_at, locked_at, locked_by, last_error, error_stage
└── page_count, chunk_count, parser_version, chunker_version, embedding_model

document_files     document_id PK, data BYTEA          -- raw bytes, never loaded by listings
document_parses    document_id, parser_version, content JSONB, seconds
                   UNIQUE (document_id, parser_version) -- parse once per parser version

chunks
├── document_id, organization_id (denormalized tenant filter), ordinal, kind
├── content, section_path, locator ('Article 19(1)–(3)', 'Risk management, p. 152')
├── page_start, page_end (null for sources without pages)
├── parser_version, chunker_version, embedding_model
├── embedding vector(384)   HNSW, cosine
└── tsv tsvector            generated from section_path + content, GIN
```

Schema is owned by Alembic: the app never calls `create_all`.

---

## Ingestion pipeline

```
upload ──► documents (pending) ──► worker claims (FOR UPDATE SKIP LOCKED, lease)
                                      │
                    ┌─────────────────┴──────────────────┐
           EU legislation XHTML                     digital PDF
           (markup: art_N, NNN.NNN, rct_N)          (Docling + PDF bookmarks)
                    └─────────────────┬──────────────────┘
                          ParsedDocument (stored as JSON, per parser version)
                                      │
                          chunk by structure  ──►  embed (fastembed, local)
                                      │
                    one transaction: replace chunks, mark ready
```

- **Routing by source.** Legislation is parsed from the official XHTML, where articles, paragraphs and recitals are marked up; PDFs go through Docling, with the heading hierarchy taken from the PDF's bookmarks. See [docs/decisions/0001-ingestion-parsing.md](../docs/decisions/0001-ingestion-parsing.md) for the measurements behind this.
- **Parse once.** The parse is stored per parser version; retries and re-indexes reuse it.
- **Chunking.** Articles split at numbered paragraphs (locator `Article 19(1)–(3)`); recitals grouped; report sections packed under their headings; every table its own chunk with its caption, split by rows (header repeated) only when larger than the embedding window.
- **Embedding input** is `document title > heading path` followed by the passage, so chunks carry their context.
- **Reliability.** Transient errors retry with exponential backoff (30 s, 2 min, 8 min; `INGESTION_MAX_ATTEMPTS`); permanent errors (corrupt or scanned PDF, not an act) fail at once. Failures keep `last_error` and `error_stage`; `POST /documents/{id}/retry` replays them. A worker that dies loses its lease after `INGESTION_LEASE_SECONDS` and another worker picks the document up. Every write checks the lease, and chunks are replaced in one transaction, so reprocessing never duplicates.

Run a worker locally:

```bash
pip install --extra-index-url https://download.pytorch.org/whl/cpu -r requirements-worker.txt
python -m app.worker
```

### Corpus

[`corpus/manifest.json`](corpus/manifest.json) lists the public documents (PSD2 and DORA as XHTML, ING Group Annual Report 2025 as PDF) with source URLs and SHA-256 checksums. Files are downloaded, not committed:

```bash
python -m app.cli.corpus fetch                                   # download + verify
python -m app.cli.corpus ingest --email you@example.com          # queue for your organization
```

---

## ChatEngine abstraction

The API layer never calls a model directly. All inference goes through the `ChatEngine` interface:

```python
class ChatEngine(ABC):
    async def stream(self, query, context) -> AsyncIterator[TokenEvent | FinalEvent]: ...
    async def answer(self, query, context) -> ChatResponse:  # drains stream()
```

`stream()` yields `TokenEvent`s and then exactly one `FinalEvent` carrying the complete `ChatResponse`. The engine is a shared singleton, so it must be **stateless per request**: results travel in the event stream, never on `self` (an earlier `last_response()` design leaked sources between concurrent requests).

**`ChatContext`** carries user ID, organization ID (the retrieval tenant filter), conversation ID, prior turns (excluding the current question), and parameters (model, temperature, top_k).

**`ChatResponse`** carries content, structured `Source` citations (`document_id`, `title`, `chunk_id`, `page`, `section`, `snippet`, `score`, `url`), mode (`chat` | `rag` | `refusal` | `stub`), confidence, and model.

### Streaming wire format

SSE (`POST /api/stream`): `event: token` `{"text": ...}` (JSON-encoded so newlines can't break framing) … then `event: sources` `[Source]` and `event: done` `{conversation_id, mode, confidence, sources}`, or `event: error`. WebSocket messages use the same names as `type`.

The default `StubChatEngine` returns a message explaining that no LLM pipeline is connected. To plug in a real backend:

1. Create a new class (e.g. `OllamaEngine`) that extends `ChatEngine`
2. Update the factory in `app/engine/__init__.py` to return your implementation

---

## Environment variables

| Variable | Default | Description |
|---|---|---|
| `ENV` | `development` | Runtime mode (`development` or `production`) |
| `SECRET_KEY` | `dev-secret-change-later` | JWT signing secret. **Required in production** (≥ 32 chars, not a placeholder); the app refuses to start otherwise. |
| `DATABASE_URL` | `postgresql+asyncpg://privia:privia@localhost:5433/privia` | Async SQLAlchemy URL |
| `FRONTEND_URL` | `http://localhost:3000` | Frontend URL used after backend OAuth callback |
| `ALLOWED_ORIGINS` | `http://localhost:3000` | CORS allowed origins (comma-separated) |
| `API_HOST` | `0.0.0.0` | Uvicorn bind address |
| `API_PORT` | `8000` | Uvicorn bind port |
| `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET` | unset | Optional GitHub OAuth app credentials |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | unset | Optional Google OAuth client credentials |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | fastembed model; must produce 384-dim vectors |
| `MODEL_CACHE_DIR` | `.cache/models` | Where the embedding model is cached (`/app/models/fastembed` in images) |
| `DOCLING_ARTIFACTS_PATH` | unset | Pre-downloaded Docling models (set in the worker image); unset downloads on first use |
| `MAX_UPLOAD_MB` | `50` | Upload size limit |
| `INGESTION_MAX_ATTEMPTS` | `3` | Attempts before a document is marked failed |
| `INGESTION_LEASE_SECONDS` | `600` | How long a worker may hold a document before another may reclaim it |
| `INGESTION_POLL_SECONDS` | `1.0` | Worker poll interval when the queue is empty |

OAuth callback URLs are backend URLs:

```text
http://localhost:8000/api/auth/oauth/github/callback
http://localhost:8000/api/auth/oauth/google/callback
```

Copy `.env.example` to `.env` and adjust for your deployment.

---

## Getting started

### Prerequisites

- Python 3.12+
- Docker (for PostgreSQL + pgvector)

### Development

```bash
# Start Postgres (from the repo root; host port 5433, also creates privia_test)
docker compose up -d db

# Install dependencies
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Copy environment config
cp .env.example .env

# Run migrations
alembic upgrade head

# Start the dev server
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

The API is available at [http://localhost:8000](http://localhost:8000). Interactive docs at [http://localhost:8000/scalar](http://localhost:8000/scalar).

### Tests

```bash
pytest -v
```

Tests run against the `privia_test` database (override with `TEST_DATABASE_URL`); the schema is rebuilt from the Alembic migrations on every run. CI runs the same suite against a pgvector service container (`.github/workflows/backend.yml`).

### Docker

Whole backend stack (Postgres + API on http://localhost:8000), from the repo root:

```bash
docker compose up -d --build
```

Standalone image:

```bash
docker build -t privia-backend .

docker run -p 8000:8000 \
  -e SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  -e ALLOWED_ORIGINS=https://privia.app \
  -e DATABASE_URL=postgresql+asyncpg://user:pass@host:5432/privia \
  privia-backend
```

The container runs Alembic migrations on startup, then starts Uvicorn as a non-root user.

`DATABASE_URL` is required when `ENV=production` (the image default); without it the app stops at startup with a clear error rather than falling back to localhost. `postgres://` and `postgresql://` URLs from hosting providers are converted to the asyncpg driver automatically (including `sslmode` → `ssl`), and SQLite URLs are rejected. The database needs the `vector` extension available (most managed Postgres offerings support pgvector).

---

## Architecture decisions

| Decision | Rationale |
|---|---|
| **Postgres + pgvector, one database** | App data, full-text search and vectors in one transactional store: tenant filters, joins and hybrid search without syncing a separate vector DB. |
| **Async end to end** | Model calls are slow I/O; a sync handler would block the event loop during generation. |
| **Organizations from day one** | Every retrieval query will filter by `organization_id`; adding tenancy later means migrating every document row. |
| **ChatEngine interface** | Decouples the API from any specific model/provider. Swap implementations without touching routes. |
| **StubChatEngine as default** | Communicates system readiness, not a fake answer. |
| **Stateless engine, results in the stream** | One engine instance serves all requests; per-request state on `self` is a race. |
| **PBKDF2 password hashing** | Standard library (`hashlib`), no external dependency. 100k iterations with random salt. |
| **JWT in Authorization header** | Stateless auth. Token also read from `auth-token` cookie for WebSocket compatibility. |
| **Alembic for migrations** | Versioned, repeatable schema; the test suite builds its schema from the migrations, so they are tested on every run. |
| **Pydantic schemas separated from models** | SQLAlchemy models define storage; Pydantic schemas define the API contract. They evolve independently. |
| **Route groups** | Auth, chat, conversations, health, and docs each get their own router module for isolation. |

---

## Dependencies (key)

| Package | Version | Purpose |
|---|---|---|
| `fastapi` | 0.115.0 | ASGI framework |
| `uvicorn` | 0.38.0 | ASGI server |
| `sqlalchemy` | 2.0.35 | ORM |
| `alembic` | 1.16.1 | Schema migrations |
| `pydantic` | 2.12.3 | Data validation |
| `pydantic-settings` | 2.5.2 | Environment config |
| `python-jose` | 3.5.0 | JWT encoding/decoding |
| `httpx` | 0.27.0 | HTTP client (testing, future integrations) |
| `scalar-fastapi` | 1.0.3 | API documentation UI |

Full dependency list in `requirements.txt`.
