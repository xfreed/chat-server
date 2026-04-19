"""Health and readiness probe endpoints.

/healthz — shallow liveness check; always returns 200 if the process is up.
/readyz  — deep readiness check; pings PostgreSQL and Redis.
           Returns 503 with an error list if either dependency is unavailable.
           Used by Docker Compose and load balancers to gate traffic.
"""
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

from src.core.database import engine
from src.core.redis import get_redis

router = APIRouter()


@router.get("/healthz")
async def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok"})


@router.get("/readyz")
async def readyz() -> JSONResponse:
    errors: list[str] = []

    # Check DB
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        errors.append(f"db: {exc}")

    # Check Redis
    try:
        redis = get_redis()
        await redis.ping()  # type: ignore[misc]
    except Exception as exc:
        errors.append(f"redis: {exc}")

    if errors:
        return JSONResponse({"status": "degraded", "errors": errors}, status_code=503)
    return JSONResponse({"status": "ready"})
