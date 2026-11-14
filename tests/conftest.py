"""Pytest configuration and fixtures."""

import asyncio
import contextlib
import hashlib
import math
import os
import uuid
from collections.abc import AsyncGenerator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool
from talkpipe.llm import config as llm_config
from talkpipe_vault.pipelines import folder_index

from writing_assistant.app.database import get_async_session
from writing_assistant.app.main import app
from writing_assistant.app.models import Base, User
from writing_assistant.core import references

# Create a test database engine (in-memory SQLite)
TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
test_engine = create_async_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestSessionLocal = async_sessionmaker(
    test_engine, class_=AsyncSession, expire_on_commit=False
)


@pytest.fixture(scope="session", autouse=True)
def _isolate_app_database(tmp_path_factory):
    """Keep the app's startup database init away from ~/.writing_assistant.

    The application lifespan creates its tables on startup (which TestClient
    triggers); point it at a throwaway location so running the test suite
    never touches the developer's real database.
    """
    original = os.environ.get("WRITING_ASSISTANT_DB_PATH")
    db_path = tmp_path_factory.mktemp("app_db") / "writing_assistant.db"
    os.environ["WRITING_ASSISTANT_DB_PATH"] = str(db_path)
    yield
    if original is None:
        os.environ.pop("WRITING_ASSISTANT_DB_PATH", None)
    else:
        os.environ["WRITING_ASSISTANT_DB_PATH"] = original


def pytest_sessionfinish(session, exitstatus):
    """Clean up async engine after all tests complete."""

    # Dispose of the async engine to close all connections and threads
    try:
        # Try to dispose using the current event loop if available
        try:
            loop = asyncio.get_event_loop()
            if not loop.is_closed() and not loop.is_running():
                loop.run_until_complete(test_engine.dispose())
            else:
                # Create a new event loop for cleanup
                asyncio.run(test_engine.dispose())
        except RuntimeError:
            # No event loop exists, create one
            asyncio.run(test_engine.dispose())
    except Exception:
        # Fallback: try to close the underlying sync engine
        with contextlib.suppress(Exception):
            test_engine.sync_engine.dispose(close=True)


@pytest.fixture
async def async_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Create a fresh database for each test."""
    # Create tables
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Create session
    async with TestSessionLocal() as session:
        yield session

    # Drop tables after test
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest.fixture
def client(async_db_session: AsyncSession):
    """Create a test client with overridden database dependency."""

    async def override_get_async_session() -> AsyncGenerator[AsyncSession, None]:
        yield async_db_session

    app.dependency_overrides[get_async_session] = override_get_async_session

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()


@pytest.fixture
async def test_user(async_db_session: AsyncSession) -> User:
    """Create a test user in the database."""
    from fastapi_users.password import PasswordHelper

    password_helper = PasswordHelper()
    hashed_password = password_helper.hash("testpassword123")

    user = User(
        id=uuid.uuid4(),
        email="test@example.com",
        hashed_password=hashed_password,
        is_active=True,
        is_superuser=False,
        is_verified=True,
    )

    async_db_session.add(user)
    await async_db_session.commit()
    await async_db_session.refresh(user)

    return user


@pytest.fixture
def authenticated_client(
    client: TestClient, async_db_session: AsyncSession, test_user: User
) -> TestClient:
    """Create an authenticated test client with a valid JWT token."""
    # Login to get JWT token
    login_response = client.post(
        "/auth/jwt/login",
        data={"username": "test@example.com", "password": "testpassword123"},
    )

    assert login_response.status_code == 200
    token_data = login_response.json()
    token = token_data["access_token"]

    # Set default authorization header
    client.headers["Authorization"] = f"Bearer {token}"

    return client


@pytest.fixture
def sample_metadata():
    """Sample metadata for testing."""
    from writing_assistant.core.definitions import Metadata

    metadata = Metadata()
    metadata.writing_style = "formal"
    metadata.target_audience = "academic"
    metadata.tone = "professional"
    metadata.background_context = "test context"
    metadata.generation_directive = "be clear and concise"
    metadata.word_limit = 100
    return metadata


# --- reference library: an offline embedder and a small folder of notes ---

DIM = 64


def _vector(text):
    vector = [0.0] * DIM
    for word in str(text).lower().split():
        vector[hashlib.sha1(word.encode()).digest()[0] % DIM] += 1.0
    if not any(vector):
        vector[0] = 1.0
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector]


class _HashEmbedder:
    def __init__(self, model=None, *args, **kwargs):
        self.model = model

    def execute_one(self, text):
        return _vector(text)

    def execute_batch(self, texts):
        return [_vector(text) for text in texts]


@pytest.fixture
def library(tmp_path, monkeypatch):
    """A folder of two notes, with the offline embedder configured."""
    llm_config.registerEmbeddingAdapter("fakehash", _HashEmbedder)
    monkeypatch.setenv("TALKPIPE_VAULT_HOME", str(tmp_path / "vault_home"))
    monkeypatch.setattr(
        folder_index,
        "resolve_embedding_config",
        lambda model, source: (model or "hash", source or "fakehash"),
    )
    folder = tmp_path / "notes"
    folder.mkdir()
    (folder / "bridge.md").write_text(
        "The Larch Bridge was completed in 1931 and spans 412 metres.\n"
    )
    (folder / "bread.txt").write_text(
        "Sourdough starter needs feeding with flour and water every day.\n"
    )
    yield str(folder)
    llm_config._embeddingAdapter.pop("fakehash", None)


@pytest.fixture
def second_library(library, tmp_path):
    """Another folder, with one note, beside ``library``; not indexed."""
    folder = tmp_path / "recipes"
    folder.mkdir()
    (folder / "ferry.md").write_text(
        "The Larch Bridge replaced a ferry that had crossed since 1820.\n"
    )
    return str(folder)


@pytest.fixture
def indexed_library(library):
    references.start_indexing(library).join(timeout=60)
    assert references.library_status(library)["state"] == "ready"
    return library
