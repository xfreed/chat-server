from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer


@pytest.fixture(scope="session")
def event_loop():
    """Session-scoped event loop so all async fixtures and tests share one loop."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(scope="session")
def postgres():
    with PostgresContainer("postgres:16") as pg:
        yield pg


@pytest.fixture(scope="session")
def redis_tc():
    with RedisContainer("redis:7") as rc:
        yield rc


@pytest.fixture(scope="session", autouse=True)
def set_env(postgres, redis_tc):
    db_url = postgres.get_connection_url().replace("psycopg2", "asyncpg")
    os.environ["DATABASE_URL"] = db_url
    os.environ["REDIS_URL"] = (
        f"redis://{redis_tc.get_container_host_ip()}"
        f":{redis_tc.get_exposed_port(6379)}/0"
    )
    os.environ["SECRET_KEY"] = "test-secret-key-32-chars-minimum!!"


@pytest.fixture(scope="session", autouse=True)
def run_migrations(set_env):
    """Run alembic migrations once per test session against the test containers."""
    from alembic.config import Config

    from alembic import command

    cfg = Config("alembic.ini")
    command.upgrade(cfg, "head")


@pytest_asyncio.fixture(scope="session")
async def client(run_migrations) -> AsyncGenerator[AsyncClient, None]:
    from src.core.app import app
    from src.core.redis import init_redis
    from src.ws.manager import manager, redis_pubsub_listener

    await init_redis()

    # Start the Redis pub/sub listener so WS event delivery works in tests.
    pubsub_task = asyncio.ensure_future(redis_pubsub_listener(manager))

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as ac:
        yield ac

    pubsub_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pubsub_task


# ---------------------------------------------------------------------------
# Helper functions (not fixtures — call directly in tests)
# ---------------------------------------------------------------------------

async def register(client: AsyncClient, suffix: str | None = None) -> dict:
    """Register a fresh user and return its credentials dict."""
    sfx = suffix or secrets.token_hex(6)
    payload = {
        "email": f"u_{sfx}@test.com",
        "username": f"u_{sfx}",
        "password": "TestPass123!",
    }
    r = await client.post("/api/register", json=payload)
    assert r.status_code == 201, r.text
    return payload


async def login(client: AsyncClient, creds: dict) -> None:
    r = await client.post(
        "/api/login",
        json={"username_or_email": creds["username"], "password": creds["password"]},
    )
    assert r.status_code == 200, r.text


async def make_user(client: AsyncClient) -> dict:
    """Register and login a fresh user; return creds."""
    creds = await register(client)
    await login(client, creds)
    return creds


async def create_room(client: AsyncClient, visibility: str = "public") -> str:
    r = await client.post(
        "/api/rooms",
        json={"name": f"room_{secrets.token_hex(4)}", "visibility": visibility},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ---------------------------------------------------------------------------
# Legacy fixtures kept for test_messages.py compatibility
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def reg_user(client: AsyncClient):
    """Register a fresh user and return credentials dict."""
    payload = await register(client)
    return payload


@pytest_asyncio.fixture
async def auth_client(client: AsyncClient, reg_user):
    """Return (client, creds) logged in as a fresh user."""
    await login(client, reg_user)
    return client, reg_user
