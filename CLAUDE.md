# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Guidance
Do not automatically agree.  Question assumptions and point out weaknesses in logic or inconsistences with the
  rest of the codebase.
After implementing a new feature, update CHANGELOG.md.  
After making a minor change to an existing feature,  check if the unreleased section of the changelog already 
    mentions the feature. If so, update that changelog entry.  If not, write a new entry in the changelog.
When making a change, write a unit test that fails without the change, verify that the unit test fails, 
    make the change and then verity that the unit test now passes.  Notify the user if it is not reasonable 
    to write the unit test. 
User interfaces should be visually appealing and maintain consistency with each other.

## Development Commands

### Installation
```bash
# Development installation (pip)
pip install -e .[dev]

# Development installation (uv — uses committed uv.lock for reproducible deps)
uv sync --extra dev
# Then: uv run pytest  …  or activate .venv and use pytest / writing-assistant as usual

# After editing pyproject.toml dependencies: uv lock  (then commit uv.lock)

# CI deliberately does NOT use the lock: it installs with pip and resolves
# fresh, so it sees what `pip install talkpipe-writing-assistant` resolves and
# breaks when a user's install would. Do not "fix" CI by switching it to
# `uv sync`. The lock is a development convenience, not a security control —
# fix a vulnerable dependency by raising its floor in pyproject.toml, and
# re-run `uv lock` after any dependency change so `uv lock --check` stays
# green in CI.

# Production installation
pip install talkpipe-writing-assistant
```

### Running the Application

**Multi-User Mode (Default):**
```bash
# Using the CLI command
writing-assistant

# Or directly with Python
python -m writing_assistant.app.server

# Development with auto-reload
WRITING_ASSISTANT_RELOAD=true writing-assistant

# Initialize database manually (optional, done automatically on startup)
writing-assistant --init-db

# Startup behaviour: opens the browser once the server accepts connections
# (--no-browser to skip); if the assistant is already running on the port
# (checked via GET /health), just opens the browser at it and exits; if
# some other program holds 8001 and no --port/WRITING_ASSISTANT_PORT was
# given, the next free port in 8002-8021 is used and announced.
writing-assistant --no-browser

# Single local user, no login page: own database (writing_assistant_no_login.db,
# or --db-path; WRITING_ASSISTANT_DB_PATH ignored), loopback hosts only.
# main.enable_no_login() overrides current_active_user for every route.
writing-assistant --no-login
```

**Terminal interface:** `writing-assistant-tui` (or `python -m
writing_assistant.tui`) is a Textual client of the running server's REST
API with the same features as the web UI. `--server <url>` /
`WRITING_ASSISTANT_TUI_SERVER` pick the server; `--standalone` instead
starts the server in-process (`EmbeddedServer` in `app/server.py`: uvicorn
in a daemon thread, localhost only, port 8001 / `--port` /
`WRITING_ASSISTANT_PORT`, log in `tui_server.log`) and stops it on exit.
The session token lives in `~/.writing_assistant/tui_session.json`
(`WRITING_ASSISTANT_TUI_HOME`).

**Important:** The application now uses FastAPI Users for multi-user authentication. Users must register and login to use the application.

### Testing
```bash
# Run all tests
pytest

# Run tests with coverage
pytest --cov=src --cov-report=html

# Run specific test file
pytest tests/test_api.py
```

**Note:** Tests now use FastAPI Users authentication with test user fixtures. See the test fixtures in `tests/conftest.py` for details on test user setup.

### Code Quality

CI fails on any finding from ruff (lint + format) or mypy — there is no
advisory mode. Run them before pushing:

```bash
ruff check .           # lint; fix most findings with: ruff check --fix .
ruff format --check .  # formatting; apply with: ruff format .
mypy                   # static types over src/ (config in pyproject.toml)

# Security scanning (CI runs these in the security-scan job)
bandit -r src/
# safety is not in the dev extra (it caps filelock below talkpipe-vault's
# floor): install it in a venv of its own and feed it this one's packages,
# as the security-scan job does.
```

`pre-commit install` (opt-in, per clone) runs the ruff/mypy checks on every
commit; `pre-commit run --all-files` reproduces the CI gate locally.

### Container Commands (Podman primary; Docker compatible)
```bash
# Build and run production container
podman-compose up writing-assistant

# Run development container with live reload
podman-compose --profile dev up writing-assistant-dev

# Build container manually (pass the real version; see CONTAINER_DEPLOYMENT.md)
podman build --build-arg APP_VERSION="$(python3 -m setuptools_scm)" -t writing-assistant .
```
`docker` / `docker-compose` accept the same arguments.

## Architecture Overview

This is a FastAPI-based writing assistant application that helps users create structured documents with AI-generated content. The application uses the TalkPipe framework for AI text generation, FastAPI Users for multi-user authentication, and SQLAlchemy for database management. It follows modern Python packaging standards.

### Multi-User Authentication

The application uses **FastAPI Users** (v13+) for complete user management:

**Authentication Features:**
- User registration with email and password
- JWT-based authentication (Bearer tokens)
- Password reset functionality
- Email verification support
- User profile management

**API Endpoints:**
- `POST /auth/register` - Register a new user
- `POST /auth/jwt/login` - Login and get JWT token
- `POST /auth/jwt/logout` - Logout (invalidate token)
- `POST /auth/forgot-password` - Request password reset
- `POST /auth/reset-password` - Reset password with token
- `GET /health` - Unauthenticated `{"app": "talkpipe-writing-assistant", "version": …}`; how a second launch recognises a running instance
- `POST /reference/index`, `GET /reference/status` - Index a reference library folder / report on it (403 unless reference libraries are available: no-login mode, or `TALKPIPE_DOCUMENT_ROOTS` set and the path inside it)
- `GET /auth/check` - Who the token belongs to (`email`, `user_id`); both UIs use it after login
- `POST /user/change-password` - Change the logged-in user's password (verifies the current password first; used by Settings → Account in the web UI and File → Account in the TUI)
- `POST /user/change-email` - Change the logged-in user's email address (same rule; the token stays valid, `is_verified` resets)
- `GET`/`PATCH`/`DELETE /users/{id}` - Superuser-only user management (see ADMIN_GUIDE.md). The fastapi-users `/users/me` routes are deliberately **not** mounted: `PATCH /users/me` would let a bearer token alone set a password or email

**Database:**
- SQLite database stored in `~/.writing_assistant/writing_assistant.db`
- User accounts with hashed passwords (bcrypt)
- Documents scoped to individual users
- Document snapshots for version history

**Security:**
- JWT tokens with 7-day expiration
- Passwords hashed with bcrypt
- All document endpoints require authentication
- Users can only access their own documents
- Secret key configurable via `WRITING_ASSISTANT_SECRET` environment variable

**Usage Example:**
```bash
# 1. Start the server
writing-assistant

# 2. Register a new user (using curl)
curl -X POST http://localhost:8001/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email": "user@example.com", "password": "securepassword"}'

# 3. Login to get JWT token
curl -X POST http://localhost:8001/auth/jwt/login \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=user@example.com&password=securepassword"

# 4. Use the token in subsequent requests
curl -X GET http://localhost:8001/documents/list \
  -H "Authorization: Bearer YOUR_JWT_TOKEN"
```

### Package Structure

```
src/writing_assistant/
├── __init__.py          # Package initialization and version
├── core/                # Core business logic
│   ├── __init__.py
│   ├── callbacks.py     # AI text generation functionality
│   ├── definitions.py   # Data models (Metadata)
│   └── references.py    # Reference library: indexing, lookup, the findReferences/formatReferences segments
├── app/                 # Web application
│   ├── __init__.py
│   ├── main.py          # FastAPI application and API endpoints
│   ├── server.py        # Application entry point (port choice, browser open)
│   ├── models.py        # SQLAlchemy database models (User, Document, DocumentSnapshot)
│   ├── schemas.py       # Pydantic schemas for API validation
│   ├── database.py      # Database configuration and session management
│   ├── auth.py          # FastAPI Users authentication setup
│   ├── static/          # CSS and JavaScript assets
│   └── templates/       # Jinja2 HTML templates
└── tui/                 # Terminal interface (Textual) — a client of the REST API above
    ├── app.py           # Screens (login, editor), dialogs, bindings, `main()`
    ├── app.tcss         # Textual CSS
    ├── client.py        # httpx AsyncClient wrapper: auth, documents, snapshots, generation
    ├── sections.py      # Blank-line section parsing and suggestion tracking (mirrors script.js)
    └── session.py       # Persisted server URL / token / last document
```

The TUI never touches the database or TalkPipe directly — every action goes
through the HTTP API, so it can run on another machine and shares documents
with the web UI. Keep it that way; a TUI feature that needs server logic gets
an endpoint, not an import of `app.main`. Its tests (`tests/test_tui_*.py`)
drive the real FastAPI app in-process via `httpx.ASGITransport` and Textual's
`Pilot`. Labels are plain text on purpose (emoji width is unreliable in
terminals), and editor bindings are `priority=True` because `TextArea` claims
F6/F7/Ctrl+U itself.

### Core Components

**src/writing_assistant/app/main.py**: Contains the main FastAPI application with:
- FastAPI Users authentication routers (register, login, password reset, etc.)
- REST API endpoints for CRUD operations on documents
- Document persistence using SQLAlchemy database
- User-scoped document access with authentication required

**src/writing_assistant/app/models.py**: SQLAlchemy database models:
- `User` model: Extends FastAPI Users base with email, hashed password, and timestamps
- `Document` model: Stores document content (JSON) with user foreign key
- `DocumentSnapshot` model: Version history for documents
- `DocumentSource` model: The original `.docx` bytes of a document imported from Word, one per document, deleted with it. `POST /documents/import-docx` creates the pair; `/documents/load/{filename}` reports its name as `word_source`; `/documents/save-as` takes `copy_source_from` so the copy keeps it. `GET /documents/export-docx/{filename}` returns that file with the saved text written back as tracked changes (`w:ins`/`w:del`, author "Writing Assistant"). Extraction, upload checks and the revision writer live in `core/docx_roundtrip.py` (no FastAPI or database imports); python-docx has no tracked-changes API, so the writer edits the XML directly
- `WritingTemplate` model: Per-user quick-access templates (named writing settings, JSON), unique per (user, name); served by `/templates/list`, `/templates/save`, `/templates/delete/{id}`

**src/writing_assistant/app/database.py**: Database configuration:
- Async SQLAlchemy engine and session management
- Database URL configuration (SQLite in `~/.writing_assistant/`)
- Session and user database dependencies

**src/writing_assistant/app/auth.py**: Authentication setup:
- `UserManager` class for user lifecycle events
- JWT authentication backend with Bearer transport
- `current_active_user` dependency for protected endpoints

**src/writing_assistant/app/schemas.py**: Pydantic schemas:
- User schemas (UserRead, UserCreate, UserUpdate)
- Document schemas (DocumentCreate, DocumentRead, DocumentList)
- Snapshot schemas (SnapshotCreate, SnapshotRead)

**src/writing_assistant/core/callbacks.py**: AI text generation functionality:
- Uses TalkPipe framework for LLM integration
- `suggest_paragraph` (`suggestParagraph` segment, category "model") asks for one suggestion per item: `mode`, the writing settings as plain parameters with `Metadata`'s defaults, `source`/`model` (`ConfiguredBy` the default model), and the field / set_as protocol; with `field` set it also reads `title`, `previous`, `next` and `references` from the item when they are there
- `new_paragraph()` is the editor's call of that segment, one at a time under a lock; tests replace it by name, so keep its signature
- Source and model are user-configurable (openai, anthropic, or ollama)
- Thread-safe generation with locking mechanism

**src/writing_assistant/core/references.py**: The reference library (a
folder of the writer's documents, a talkpipe-vault folder-mode vault):
- `find_references` (`findReferences` segment; `folder` is one folder or a list searched together, unusable ones named in the note): paragraph item in, `References` (prompt block, sources, note) set on it; `lookup="agent"` runs the vault's `vaultAgentSearch` and falls back to `vaultSearch` (`lookup="search"`) when the agent cannot run
- `format_references` (`formatReferences` segment): search hits → `References`
- Both segments declare their category, item types and (for `findReferences`) a check of the library folder and the settings that fill in the agent's model: `@declare_category`, `@declare_io`, `@declare_check`, `ConfiguredBy`. `REFERENCES` describes the `References` dataclass by hand, since talkpipe cannot read a dataclass. Keep these in step with the code; `TALKPIPE_CHECK_SIGNATURES=1 pytest` fails when a segment emits something other than it declares
- `start_indexing` / `library_status`: background `indexFolder` and its state
- A lookup never raises for a library problem: it returns a note, and `/generate-text` still generates. `REFERENCE_LOOKUPS` (`off`, `search`, `agent`) is the list both UIs choose from; `REFERENCE_MODES` excludes proofread
- The path fence is in `app/main.py` (`_reference_folder`): the vault's `access_control.confine` over `TALKPIPE_DOCUMENT_ROOTS`; multi-user servers without roots offer no library. The setting is document metadata (`reference_lookup`, and `reference_folder`: one folder per line, split by `split_folders`; `/reference/index` and `/reference/status` take one folder per call), deliberately not a user default or a template field
- Tests use the offline hashing embedder and `library` / `indexed_library` fixtures in `tests/conftest.py`; the agent is stubbed

**src/writing_assistant/core/definitions.py**: Data models:
- `Metadata` class defining writing style, audience, tone, and generation parameters

**src/writing_assistant/tui/**: Terminal interface — `WritingAssistantApp`
(login → editor screens), `WritingAssistantClient` (REST), section model.

**src/writing_assistant/app/server.py**: Application entry point:
- Configurable host, port, and reload settings via environment variables
- Database initialization on startup
- Main function for CLI command

### Key Features

- **Multi-User Authentication**: FastAPI Users with JWT-based authentication
- **User-Scoped Documents**: Each user can only access their own documents
- **Database Persistence**: SQLite database with SQLAlchemy ORM
- **Async Text Generation**: AI-powered paragraph generation using TalkPipe
- **Context-Aware Generation**: Takes into account previous/next paragraphs, document title, and metadata
- **Document Snapshots**: Version history with automatic cleanup (keep 10 most recent)
- **Web Interface**: HTML templates with JavaScript for dynamic interaction
- **Terminal Interface**: Textual TUI (`writing-assistant-tui`) with the same features, over the REST API
- **Pip Installable**: Proper Python package with console scripts
- **Docker Support**: Multi-stage builds for development and production
- **CI/CD**: GitHub Actions pipeline with testing, security scanning, and container builds

### Configuration

Environment variables:
- `WRITING_ASSISTANT_HOST`: Server host (default: localhost)
- `WRITING_ASSISTANT_PORT`: Server port (default: 8001)
- `WRITING_ASSISTANT_RELOAD`: Enable auto-reload (default: false)
- `WRITING_ASSISTANT_SECRET`: Secret key for JWT tokens (default: insecure value, **must set in production**)

The LLM provider is not fixed: AI Settings offers `openai`, `anthropic` and
`ollama` (plus "Server default", TalkPipe's `default_model_source`), with
per-account API key / Server URL fields mapped onto each SDK's variables in
`core/ai_connection.py` (`SOURCE_CONNECTION_ENV_VARS`). Do not write docs or
UI text that assume Ollama; the user-facing reference is "LLM providers" in
README.md.

### Dependencies

The application depends on:
- **TalkPipe** (>=1.0.0b2): AI pipeline functionality (ships `py.typed`; mypy checks its real types)
- **TalkPipe Vault** (>=1.3.0): folder indexing and search for the reference library; brings talkpipe-agents (no `py.typed`; listed in the mypy overrides)
- **FastAPI[standard]** (>=0.104.1): Web framework
- **FastAPI-Users[sqlalchemy]** (>=13.0.0): User authentication and management
- **SQLAlchemy[asyncio]** (>=2.0.0): ORM and database toolkit
- **Aiosqlite** (>=0.19.0): Async SQLite driver
- **Alembic** (>=1.12.0): Database migrations
- **Uvicorn** (>=0.24.0): ASGI server
- **Jinja2** (>=3.1.2): Template engine
- **Python-multipart** (>=0.0.6): Form data handling
- **Pydantic** (>=2.0.0): Data validation

### Text Generation Pipeline

Text generation uses a sophisticated prompt template that includes:
- Document metadata (style, audience, tone, context)
- Current paragraph content and main point
- Previous and next paragraph context for coherence
- Word limits and special generation directives

The generation is queued per section to prevent overwhelming the AI service while maintaining responsiveness.

### Testing

The project includes comprehensive tests:
- **Unit tests**: Core functionality testing
- **API tests**: FastAPI endpoint testing with TestClient
- **Integration tests**: End-to-end document workflows
- **Coverage reporting**: HTML and XML coverage reports
- **Fixtures**: Reusable test data and client setup
