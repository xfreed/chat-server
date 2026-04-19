"""
WebSocket endpoint.

Lifecycle per connection:
  1. Accept socket.
  2. Authenticate via session cookie; close with 4001 if invalid.
  3. Generate tab_id, register with presence service.
  4. Subscribe socket to its personal user:{user_id} channel.
  5. Send "hello" frame.
  6. Receive-loop:
       subscribe / unsubscribe  — channel management
       tab_heartbeat            — refresh Redis tab TTL
       tab_active               — clear AFK state, re-broadcast presence
  7. On disconnect: clean up manager + presence, broadcast presence update.

A 90-second receive timeout sends a "ping" keep-alive so the socket does not
silently die behind load balancers that enforce idle timeouts.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import uuid
from typing import Any

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import settings
from src.core.database import get_db
from src.core.redis import get_redis
from src.messages import service as msg_svc
from src.models.user import User
from src.presence import service as presence_svc
from src.ws.manager import manager

logger = logging.getLogger(__name__)

router = APIRouter()


# ---------------------------------------------------------------------------
# WebSocket authentication helper
# ---------------------------------------------------------------------------

async def authenticate_ws(websocket: WebSocket, db: AsyncSession) -> User | None:
    """
    Validate the session cookie carried on the WebSocket upgrade request.

    Returns the authenticated User or None if authentication fails.
    Mirrors the HTTP `get_current_user` dependency but returns None instead
    of raising HTTPException (WebSocket close codes are used instead).
    """
    token = websocket.cookies.get(settings.session_cookie_name)
    if not token:
        return None

    token_hash = hashlib.sha256(token.encode()).hexdigest()
    redis = get_redis()
    data = await redis.get(f"sess:{token_hash}")
    if not data:
        return None

    try:
        payload = json.loads(data)
        user_id = uuid.UUID(payload["user_id"])
    except (json.JSONDecodeError, KeyError, ValueError):
        return None

    # Refresh session TTL (mirrors the HTTP dependency behaviour)
    await redis.expire(f"sess:{token_hash}", settings.session_ttl_seconds)

    user: User | None = await db.get(User, user_id)
    if user is None or user.deleted_at is not None:
        return None

    return user


# ---------------------------------------------------------------------------
# WebSocket endpoint
# ---------------------------------------------------------------------------

@router.websocket("/ws")
async def ws_endpoint(
    websocket: WebSocket,
    db: AsyncSession = Depends(get_db),
) -> None:
    """Main WebSocket endpoint — cookie-authenticated, multi-tab aware."""
    await websocket.accept()

    # --- Authentication ---------------------------------------------------
    user = await authenticate_ws(websocket, db)
    if user is None:
        logger.debug("WebSocket authentication failed — closing with 4001")
        await websocket.close(code=4001)
        return

    user_id = str(user.id)
    tab_id = secrets.token_urlsafe(16)

    # --- Registration -----------------------------------------------------
    await manager.connect(websocket, user_id)
    await presence_svc.register_tab(user_id, tab_id)

    # Compute and broadcast the presence state change resulting from this
    # new tab opening.
    initial_state = await presence_svc.get_presence(user_id)
    await presence_svc.broadcast_presence_update(user_id, initial_state)

    # Subscribe this socket to its personal event channel so that
    # cross-worker direct events (friend requests, bans, etc.) are received.
    await manager.subscribe(websocket, f"user:{user_id}")

    # --- Hello frame ------------------------------------------------------
    await websocket.send_text(json.dumps({
        "type": "hello",
        "tab_id": tab_id,
        "user_id": user_id,
    }))

    logger.debug("WebSocket connected: user=%s tab=%s", user_id, tab_id)

    # --- Receive loop -----------------------------------------------------
    try:
        while True:
            # 90-second idle timeout; send a ping so the client knows the
            # connection is alive even during quiet periods.
            try:
                text = await asyncio.wait_for(websocket.receive_text(), timeout=90.0)
            except TimeoutError:
                await websocket.send_text(json.dumps({"type": "ping"}))
                continue

            # Parse incoming message
            try:
                msg: dict[str, Any] = json.loads(text)
            except json.JSONDecodeError:
                logger.debug("WebSocket received non-JSON frame from user=%s — ignored", user_id)
                continue

            mtype: str = msg.get("type", "")

            if mtype == "subscribe":
                kind: str | None = msg.get("kind")   # "room" or "dm"
                chat_id: str | None = msg.get("id")
                if kind in ("room", "dm") and chat_id:
                    channel = f"{kind}:{chat_id}"
                    await manager.subscribe(websocket, channel)
                    logger.debug("WS subscribe: user=%s channel=%s", user_id, channel)

            elif mtype == "unsubscribe":
                kind = msg.get("kind")
                chat_id = msg.get("id")
                if kind in ("room", "dm") and chat_id:
                    channel = f"{kind}:{chat_id}"
                    await manager.unsubscribe(websocket, channel)
                    logger.debug("WS unsubscribe: user=%s channel=%s", user_id, channel)

            elif mtype == "tab_heartbeat":
                # Refresh the per-tab TTL in Redis to keep the tab alive.
                await presence_svc.heartbeat_tab(user_id, tab_id)

            elif mtype == "tab_active":
                # User interacted — clear AFK, re-derive and broadcast presence.
                await presence_svc.activity_ping(user_id)
                new_state = await presence_svc.get_presence(user_id)
                await presence_svc.broadcast_presence_update(user_id, new_state)

            elif mtype == "sync":
                # Client reconnected and wants messages missed since last_seq.
                # Hybrid REST+WS: REST loads full history; WS sync patches gaps.
                sync_kind: str | None = msg.get("kind")
                sync_chat_id: str | None = msg.get("id")
                last_seq: int = int(msg.get("last_seq", 0))
                if sync_kind in ("room", "dm") and sync_chat_id:
                    try:
                        missed = await msg_svc.get_messages_after_seq(
                            db,
                            kind=sync_kind,
                            chat_id=uuid.UUID(sync_chat_id),
                            user_id=user.id,
                            after_seq=last_seq,
                        )
                        if missed is None:
                            # Too many missed — tell client to reload via REST
                            await websocket.send_text(json.dumps({
                                "type": "sync_overflow",
                                "kind": sync_kind,
                                "id": sync_chat_id,
                            }))
                        else:
                            for m in missed:
                                await websocket.send_text(json.dumps({
                                    "type": "message",
                                    "data": m,
                                }))
                            await websocket.send_text(json.dumps({
                                "type": "sync_done",
                                "kind": sync_kind,
                                "id": sync_chat_id,
                                "count": len(missed),
                            }))
                    except Exception:
                        logger.exception("WS sync failed: user=%s", user_id)

            else:
                logger.debug(
                    "WS unknown message type %r from user=%s — ignored", mtype, user_id
                )

    except WebSocketDisconnect:
        logger.debug("WebSocket disconnected: user=%s tab=%s", user_id, tab_id)
    except Exception:
        logger.exception("Unexpected error in WebSocket receive loop: user=%s tab=%s", user_id, tab_id)

    finally:
        # --- Cleanup ------------------------------------------------------
        await manager.disconnect(websocket, user_id)
        await presence_svc.unregister_tab(user_id, tab_id)

        # Re-derive presence after this tab is gone and propagate the change.
        try:
            final_state = await presence_svc.get_presence(user_id)
            await presence_svc.broadcast_presence_update(user_id, final_state)
        except Exception:
            logger.exception(
                "Failed to broadcast presence on disconnect: user=%s tab=%s",
                user_id,
                tab_id,
            )
