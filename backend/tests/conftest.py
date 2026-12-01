"""
Test setup: a real PostgreSQL database (``privia_test``), schema built by the
Alembic migrations — so every test run also exercises the migrations.

Start it with ``docker compose up -d db`` from the repo root, or point
``TEST_DATABASE_URL`` at any Postgres that has the pgvector extension available.
"""

import asyncio
import os
import uuid

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://privia:privia@localhost:5433/privia_test"
)
# Must be set before the app (and its engine) is imported.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

import asyncpg  # noqa: E402
import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


async def _reset_schema() -> None:
    conn = await asyncpg.connect(TEST_DATABASE_URL.replace("+asyncpg", ""))
    try:
        await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    finally:
        await conn.close()


@pytest.fixture(scope="session", autouse=True)
def database():
    asyncio.run(_reset_schema())
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(scope="module")
def client(database):
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def signup_and_login(client: TestClient, prefix: str = "user") -> dict:
    """Create a fresh user; return ``{"token", "headers", "email", "user"}``."""
    email = f"{prefix}-{uuid.uuid4()}@privia.app"
    password = "test1234"
    res = client.post(
        "/api/auth/signup", json={"email": email, "password": password, "full_name": prefix}
    )
    assert res.status_code == 201, res.text
    res = client.post("/api/auth/login", data={"username": email, "password": password})
    assert res.status_code == 200, res.text
    body = res.json()
    client.cookies.clear()  # tests authenticate explicitly via headers
    return {
        "token": body["access_token"],
        "headers": {"Authorization": f"Bearer {body['access_token']}"},
        "email": email,
        "user": body["user"],
    }


FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def fixture_bytes(name: str) -> bytes:
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


def run_worker(client: TestClient, embedder, worker_id: str = "test-worker"):
    """Claim and process one document on the app's event loop (shared DB pool)."""
    from app.ingestion.pipeline import run_once

    return client.portal.call(run_once, worker_id, embedder)


def run_sql(client: TestClient, sql: str, params: dict | None = None) -> list:
    """Execute SQL on the app's event loop; returns all rows (if any)."""
    from sqlalchemy import text

    from app.core.database import SessionLocal

    async def _run():
        async with SessionLocal() as db:
            result = await db.execute(text(sql), params or {})
            rows = result.all() if result.returns_rows else []
            await db.commit()
            return rows

    return client.portal.call(_run)
