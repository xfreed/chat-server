"""FastAPI application factory and lifespan management.

Creates the FastAPI instance, mounts static files, registers all routers,
and manages the Redis connection lifecycle via the lifespan context.

Routers registered (in order):
  core    — /healthz, /readyz
  auth    — /api/register, /api/login, /api/logout, /api/sessions, ...
  friends — /api/friends, /api/users/{id}/ban
  rooms   — /api/rooms
  messages — /api/chats, /api/messages, /api/dms, /api/dm
  attachments — /api/uploads, /api/files
  ws      — /ws
  pages   — HTML template routes (/, /login, /register, ...)
"""
import asyncio
import contextlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from src.core.config import settings
from src.core.logging import configure_logging
from src.core.redis import close_redis, init_redis


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    configure_logging(settings.debug)
    await init_redis()

    from src.ws.manager import manager, redis_pubsub_listener
    pubsub_task = asyncio.ensure_future(redis_pubsub_listener(manager))

    yield

    pubsub_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pubsub_task
    await close_redis()


def create_app() -> FastAPI:
    application = FastAPI(
        title="Chat Server",
        lifespan=lifespan,
        docs_url="/api/docs" if settings.debug else None,
        redoc_url=None,
    )

    application.mount("/static", StaticFiles(directory="static"), name="static")

    from src.core.routes import router as core_router
    application.include_router(core_router)

    from src.auth.router import router as auth_router
    application.include_router(auth_router)

    from src.friends.router import router as friends_router
    application.include_router(friends_router)

    from src.rooms.router import router as rooms_router
    application.include_router(rooms_router)

    from src.messages.router import router as messages_router
    application.include_router(messages_router)

    from src.attachments.router import router as attachments_router
    application.include_router(attachments_router)

    from src.ws.router import router as ws_router
    application.include_router(ws_router)

    from src.pages.router import router as pages_router
    application.include_router(pages_router)

    return application


app = create_app()
