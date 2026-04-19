# Chat Server

A classic real-time web chat server supporting up to 300 concurrent users and rooms of up to 1 000 members.

## Features

- **Rooms** — public (catalog + search) and private (invite-only)
- **Direct messages** — between friends with no mutual ban
- **Friends** — request/accept/reject flow with optional message
- **Presence** — online / AFK (1 min idle) / offline, propagated in under 2 s
- **Attachments** — files (≤ 20 MB) and images (≤ 3 MB), served via auth-checked stream
- **Message history** — infinite scroll via keyset pagination
- **Multi-tab safe** — sign-out kills only the current browser session
- **Moderation** — room bans, admin promotion, user-to-user bans

## Tech Stack

| Layer | Technology |
|---|---|
| Web framework | FastAPI + Uvicorn |
| Realtime | WebSocket (FastAPI native) + Redis pub/sub fan-out |
| Database | PostgreSQL 16 (SQLAlchemy 2.x async + Alembic) |
| Cache / sessions / presence | Redis 7 |
| Frontend | Jinja2 + htmx + Alpine.js |
| File storage | Local filesystem, content-addressed (`sha256[:2]/sha256`) |
| Auth | Argon2id passwords; opaque cookie sessions in Redis |
| Container orchestration | Docker Compose |

## Getting Started

```bash
docker compose up --build
```

The app is available at `http://localhost:8000`.  
API docs (debug mode only): `http://localhost:8000/api/docs`

## Running Tests

```bash
# Requires Docker for testcontainers (real PostgreSQL + Redis)
pytest tests/
```

## Linting and Type Checking

```bash
ruff check .
mypy src/
```

## Database Migrations

```bash
alembic upgrade head
```

## Project Structure

```
src/
├── core/           # Config, database engine, Redis client, health endpoints, app factory
├── auth/           # Registration, login/logout, session management, password reset
├── models/         # SQLAlchemy ORM models (users, sessions, rooms, messages, attachments, …)
├── rooms/
│   ├── service.py      # Room CRUD: create, list, join, leave, delete
│   └── moderation.py   # Bans, invitations, role management, member/ban listings
├── messages/
│   ├── service.py      # Send, edit, delete, paginate messages; sync recovery
│   └── pubsub.py       # Redis unread counters and pub/sub event publishing
├── friends/        # Friend request flow, user-to-user bans, DM pair management
├── attachments/    # Multipart upload, ACL-checked streaming download
├── presence/       # Multi-tab online/AFK/offline tracking via Redis
├── ws/             # WebSocket hub, connection manager, Redis pub/sub listener
├── pages/          # HTML template routes (login, register, main chat, …)
└── storage/        # Content-addressed local filesystem storage
```

## Architecture Overview

```
Browser  ──HTTP──►  FastAPI (Uvicorn)
         ──WS───►      │
                       ├── PostgreSQL  (message history, users, rooms)
                       ├── Redis       (sessions, presence, unread, pub/sub)
                       └── uploads/    (attachment files on disk)
```

**Cross-worker fan-out**: Each Uvicorn worker runs an independent WebSocket connection manager. When a message is sent, the service layer publishes it to a Redis pub/sub channel (`room:{id}` or `dm:{pair_id}`). Every worker's listener task picks up the event and forwards it to locally connected clients.

**Presence**: Each browser tab registers a Redis key with a 70 s TTL, refreshed every 30 s by a client heartbeat. A separate `active_until` key tracks the last user activity timestamp. AFK is declared when `active_until < now - 60 s` while at least one tab is still alive.

**File storage**: Uploads are stored content-addressed at `uploads/{sha256[:2]}/{sha256}`. Identical files are deduplicated automatically. Files are never served as static assets; all downloads go through `GET /api/files/{id}` which performs an ACL check first.

## API Reference

### Auth

| Method | Path | Description |
|---|---|---|
| POST | `/api/register` | Register; returns one-time recovery code |
| POST | `/api/login` | Authenticate; sets session cookie |
| POST | `/api/logout` | Revoke current session |
| POST | `/api/password/change` | Change password |
| POST | `/api/password/reset` | Reset via recovery code (rotates code) |
| GET | `/api/sessions` | List active sessions |
| DELETE | `/api/sessions/{id}` | Revoke a specific session |
| DELETE | `/api/account` | Delete account (cascades owned rooms) |

### Rooms

| Method | Path | Description |
|---|---|---|
| POST | `/api/rooms` | Create a room |
| GET | `/api/rooms/public?q=` | Browse/search public rooms |
| GET | `/api/rooms/mine` | Rooms the current user belongs to |
| POST | `/api/rooms/{id}/join` | Join (public) or accept invitation (private) |
| POST | `/api/rooms/{id}/leave` | Leave (owner cannot leave) |
| DELETE | `/api/rooms/{id}` | Delete room (owner only; purges messages + files) |
| POST | `/api/rooms/{id}/invite` | Invite a user (admin/owner, private rooms) |
| POST | `/api/rooms/{id}/admin/members/{uid}/ban` | Ban a member |
| DELETE | `/api/rooms/{id}/admin/bans/{uid}` | Unban |
| POST | `/api/rooms/{id}/admin/members/{uid}/role` | Promote/demote member |
| GET | `/api/rooms/{id}/members` | List members |
| GET | `/api/rooms/{id}/bans` | List bans (admin/owner) |

### Friends & Bans

| Method | Path | Description |
|---|---|---|
| POST | `/api/friends/request` | Send friend request |
| POST | `/api/friends/{uid}/accept` | Accept request |
| POST | `/api/friends/{uid}/reject` | Reject request |
| DELETE | `/api/friends/{uid}` | Remove friend |
| POST | `/api/users/{id}/ban` | Ban a user (removes friendship) |
| DELETE | `/api/users/{id}/ban` | Unban |

### Messages

| Method | Path | Description |
|---|---|---|
| GET | `/api/chats/{kind}/{id}/messages` | List messages (keyset paginated; kind: `room`\|`dm`) |
| POST | `/api/chats/{kind}/{id}/messages` | Send a message |
| PATCH | `/api/messages/{id}` | Edit message body |
| DELETE | `/api/messages/{id}` | Soft-delete message |
| POST | `/api/chats/{kind}/{id}/read` | Clear unread counter |
| GET | `/api/dms` | List DM conversations |
| POST | `/api/dm/{user_id}` | Open (or get existing) DM with a user |

### Attachments

| Method | Path | Description |
|---|---|---|
| POST | `/api/uploads` | Upload a file (multipart) |
| GET | `/api/files/{id}` | Download (auth + ACL checked) |

### WebSocket

Connect to `GET /ws` with the session cookie.

**Client → Server messages:**

| Type | Payload | Description |
|---|---|---|
| `subscribe` | `{channel: "room:{id}"}` | Subscribe to a room or DM channel |
| `unsubscribe` | `{channel: "room:{id}"}` | Unsubscribe |
| `tab_heartbeat` | `{tab_id: "…"}` | Refresh tab TTL (every 30 s) |
| `tab_active` | `{tab_id: "…"}` | Signal user activity (clears AFK) |

**Server → Client messages:**

| Type | Description |
|---|---|
| `message` | New message in a subscribed chat |
| `message_edited` | Message body was changed |
| `message_deleted` | Message was soft-deleted |
| `presence` | Presence state change for a user |
| `room_event` | Member joined/left/banned |
| `friend_event` | Friend request or ban |

## Configuration

All settings can be overridden by environment variables or a `.env` file:

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://chat:chat@localhost:5432/chat` | PostgreSQL connection string |
| `REDIS_URL` | `redis://localhost:6379/0` | Redis connection string |
| `SECRET_KEY` | *(dev placeholder)* | Change in production |
| `SESSION_TTL_SECONDS` | `2592000` (30 days) | Session expiry |
| `MAX_FILE_SIZE` | `20971520` (20 MB) | Maximum attachment size |
| `MAX_IMAGE_SIZE` | `3145728` (3 MB) | Maximum image size |
| `UPLOADS_DIR` | `./uploads` | Attachment storage directory |
| `DEBUG` | `false` | Enables SQL logging and `/api/docs` |
