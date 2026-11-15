"""Main FastAPI application with multi-user support."""

import json
import logging
import os
import re
import secrets
import threading
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi_users import InvalidPasswordException
from fastapi_users.exceptions import UserAlreadyExists
from fastapi_users.password import PasswordHelper
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from talkpipe.util.config import reset_config as reset_talkpipe_config
from talkpipe_vault.apps import access_control

from .. import DIST_NAME, __version__
from ..core import ai_connection, docx_roundtrip
from ..core import callbacks as cb
from ..core import references as refs
from ..core.definitions import Metadata
from .auth import (
    UserManager,
    auth_backend,
    current_active_user,
    fastapi_users,
    get_user_manager,
)
from .database import create_db_and_tables, get_async_session, get_session_maker
from .models import (
    Document,
    DocumentSnapshot,
    DocumentSource,
    User,
    WritingTemplate,
    iso_utc,
    utcnow,
)
from .schemas import (
    EmailChange,
    PasswordChange,
    TemplateSave,
    UserCreate,
    UserRead,
    UserUpdate,
)

# Lock to prevent race conditions when setting environment variables
_env_var_lock = threading.Lock()

# Configure logging
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize the database on application startup."""
    await create_db_and_tables()
    if NO_LOGIN:
        async with get_session_maker()() as session:
            await ensure_no_login_user(session)
    yield


app = FastAPI(
    title="Writing Assistant - Multi-User", version=__version__, lifespan=lifespan
)

# Get the directory where this module is located
app_dir = Path(__file__).parent


class NoCacheStaticFiles(StaticFiles):
    """Static files handler that disables caching."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
        return response


app.mount(
    "/static", NoCacheStaticFiles(directory=str(app_dir / "static")), name="static"
)
templates = Jinja2Templates(directory=str(app_dir / "templates"))


def _allow_custom_env_vars_default() -> bool:
    """Read the ALLOW_CUSTOM_ENV_VARS environment variable (default: allowed)."""
    return os.getenv("ALLOW_CUSTOM_ENV_VARS", "true").strip().lower() not in (
        "false",
        "0",
        "no",
    )


# Flag to control whether custom environment variables from UI are allowed.
# Configurable via the ALLOW_CUSTOM_ENV_VARS environment variable or the
# --disable-custom-env-vars CLI flag (the flag wins when passed).
ALLOW_CUSTOM_ENV_VARS = _allow_custom_env_vars_default()

# No-login mode (``writing-assistant --no-login``): every request acts as one
# local user, so nobody registers or logs in. Only for a server that other
# machines cannot reach — server.main refuses any non-loopback host — and
# with a database of its own, so the passwordless user never lands in a
# multi-user database. Switched on with enable_no_login().
NO_LOGIN = False

# example.com is reserved (RFC 2606) and, unlike "localhost", passes the
# EmailStr validation of the UserRead schema.
NO_LOGIN_EMAIL = "local-user@example.com"


async def ensure_no_login_user(session: AsyncSession) -> User:
    """The no-login user, created on first use.

    Its password is random and never shown: the account is reached only
    through no-login mode, so opening the same database without
    ``--no-login`` does not give anyone a way in.
    """
    result = await session.execute(select(User).where(User.email == NO_LOGIN_EMAIL))
    user = result.scalar_one_or_none()
    if user is None:
        user = User(
            id=uuid.uuid4(),
            email=NO_LOGIN_EMAIL,
            hashed_password=PasswordHelper().hash(secrets.token_urlsafe(32)),
            is_active=True,
            is_superuser=False,
            is_verified=True,
        )
        session.add(user)
        await session.commit()
    return user


async def _no_login_user(db: AsyncSession = Depends(get_async_session)) -> User:
    """Stands in for ``current_active_user`` in no-login mode."""
    return await ensure_no_login_user(db)


def enable_no_login() -> None:
    """Serve every request as the single local user, without a token."""
    global NO_LOGIN
    NO_LOGIN = True
    app.dependency_overrides[current_active_user] = _no_login_user


def reference_library_unavailable() -> str:
    """Why this server offers no reference library, or "" when it does.

    A reference library is a folder on the *server*, read on the user's
    behalf. With accounts, that would let any registered user have any
    folder the server can read indexed and quoted back, so the feature is
    off until the operator names the folders that may be used
    (TALKPIPE_DOCUMENT_ROOTS, the vault's own fence). In no-login mode the
    one local user already has the machine's files.
    """
    if NO_LOGIN or access_control.document_roots():
        return ""
    return (
        "Reference libraries are turned off on this server. Its administrator "
        "can allow them by setting TALKPIPE_DOCUMENT_ROOTS to the folders "
        "that may be used."
    )


def _reference_folder(path: str) -> tuple[str, str]:
    """The folder a reference-library path names, and why it may not be used.

    Returns (resolved folder, "") or ("", reason). The path is resolved and
    confined to the server's document roots when any are configured.
    """
    reason = reference_library_unavailable()
    if reason:
        return "", reason
    if not path.strip():
        return "", "No reference library folder is set."
    confined = access_control.confine(
        os.path.expanduser(path.strip()), access_control.document_roots()
    )
    if confined is None:
        return "", (
            "That folder is outside the folders this server allows for "
            "reference libraries."
        )
    return str(confined), ""


def _require_reference_folder(path: str) -> str:
    folder, reason = _reference_folder(path)
    if reason:
        raise HTTPException(status_code=403, detail=reason)
    return folder


def _request_env_vars(
    environment_variables: str, source: str, server_url: str, api_key: str
) -> dict[str, Any]:
    """Environment overrides a request is allowed to apply.

    Both the free-form environment variables and the dedicated connection
    fields (Server URL / API Key, interpreted per AI source) let a user
    redirect where the server connects, so they share the
    ALLOW_CUSTOM_ENV_VARS trust switch. The dedicated fields map to the
    variables the selected source's client reads (see
    ai_connection.SOURCE_CONNECTION_ENV_VARS) so users don't have to know
    the variable names; they win over hand-entered variables of the same
    name.
    """
    env_vars: dict[str, Any] = {}
    if not ALLOW_CUSTOM_ENV_VARS:
        if (
            environment_variables not in ("", "{}")
            or server_url.strip()
            or api_key.strip()
        ):
            logger.info("Custom environment variables disabled by server configuration")
        return env_vars
    if environment_variables:
        try:
            env_vars = json.loads(environment_variables)
            # Log the names only - values may contain API keys.
            logger.debug(
                "Applying custom environment variables: %s",
                sorted(env_vars.keys()),
            )
        except json.JSONDecodeError:
            logger.warning("Could not parse environment_variables as JSON")
            env_vars = {}
    env_vars.update(ai_connection.connection_env_overrides(source, server_url, api_key))
    return env_vars


@contextmanager
def _temporary_env_vars(env_vars: dict[str, Any]) -> Iterator[None]:
    """Apply per-request environment variables, restoring them afterwards.

    Holds a lock for the duration so concurrent requests cannot see each
    other's variables. TalkPipe caches its configuration on first load, so
    the config cache is reset on entry and exit whenever variables change.
    """
    with _env_var_lock:
        original_env = {}
        for key, value in env_vars.items():
            if key in os.environ:
                original_env[key] = os.environ[key]
            os.environ[key] = str(value)
        if env_vars:
            reset_talkpipe_config()
        try:
            yield
        finally:
            for key in env_vars:
                if key in original_env:
                    os.environ[key] = original_env[key]
                else:
                    os.environ.pop(key, None)
            # Drop the per-request values from TalkPipe's config cache
            # so later requests see the server-level configuration again.
            if env_vars:
                reset_talkpipe_config()


# Include FastAPI Users authentication routers
app.include_router(
    fastapi_users.get_auth_router(auth_backend),
    prefix="/auth/jwt",
    tags=["auth"],
)

app.include_router(
    fastapi_users.get_register_router(UserRead, UserCreate),
    prefix="/auth",
    tags=["auth"],
)

app.include_router(
    fastapi_users.get_reset_password_router(),
    prefix="/auth",
    tags=["auth"],
)

app.include_router(
    fastapi_users.get_verify_router(UserRead),
    prefix="/auth",
    tags=["auth"],
)

# Only the superuser routes (GET/PATCH/DELETE /users/{id}) are mounted. The
# self-service /users/me routes fastapi-users adds to the same router are
# dropped: nothing in the web UI, the TUI or the admin tools uses them, and
# PATCH /users/me would let a bearer token alone set a new password or email.
# Self-service goes through /user/change-password and /user/change-email,
# which verify the current password first.
_users_router = fastapi_users.get_users_router(UserRead, UserUpdate)
_users_router.routes = [
    route
    for route in _users_router.routes
    if not (isinstance(route, APIRoute) and route.path == "/me")
]
app.include_router(_users_router, prefix="/users", tags=["users"])


@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request) -> HTMLResponse:
    """Homepage - main app interface."""
    empty_document = {"title": "", "sections": []}
    return templates.TemplateResponse(
        request,
        "index.html",
        {"document": empty_document},
    )


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> Response:
    """Login page (straight to the editor in no-login mode)."""
    if NO_LOGIN:
        return RedirectResponse("/")
    return templates.TemplateResponse(request, "login.html")


@app.get("/register", response_class=HTMLResponse)
async def register_page(request: Request) -> Response:
    """Registration page (straight to the editor in no-login mode)."""
    if NO_LOGIN:
        return RedirectResponse("/")
    return templates.TemplateResponse(request, "register.html")


@app.get("/health")
async def health() -> dict[str, Any]:
    """Identify this server, without authentication.

    Answers ``{"app": "<distribution name>", "version": "<version>",
    "no_login": <bool>}`` so a second ``writing-assistant`` launch (or a
    desktop launcher) can tell an instance of this application from
    anything else listening on the port, and one started with or without
    ``--no-login`` from the other, and so monitoring can confirm the server
    is up.
    """
    return {"app": DIST_NAME, "version": __version__, "no_login": NO_LOGIN}


@app.get("/favicon.ico")
async def favicon() -> FileResponse:
    """Serve favicon."""
    favicon_path = app_dir / "static" / "favicon.ico"
    return FileResponse(favicon_path, media_type="image/x-icon")


@app.get("/config")
async def get_config() -> dict[str, Any]:
    """Get server configuration."""
    return {
        "allow_custom_env_vars": ALLOW_CUSTOM_ENV_VARS,
        "multi_user_enabled": True,
        "no_login": NO_LOGIN,
        "reference_library": {
            "available": not reference_library_unavailable(),
            "reason": reference_library_unavailable(),
        },
    }


@app.get("/auth/check")
async def check_auth(user: User = Depends(current_active_user)) -> dict[str, Any]:
    """Check if user is authenticated."""
    return {
        "authenticated": True,
        "email": user.email,
        "user_id": str(user.id),
        "no_login": NO_LOGIN,
    }


def _require_current_password(
    user_manager: UserManager, user: User, current_password: str, code: str
) -> None:
    """Reject an account change unless the current password is right.

    A bearer token alone must not be enough to change the password or
    the email (the address a password reset goes to). The error body
    uses the fastapi-users ``{"code", "reason"}`` shape so both clients
    can show the reason as-is.
    """
    verified, _ = user_manager.password_helper.verify_and_update(
        current_password, user.hashed_password
    )
    if not verified:
        raise HTTPException(
            status_code=400,
            detail={"code": code, "reason": "The current password is incorrect."},
        )


@app.post("/user/change-password")
async def change_password(
    body: PasswordChange,
    request: Request,
    user: User = Depends(current_active_user),
    user_manager: UserManager = Depends(get_user_manager),
) -> dict[str, Any]:
    """Change the logged-in user's password.

    The current password must be supplied and verified first. The new
    password goes through the same validation as registration
    (``UserManager.validate_password``).
    """
    _require_current_password(
        user_manager, user, body.current_password, "CHANGE_PASSWORD_INCORRECT_CURRENT"
    )
    if body.new_password == body.current_password:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CHANGE_PASSWORD_INVALID_PASSWORD",
                "reason": "The new password must differ from the current one.",
            },
        )
    try:
        await user_manager.update(
            UserUpdate(password=body.new_password), user, safe=True, request=request
        )
    except InvalidPasswordException as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CHANGE_PASSWORD_INVALID_PASSWORD",
                "reason": exc.reason,
            },
        ) from exc
    logger.info("User %s changed their password", user.id)
    return {"status": "success", "message": "Password changed"}


@app.post("/user/change-email")
async def change_email(
    body: EmailChange,
    request: Request,
    user: User = Depends(current_active_user),
    user_manager: UserManager = Depends(get_user_manager),
) -> dict[str, Any]:
    """Change the logged-in user's email address.

    The current password must be supplied and verified first. The address
    must not belong to another account. The session token identifies the
    user by id, so it stays valid; ``is_verified`` is reset by
    fastapi-users, as on any email change.
    """
    _require_current_password(
        user_manager, user, body.current_password, "CHANGE_EMAIL_INCORRECT_CURRENT"
    )
    new_email = str(body.new_email)
    if new_email.lower() == user.email.lower():
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CHANGE_EMAIL_INVALID_EMAIL",
                "reason": "The new email address is the same as the current one.",
            },
        )
    try:
        updated = await user_manager.update(
            UserUpdate(email=new_email), user, safe=True, request=request
        )
    except UserAlreadyExists as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "CHANGE_EMAIL_ALREADY_EXISTS",
                "reason": "An account with that email address already exists.",
            },
        ) from exc
    logger.info("User %s changed their email address", user.id)
    return {"status": "success", "message": "Email changed", "email": updated.email}


@app.get("/user/preferences")
async def get_user_preferences(
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Get user preferences."""
    try:
        # Refresh user to get latest data
        await db.refresh(user)

        if user.preferences:
            return {"status": "success", "preferences": json.loads(user.preferences)}
        # Return empty preferences if none saved
        return {"status": "success", "preferences": {}}
    except Exception as e:
        logger.exception(f"Error retrieving user preferences: {e}")
        return {"status": "error", "message": "Failed to retrieve user preferences"}


@app.post("/user/preferences")
async def save_user_preferences(
    request: Request,
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Save user preferences."""
    try:
        # Get JSON data from request body
        data = await request.json()
        preferences = data.get("preferences", {})

        # Update user preferences
        user.preferences = json.dumps(preferences)
        await db.commit()

        return {"status": "success", "message": "Preferences saved"}
    except Exception as e:
        await db.rollback()
        logger.exception(f"Error saving user preferences: {e}")
        return {"status": "error", "message": "Failed to save user preferences"}


@app.post("/documents/save")
async def save_document(
    filename: str = Form(...),
    document_data: str = Form(...),
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Save or update a document for the current user."""
    try:
        # Parse document data
        data = json.loads(document_data)
        title = data.get("title", "")

        # Check if document already exists for this user
        result = await db.execute(
            select(Document).where(
                Document.user_id == user.id, Document.filename == filename
            )
        )
        existing_doc = result.scalar_one_or_none()

        if existing_doc:
            # Update existing document
            existing_doc.title = title
            existing_doc.content = document_data
            existing_doc.updated_at = utcnow()
            await db.commit()
            return {
                "status": "success",
                "filename": filename,
                "message": "Document updated",
            }
        # Create new document
        new_doc = Document(
            user_id=user.id, filename=filename, title=title, content=document_data
        )
        db.add(new_doc)
        await db.commit()
        return {
            "status": "success",
            "filename": filename,
            "message": "Document created",
        }

    except json.JSONDecodeError as e:
        logger.exception(f"Invalid JSON in save_document for {filename}: {e}")
        raise HTTPException(
            status_code=400, detail="Invalid JSON in document data"
        ) from e
    except Exception as e:
        await db.rollback()
        logger.exception(f"Error saving document {filename}: {e}")
        raise HTTPException(status_code=500, detail="Failed to save document") from e


@app.post("/documents/save-as")
async def save_document_as(
    filename: str = Form(...),
    document_data: str = Form(...),
    copy_source_from: str | None = Form(default=None),
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Save document with a new filename.

    ``copy_source_from`` names the document being saved under the new name
    (omitted when it was never saved). The copy gets that document's stored
    Word file, or none if there is none, so a later Word export never
    rewrites a file the text did not come from.
    """
    # Reuse the save_document logic
    result = await save_document(filename, document_data, user, db)
    if copy_source_from != filename:
        origin = (
            await _word_source(db, user, copy_source_from) if copy_source_from else None
        )
        target = await _word_source(db, user, filename)
        if target is not None:
            await db.delete(target)
            await db.flush()
        document = await db.scalar(
            select(Document).where(
                Document.user_id == user.id, Document.filename == filename
            )
        )
        if origin is not None and document is not None:
            db.add(
                DocumentSource(
                    document_id=document.id, name=origin.name, data=origin.data
                )
            )
        await db.commit()
    return result


async def _word_source(
    db: AsyncSession, user: User, filename: str
) -> DocumentSource | None:
    """The stored Word file of the user's document ``filename``, if any."""
    result = await db.execute(
        select(DocumentSource)
        .join(Document)
        .where(Document.user_id == user.id, Document.filename == filename)
    )
    return result.scalar_one_or_none()


@app.post("/documents/import-docx")
async def import_docx(
    file: UploadFile = File(...),
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Create a document from a Word file, one section per paragraph.

    The upload is stored unchanged beside the new document so that a Word
    export can write the edits back into it.
    """
    data = await file.read(docx_roundtrip.MAX_DOCX_BYTES + 1)
    if len(data) > docx_roundtrip.MAX_DOCX_BYTES:
        limit = docx_roundtrip.MAX_DOCX_BYTES // (1024 * 1024)
        raise HTTPException(
            status_code=413, detail=f"The file is larger than the {limit} MB limit."
        )
    try:
        text = docx_roundtrip.extract_text(data)
    except docx_roundtrip.DocxError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    source_name = Path(file.filename or "document.docx").name
    title = Path(source_name).stem
    stem = re.sub(r"[^\w .-]", "_", title).strip(" .") or "document"
    result = await db.execute(
        select(Document.filename).where(Document.user_id == user.id)
    )
    taken = set(result.scalars())
    filename = f"{stem}.json"
    number = 2
    while filename in taken:
        filename = f"{stem}-{number}.json"
        number += 1

    now = iso_utc(utcnow())
    content = {
        "title": title,
        "content": text,
        "sections": [],
        "metadata": {},
        "created_at": now,
        "updated_at": now,
    }
    try:
        document = Document(
            user_id=user.id,
            filename=filename,
            title=title,
            content=json.dumps(content),
            source=DocumentSource(name=source_name, data=data),
        )
        db.add(document)
        await db.commit()
    except Exception as e:
        await db.rollback()
        logger.exception(f"Error importing Word document {source_name}: {e}")
        raise HTTPException(
            status_code=500, detail="Failed to import the document"
        ) from e
    return {"status": "success", "filename": filename}


@app.get("/documents/download/{filename}")
async def download_document(
    filename: str,
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> Response:
    """Download a document as JSON file."""
    try:
        result = await db.execute(
            select(Document).where(
                Document.user_id == user.id, Document.filename == filename
            )
        )
        doc = result.scalar_one_or_none()

        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")

        # Return content as downloadable JSON
        return Response(
            content=doc.content,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error downloading document {filename}: {e}")
        raise HTTPException(
            status_code=500, detail="Failed to download document"
        ) from e


@app.get("/documents/export-docx/{filename}")
async def export_docx(
    filename: str,
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> Response:
    """The Word file a document was imported from, edits as tracked changes.

    Works from the saved document, so a client saves before asking.
    """
    source = await _word_source(db, user, filename)
    if source is None:
        raise HTTPException(
            status_code=404, detail="This document was not imported from a Word file."
        )
    result = await db.execute(
        select(Document.content).where(
            Document.user_id == user.id, Document.filename == filename
        )
    )
    try:
        text = json.loads(result.scalar_one()).get("content") or ""
        data = await run_in_threadpool(
            docx_roundtrip.export_tracked, source.data, str(text)
        )
    except Exception as e:
        logger.exception(f"Error exporting {filename} to Word: {e}")
        raise HTTPException(
            status_code=500, detail="Failed to write the Word document"
        ) from e
    name = f"{Path(source.name).stem} (edited).docx"
    return Response(
        content=data,
        media_type=(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ),
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )


@app.get("/documents/load/{filename}")
async def load_document_by_filename(
    filename: str,
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Load a specific document."""
    try:
        result = await db.execute(
            select(Document).where(
                Document.user_id == user.id, Document.filename == filename
            )
        )
        doc = result.scalar_one_or_none()

        if not doc:
            return {"status": "error", "message": "Document not found"}

        # Parse JSON content
        document_data = json.loads(doc.content)
        source = await _word_source(db, user, filename)

        return {
            "status": "success",
            "document": document_data,
            # Name of the Word file this document was imported from, if any.
            "word_source": source.name if source else None,
        }

    except json.JSONDecodeError as e:
        logger.exception(f"Invalid JSON in document {filename}: {e}")
        return {"status": "error", "message": "Document contains invalid data"}
    except Exception as e:
        logger.exception(f"Error loading document {filename}: {e}")
        return {"status": "error", "message": "Failed to load document"}


@app.get("/documents/list")
async def list_documents(
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """List all documents for the current user."""
    try:
        result = await db.execute(
            select(Document)
            .where(Document.user_id == user.id)
            .order_by(Document.updated_at.desc())
        )
        documents = result.scalars().all()

        files = [
            {
                "filename": doc.filename,
                "title": doc.title,
                "size": len(doc.content),
                "modified": iso_utc(doc.updated_at),
                "created": iso_utc(doc.created_at),
            }
            for doc in documents
        ]

        return {"files": files}

    except Exception as e:
        logger.exception(f"Error listing documents: {e}")
        return {"error": "Failed to list documents"}


@app.post("/generate-text")
def generate_text(
    user_text: str = Form(default=""),
    title: str = Form(default=""),
    prev_paragraph: str = Form(default=""),
    next_paragraph: str = Form(default=""),
    generation_mode: str = Form(default="ideas"),
    writing_style: str = Form(default="formal"),
    target_audience: str = Form(default=""),
    tone: str = Form(default="neutral"),
    background_context: str = Form(default=""),
    generation_directive: str = Form(default=""),
    word_limit: int | None = Form(default=None),
    source: str = Form(default=""),
    model: str = Form(default=""),
    environment_variables: str = Form(default="{}"),
    server_url: str = Form(default=""),
    api_key: str = Form(default=""),
    reference_folder: str = Form(default=""),
    reference_lookup: str = Form(default="off"),
    user: User = Depends(current_active_user),
) -> dict[str, Any]:
    """Generate text for a section - requires authentication.

    With a reference library (reference_folder: a folder, or several, one
    per line; and reference_lookup "search" or "agent") the library is
    consulted first; the response then
    lists the ``references`` the suggestion drew on and a ``reference_note``
    when the lookup did not go as asked. A library problem never fails the
    generation.

    A plain ``def``: FastAPI runs it in a worker thread, so a slow model (or
    an agent's several calls) does not stall every other request.
    """
    if reference_lookup not in refs.REFERENCE_LOOKUPS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unknown reference lookup '{reference_lookup}'. Known values: "
                f"{', '.join(refs.REFERENCE_LOOKUPS)}."
            ),
        )
    if generation_mode not in cb.GENERATION_MODES:
        # An unregistered mode used to fall back to another mode's prompt
        # silently, which hid a half-finished custom mode (README:
        # "Customizing Generation") behind plausible-looking output.
        raise HTTPException(
            status_code=400,
            detail=(
                f"Unknown generation mode '{generation_mode}'. Known modes: "
                f"{', '.join(cb.GENERATION_MODES)}. A new mode needs its prompt "
                "added to get_system_prompt() in core/callbacks.py."
            ),
        )
    try:
        env_vars = _request_env_vars(environment_variables, source, server_url, api_key)

        with _temporary_env_vars(env_vars):
            # Create metadata from request parameters
            metadata = Metadata()
            metadata.writing_style = writing_style
            metadata.target_audience = target_audience
            metadata.tone = tone
            metadata.background_context = background_context
            metadata.generation_directive = generation_directive
            metadata.word_limit = word_limit
            # Source names are lowercase (openai, anthropic, ollama);
            # normalize so "Ollama" etc. from the UI still works.
            metadata.source = source.strip().lower()
            metadata.model = model.strip()

            # Truncate context to 2000 characters
            # prev_paragraph: keep LAST 2000 characters (most recent context)
            if prev_paragraph and len(prev_paragraph) > 2000:
                prev_paragraph = prev_paragraph[-2000:]

            # next_paragraph: keep FIRST 2000 characters (upcoming context)
            if next_paragraph and len(next_paragraph) > 2000:
                next_paragraph = next_paragraph[:2000]

            references = refs.References()
            if (
                reference_lookup != "off"
                and reference_folder.strip()
                and generation_mode in refs.REFERENCE_MODES
            ):
                # One folder per line. With several, a folder that may not
                # be used is named in the note and the rest are searched.
                paths = refs.split_folders(reference_folder)
                checked = [(path, *_reference_folder(path)) for path in paths]
                folders = [folder for _, folder, reason in checked if not reason]
                # A server that offers no library says so once, not per folder.
                refused = reference_library_unavailable() or " ".join(
                    reason if len(paths) == 1 else f"{refs.folder_name(path)}: {reason}"
                    for path, _, reason in checked
                    if reason
                )
                if folders:
                    references = refs.find_references(
                        folder=folders[0] if len(paths) == 1 else folders,
                        lookup=reference_lookup,
                        chat_source=metadata.source,
                        chat_model=metadata.model,
                    ).as_function(single_in=True, single_out=True)(
                        {"text": user_text, "title": title}
                    )["references"]
                references.note = " ".join(
                    part for part in (refused, references.note) if part
                )

            # Passed only when there is some, so callers and tests that
            # replace new_paragraph see the call they always did.
            extra = {"reference_material": references.text} if references.text else {}
            generated_text = cb.new_paragraph(
                text=user_text,
                metadata=metadata,
                title=title,
                prev_paragraph=prev_paragraph,
                next_paragraph=next_paragraph,
                generation_mode=generation_mode,
                **extra,
            )

            return {
                "generated_text": generated_text,
                "references": references.sources,
                "reference_note": references.note,
            }

    except Exception as e:
        logger.exception(f"Error generating text: {e}")
        # The exception is classified (missing settings, unknown source,
        # credentials, missing model, unreachable server) and the user gets
        # a message written here from safe inputs - the request's own
        # source/model and the classification - never the exception text,
        # which may carry internal hostnames, paths or SDK internals. The
        # full detail is in the server log above.
        norm_source = source.strip().lower()
        norm_model = model.strip()
        if isinstance(e, ValueError):
            if "Model name and source must be provided" in str(e):
                # TalkPipe could not resolve a model/source: the request
                # supplied neither and the server has no default configured.
                # The library message talks about configuration files and
                # environment variables, which means nothing to a web-UI
                # user - point them at Settings instead.
                missing_source = not norm_source
                missing_model = not norm_model
                if missing_source and missing_model:
                    hint = (
                        "No AI source or model is configured. Open Settings "
                        "→ AI Settings, choose an AI Source and enter a "
                        "Model name (e.g. llama3.1:8b or gpt-4o), or ask the "
                        "server administrator to configure a server default."
                    )
                elif missing_model:
                    hint = (
                        "No model name is set. Open Settings → AI "
                        "Settings and enter a Model name (e.g. llama3.1:8b "
                        "or gpt-4o)."
                    )
                else:
                    hint = (
                        "No AI source is selected. Open Settings → AI "
                        "Settings and choose an AI Source (openai, anthropic, "
                        "or ollama)."
                    )
            elif "Unknown source" in str(e):
                hint = (
                    f"Unknown AI source '{norm_source}'. Valid sources: "
                    "openai, anthropic, ollama"
                )
            else:
                hint = (
                    "Invalid generation settings (ValueError). Details are "
                    "in the server log."
                )
            raise HTTPException(
                status_code=400, detail=f"Failed to generate text: {hint}"
            ) from e

        category = ai_connection.classify_failure(e)
        if category in ("credentials", "missing_model", "timeout", "connection"):
            # A configuration/backend problem the user can act on: describe
            # it the same way the Test Connection button would, pointing at
            # the dialog fields that were actually in play for this request.
            ui_server_url = server_url.strip() if ALLOW_CUSTOM_ENV_VARS else ""
            ui_api_key = bool(api_key.strip()) and ALLOW_CUSTOM_ENV_VARS
            reason = ai_connection.failure_reason(
                e, norm_source, norm_model, ui_server_url, ui_api_key
            )
            raise HTTPException(
                status_code=502, detail=f"Failed to generate text: {reason}"
            ) from e
        raise HTTPException(status_code=500, detail="Failed to generate text") from e


@app.post("/reference/index")
async def index_reference_library(
    path: str = Form(...),
    user: User = Depends(current_active_user),
) -> dict[str, Any]:
    """Index a reference library folder (or bring its index up to date).

    Runs in the background; poll /reference/status for progress.
    """
    folder = _require_reference_folder(path)
    if not os.path.isdir(folder):
        raise HTTPException(
            status_code=404, detail="This folder does not exist on the server."
        )
    refs.start_indexing(folder)
    return refs.library_status(folder)


@app.get("/reference/status")
async def reference_library_status(
    path: str = Query(...),
    user: User = Depends(current_active_user),
) -> dict[str, Any]:
    """Whether a reference library folder is indexed, and how far along."""
    return refs.library_status(_require_reference_folder(path))


@app.post("/ai/test-connection")
async def test_ai_connection(
    source: str = Form(default=""),
    model: str = Form(default=""),
    environment_variables: str = Form(default="{}"),
    server_url: str = Form(default=""),
    api_key: str = Form(default=""),
    user: User = Depends(current_active_user),
) -> dict[str, Any]:
    """Test whether the configured AI source/model is reachable.

    Works with any registered AI source (openai, anthropic, ollama, ...):
    runs a minimal token-capped probe through the same TalkPipe adapter the
    generation path uses (workbench-style), under the same per-request
    environment overrides as /generate-text, and reports an actionable
    reason on failure.
    """
    env_vars = _request_env_vars(environment_variables, source, server_url, api_key)
    # Tell the probe which connection values came from the dialog (and were
    # actually applied) so its failure hints can point back at the right
    # field instead of at server-side configuration.
    ui_server_url = server_url.strip() if ALLOW_CUSTOM_ENV_VARS else ""
    ui_api_key = bool(api_key.strip()) and ALLOW_CUSTOM_ENV_VARS
    with _temporary_env_vars(env_vars):
        return ai_connection.test_connection(
            source.strip().lower(),
            model.strip(),
            server_url_override=ui_server_url,
            api_key_supplied=ui_api_key,
        )


@app.post("/documents/snapshot/{filename}")
async def create_snapshot(
    filename: str,
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Create a timestamped snapshot of a document."""
    try:
        # Find the document
        result = await db.execute(
            select(Document).where(
                Document.user_id == user.id, Document.filename == filename
            )
        )
        doc = result.scalar_one_or_none()

        if not doc:
            return {"status": "error", "message": "Document not found"}

        # Name (server-local time, for humans) and stored timestamp (UTC) are
        # derived from one instant so the two can never disagree.
        now = utcnow()
        timestamp = now.replace(tzinfo=UTC).astimezone().strftime("%Y%m%d_%H%M%S")
        snapshot_name = f"{timestamp}_{filename}"

        # Create snapshot
        snapshot = DocumentSnapshot(
            document_id=doc.id,
            snapshot_name=snapshot_name,
            content=doc.content,
            created_at=now,
        )
        db.add(snapshot)

        # Clean up old snapshots - keep only 10 most recent
        snapshots_result = await db.execute(
            select(DocumentSnapshot)
            .where(DocumentSnapshot.document_id == doc.id)
            .order_by(DocumentSnapshot.created_at.desc())
        )
        all_snapshots = snapshots_result.scalars().all()

        # Delete old snapshots beyond the 10 most recent
        for old_snapshot in all_snapshots[10:]:
            await db.delete(old_snapshot)

        await db.commit()

        return {
            "status": "success",
            "message": f"Snapshot created: {snapshot_name}",
            "snapshot_filename": snapshot_name,
        }

    except Exception as e:
        await db.rollback()
        logger.exception(f"Error creating snapshot for {filename}: {e}")
        return {"status": "error", "message": "Failed to create snapshot"}


@app.get("/documents/snapshots/{filename}")
async def list_snapshots(
    filename: str,
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """List all snapshots for a specific document."""
    try:
        # Find the document
        result = await db.execute(
            select(Document).where(
                Document.user_id == user.id, Document.filename == filename
            )
        )
        doc = result.scalar_one_or_none()

        if not doc:
            return {"status": "error", "message": "Document not found"}

        # Get snapshots
        snapshots_result = await db.execute(
            select(DocumentSnapshot)
            .where(DocumentSnapshot.document_id == doc.id)
            .order_by(DocumentSnapshot.created_at.desc())
        )
        snapshots = snapshots_result.scalars().all()

        snapshot_list = [
            {
                "filename": snap.snapshot_name,
                "size": len(snap.content),
                "modified": iso_utc(snap.created_at),
            }
            for snap in snapshots
        ]

        return {"status": "success", "snapshots": snapshot_list}

    except Exception as e:
        logger.exception(f"Error listing snapshots for {filename}: {e}")
        return {"status": "error", "message": "Failed to list snapshots"}


@app.get("/documents/snapshot/load/{snapshot_filename}")
async def load_snapshot(
    snapshot_filename: str,
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Load a specific snapshot's content."""
    try:
        # Find snapshot through document ownership
        result = await db.execute(
            select(DocumentSnapshot)
            .join(Document)
            .where(
                Document.user_id == user.id,
                DocumentSnapshot.snapshot_name == snapshot_filename,
            )
        )
        snapshot = result.scalar_one_or_none()

        if not snapshot:
            return {"status": "error", "message": "Snapshot not found"}

        # Parse JSON content
        document_data = json.loads(snapshot.content)

        return {"status": "success", "document": document_data}

    except json.JSONDecodeError as e:
        logger.exception(f"Invalid JSON in snapshot {snapshot_filename}: {e}")
        return {"status": "error", "message": "Snapshot contains invalid data"}
    except Exception as e:
        logger.exception(f"Error loading snapshot {snapshot_filename}: {e}")
        return {"status": "error", "message": "Failed to load snapshot"}


@app.delete("/documents/delete/{filename}")
async def delete_document(
    filename: str,
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Delete a document (and all its snapshots)."""
    try:
        # Find the document
        result = await db.execute(
            select(Document).where(
                Document.user_id == user.id, Document.filename == filename
            )
        )
        doc = result.scalar_one_or_none()

        if not doc:
            return {"status": "error", "message": "Document not found"}

        # Delete document (cascades to snapshots)
        await db.delete(doc)
        await db.commit()

        return {
            "status": "success",
            "message": f"Document {filename} deleted successfully",
        }

    except Exception as e:
        await db.rollback()
        logger.exception(f"Error deleting document {filename}: {e}")
        return {"status": "error", "message": "Failed to delete document"}


# Quick-access templates: named writing settings a user can reuse across
# documents (an "Email" template, say). Stored per user, so the web UI and
# the terminal interface see the same list.


def _template_dict(template: WritingTemplate) -> dict[str, Any]:
    return {
        "id": template.id,
        "name": template.name,
        "settings": json.loads(template.settings),
        "created": iso_utc(template.created_at),
        "modified": iso_utc(template.updated_at),
    }


@app.get("/templates/list")
async def list_templates(
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """List the current user's templates, by name."""
    try:
        result = await db.execute(
            select(WritingTemplate)
            .where(WritingTemplate.user_id == user.id)
            .order_by(WritingTemplate.name)
        )
        templates = [_template_dict(t) for t in result.scalars().all()]
        return {"status": "success", "templates": templates}
    except Exception as e:
        logger.exception(f"Error listing templates: {e}")
        return {"status": "error", "message": "Failed to list templates"}


@app.post("/templates/save")
async def save_template(
    payload: TemplateSave,
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Create a template, or replace the settings of the one with that name."""
    try:
        settings = json.dumps(payload.settings.model_dump())
        result = await db.execute(
            select(WritingTemplate).where(
                WritingTemplate.user_id == user.id,
                WritingTemplate.name == payload.name,
            )
        )
        template = result.scalar_one_or_none()
        if template:
            template.settings = settings
            template.updated_at = utcnow()
            message = "Template updated"
        else:
            template = WritingTemplate(
                user_id=user.id, name=payload.name, settings=settings
            )
            db.add(template)
            message = "Template created"
        await db.commit()
        await db.refresh(template)
        return {
            "status": "success",
            "message": message,
            "template": _template_dict(template),
        }
    except Exception as e:
        await db.rollback()
        logger.exception(f"Error saving template {payload.name!r}: {e}")
        raise HTTPException(status_code=500, detail="Failed to save template") from e


@app.delete("/templates/delete/{template_id}")
async def delete_template(
    template_id: int,
    user: User = Depends(current_active_user),
    db: AsyncSession = Depends(get_async_session),
) -> dict[str, Any]:
    """Delete one of the current user's templates."""
    try:
        result = await db.execute(
            select(WritingTemplate).where(
                WritingTemplate.user_id == user.id,
                WritingTemplate.id == template_id,
            )
        )
        template = result.scalar_one_or_none()
        if not template:
            return {"status": "error", "message": "Template not found"}
        name = template.name
        await db.delete(template)
        await db.commit()
        return {"status": "success", "message": f'Template "{name}" deleted'}
    except Exception as e:
        await db.rollback()
        logger.exception(f"Error deleting template {template_id}: {e}")
        return {"status": "error", "message": "Failed to delete template"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="localhost", port=8001, reload=True)
