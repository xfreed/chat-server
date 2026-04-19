import pytest
from httpx import AsyncClient

# All tests in this file share the session-scoped event loop to match
# the session-scoped `client` fixture and its DB/Redis connections.
pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_healthz(client: AsyncClient) -> None:
    resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


async def test_readyz(client: AsyncClient) -> None:
    resp = await client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ready"
