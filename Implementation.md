# Implementation.md — Classic Web Chat Server

## 1. Briefing
Build classic web chat server. Source spec: `.claude/Hachathon_jam.md`.

Goals:
- Up to 300 concurrent users; rooms up to 1000 members.
- Public rooms (catalog + search), private rooms (invite-only), DMs (friends only, neither side banned).
- Friends list, user-to-user ban (freezes DM history).
- Messages: text (3KB UTF-8), multiline, emoji, replies, edit, delete, attachments.
- Files (≤20MB) and images (≤3MB), original filename preserved, optional comment.
- Presence: online / AFK (≥1 min idle on every tab) / offline (no tabs).
- Persistence: messages forever; infinite scroll for history.
- Multi-tab safe; sign-out only kills current browser session; manage active sessions.
- Account delete cascades only owned rooms.
- `docker compose up` is the only required run command.

Hard rules (also in CLAUDE.md):
- Email & username unique; username immutable.
- Passwords hashed (Argon2).
- Owner cannot leave own room.
- Room delete → all messages + attachments purged.
- Loss of room access → no access to its messages and files.
- No external services besides containers in compose.

## 2. Tech Stack & Decisions
| Area | Choice |
|------|--------|
| Language | Python 3.12+ (Docker base `python:3.12-slim`) |
| Web framework | FastAPI + Uvicorn |
| Realtime | WebSocket (FastAPI native) |
| DB | PostgreSQL 16 |
| ORM / migrations | SQLAlchemy 2.x async + Alembic, asyncpg driver |
| Cache / presence / sessions | Redis 7 (AOF) |
| Sessions | Server-side, opaque cookie, Redis-backed; per-session revoke |
| Password reset | Recovery code generated at signup (no SMTP) |
| Frontend | Jinja2 + htmx + Alpine.js (CDN allowed for libs without registration; else vendored to `/static/vendor/`) |
| File storage | Local FS `./uploads/` bind mount; content-addressed `sha256[:2]/sha256` |
| Hashing | Argon2id (passlib) for passwords and recovery codes |
| Tests | pytest + pytest-asyncio + httpx + testcontainers (real PG/Redis) |
| Lint / types | ruff, mypy |
| Container orchestration | docker-compose (web/db/redis, optional `tests` profile) |

Out of MVP: Jabber/XMPP (deferred — Phase 7).

## 3. Architecture
- Single FastAPI app behind Uvicorn. State lives in PG + Redis → workers stateless; sticky sessions not required.
- WS fan-out across workers via Redis pub/sub channels.
- Files served only via auth-checked streaming endpoint. `uploads/` never mounted as static.
- Containers (compose):
  - `web` — FastAPI app, exposes `:8000`
  - `db` — Postgres 16, named volume `pgdata`
  - `redis` — Redis 7
  - `tests` (profile only) — one-shot pytest runner against same compose network
- Volumes: `pgdata`, `./uploads:/app/uploads`.

## 4. Domain Model (PostgreSQL)
- `users` (id, email UQ, username UQ immutable, password_hash, recovery_code_hash, created_at, deleted_at)
- `sessions` (id, user_id FK, cookie_token_hash UQ, ua, ip, created_at, last_seen_at)
- `rooms` (id, name UQ, description, visibility[public|private], owner_id FK, created_at, deleted_at)
- `room_members` (room_id, user_id, role[owner|admin|member], joined_at) PK composite
- `room_bans` (room_id, user_id, banned_by, banned_at)
- `room_invitations` (id, room_id, invited_user_id, invited_by, created_at, accepted_at)
- `friendships` (user_a, user_b normalized a<b, status[pending|accepted], requester_id, message, created_at)
- `user_bans` (blocker_id, blocked_id, created_at) — composite PK
- `dm_pairs` (id, user_a, user_b normalized a<b) UQ on (user_a,user_b)
- `messages` (id, room_id NULL, dm_pair_id NULL, author_id, body, reply_to_id, created_at, edited_at, deleted_at) — exactly one of room_id/dm_pair_id NOT NULL
- `attachments` (id, message_id, kind[file|image], filename, mime, size, sha256, storage_path, comment, uploaded_by, uploaded_at)

Indexes:
- `messages(room_id, created_at DESC)` partial `WHERE deleted_at IS NULL`
- `messages(dm_pair_id, created_at DESC)` partial `WHERE deleted_at IS NULL`
- `room_members(user_id)`, `room_bans(user_id)`
- `sessions(user_id)`, `sessions(last_seen_at)`

Constraints:
- CHECK on `messages` enforcing exactly one parent.
- CHECK on `friendships` and `dm_pairs` enforcing user_a < user_b.
- ON DELETE behavior: room delete cascades messages, attachments, members, bans, invitations.

## 5. Redis Keys
- `sess:{token_hash}` → `{user_id, session_id}`; long TTL refreshed on use.
- `presence:user:{id}:tabs` → SET of tab IDs; each tab key `presence:tab:{tab_id}` TTL 70s, refreshed by 30s heartbeat.
- `presence:user:{id}:active_until` → epoch ts; updated on activity ping.
- Pub/Sub channels: `room:{id}`, `dm:{pair_id}`, `presence`, `user:{id}` (for cross-worker direct events).
- Unread counters: `unread:{user_id}:{chat_kind}:{chat_id}` INCR on new message, DEL on read.

## 6. API Surface
### Auth
- `POST /api/register` — email, username, password → returns one-time recovery code
- `POST /api/login` — sets session cookie
- `POST /api/logout` — revokes current session
- `POST /api/password/change` — old + new
- `POST /api/password/reset` — username + recovery code → new password (rotates code)
- `GET /api/sessions` — list user sessions
- `DELETE /api/sessions/{id}` — revoke specific session
- `DELETE /api/account` — cascade per spec §2.1.5

### Rooms
- `POST /api/rooms`
- `GET /api/rooms/public?q=`
- `GET /api/rooms/mine`
- `POST /api/rooms/{id}/join`
- `POST /api/rooms/{id}/leave`
- `DELETE /api/rooms/{id}` (owner)
- `POST /api/rooms/{id}/invite` (private)
- `POST /api/rooms/{id}/admin/members/{user_id}/ban`
- `DELETE /api/rooms/{id}/admin/bans/{user_id}` (unban)
- `POST /api/rooms/{id}/admin/members/{user_id}/role` (promote/demote)
- `GET /api/rooms/{id}/members`
- `GET /api/rooms/{id}/bans`

### Friends & user-bans
- `POST /api/friends/request` (target username, optional message)
- `POST /api/friends/{request_id}/accept|reject`
- `DELETE /api/friends/{user_id}`
- `POST /api/users/{id}/ban`
- `DELETE /api/users/{id}/ban`

### Messages
- `GET /api/chats/{kind}/{id}/messages?before=<id>&limit=50` (kind: room|dm)
- `POST /api/chats/{kind}/{id}/messages` (body, reply_to_id?, attachment_ids[])
- `PATCH /api/messages/{id}` (edit body)
- `DELETE /api/messages/{id}` (author or room admin)
- `POST /api/chats/{kind}/{id}/read` (clears unread)

### Attachments
- `POST /api/uploads` (multipart) → returns `{id, kind, filename, size}`
- `GET /api/files/{id}` — auth-checked stream

### WebSocket
- `GET /ws` — cookie auth.
- Client→server: `subscribe`, `unsubscribe`, `tab_heartbeat`, `tab_active`.
- Server→client: `message`, `message_edited`, `message_deleted`, `presence`, `room_event`, `friend_event`.

## 7. UI Screens
- `/login`, `/register`, `/recovery-code` (one-time display), `/forgot-password`
- `/` main chat (3-col: rooms+contacts left, chat center, members panel right; top menu)
- Room manage modal: tabs Members / Admins / Banned / Invitations / Settings
- Public rooms catalog (search, member counts)
- Profile, Sessions
- All admin actions via modals.

## 8. Phases (Parallelization Map)

### Phase 0 — Skeleton (sequential, blocks everything)
- `pyproject.toml`, `ruff.toml`, `mypy.ini`, `pytest.ini`
- `Dockerfile`, `docker-compose.yml`, `.dockerignore`
- `src/core/`: settings (pydantic-settings), logging, app factory, lifespan
- `alembic/` env + empty baseline migration
- `/healthz`, `/readyz` endpoints
- One green smoke test (`pytest tests/test_health.py`)

### Phase 1 — parallel (3 sub-agents)
- **1A Auth & Users** — `src/auth/`, `src/models/user.py`, `src/models/session.py`. Argon2 hashing, registration with one-time recovery code display, login, logout, password change/reset, session list & revoke, account deletion cascade.
- **1B DB Schema & Migrations** — full Alembic migration of all tables in §4 with FKs, indexes, CHECK constraints, soft-delete columns. Seed script optional.
- **1C Storage Module** — `src/storage/local_fs.py`. Content-addressed (`sha256[:2]/sha256`), size & MIME guards, image dimension verification (Pillow), ACL hook interface (consumed by Phase 3).

### Phase 2 — parallel (3 sub-agents) — depends on Phase 1
- **2A Rooms & Moderation** — create/list/search/join/leave, owner/admin/member roles, room ban (= remove + ban-list entry), private room invitations, owner-cannot-leave guard, room delete cascade (DB + filesystem cleanup).
- **2B Friends & User-Bans** — friend request flow with optional text, accept/reject/remove, user-to-user ban (freezes DM history per §2.3.5), eligibility helper consumed by 3A.
- **2C Presence** — Redis multi-tab tracking, heartbeat ingest, online/AFK/offline derivation (<2s latency), pub/sub fan-out.

### Phase 3 — parallel (3 sub-agents) — depends on Phase 2
- **3A Messaging Core** — send/edit/delete/reply, 3KB UTF-8 enforcement, keyset pagination, unified room+DM path, unread counters via Redis.
- **3B Attachments End-to-End** — multipart upload, copy-paste support on FE side, original filename preserved, optional comment, ACL-checked download stream, deletion when room deleted.
- **3C WebSocket Hub** — connection manager, subscribe/unsubscribe, cross-worker fan-out via Redis pub/sub, presence broadcast, message fan-out, backpressure.

### Phase 4 — parallel (3 sub-agents) — depends on Phase 3
- **4A Frontend Shell & Auth Pages** — base Jinja layout, htmx + Alpine wiring, login/register/forgot/sessions/profile pages, recovery-code display screen, top menu.
- **4B Chat UI** — 3-column main view, infinite scroll (keyset), reply quoting, edited indicator, attachment rendering (inline image, file card with comment), unread badges, autoscroll (only if at bottom), emoji picker.
- **4C Admin/Rooms/Friends UI** — Manage Room modal (Members/Admins/Banned/Invitations/Settings), public catalog with search, friends list & request flow, user ban, member panel with presence dots.

### Phase 5 — Hardening (sequential)
- Tests: unit + integration (testcontainers), WS tests, ACL tests, presence with frozen clock.
- Load test: 300 concurrent WS clients + 10k-message room scroll harness.
- Ruff + mypy clean. README. Image size check.

### Phase 6 — Polish (optional)
- Keyboard shortcuts, in-room search, dark theme.

### Phase 7 — Jabber (deferred)
- slixmpp client connect; optional s2s federation; admin connection dashboard + federation stats; 2-server load test (50+ clients each side).

## 9. Verification (end-to-end)
- `docker compose up --build` → app at `http://localhost:8000`.
- Two browsers: register two users → friend request → accept → DM round-trip <3s.
- Create public room → second user joins via catalog → message delivery <3s.
- Upload 19MB file → download OK; 21MB → rejected.
- Idle 1 min in single tab → AFK propagates <2s; close all tabs → offline within ~70s.
- Owner deletes room → messages and on-disk attachments purged.
- `pytest tests/` all green; ruff + mypy clean.

## 10. Risks
- WS scaling across workers → Redis pub/sub.
- File ACL bypass → never expose `uploads/` as static; always go through streaming endpoint.
- Recovery code UX → must be shown exactly once, hashed at rest, regenerated on use.
- Python 3.12 vs 3.14 drift → pin Dockerfile base; CI matrix optional.
- Long-history rooms (10k+) → keyset pagination + DESC partial index.

## 11. Sub-Agent Dispatch Notes
After Phase 0 lands, spawn sub-agents in parallel per phase boundary. Each agent receives: its lettered task section, §4 schema, §5 Redis keys, §6 API surface, and `CLAUDE.md`. Phases gate sequentially (0→1→2→3→4→5); lettered tasks within a phase are independent.
