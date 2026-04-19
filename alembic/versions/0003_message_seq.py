"""Add global seq watermark to messages

Revision ID: 0003
Revises: 0002
Create Date: 2026-04-18
"""
from collections.abc import Sequence as CollectionsSequence

import sqlalchemy as sa

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | CollectionsSequence[str] | None = None
depends_on: str | CollectionsSequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE SEQUENCE IF NOT EXISTS messages_seq_seq START 1 INCREMENT 1")
    op.add_column(
        "messages",
        sa.Column(
            "seq",
            sa.BigInteger(),
            nullable=True,
            server_default=sa.text("nextval('messages_seq_seq')"),
        ),
    )
    # Backfill any existing rows (dev/test envs)
    op.execute("UPDATE messages SET seq = nextval('messages_seq_seq') WHERE seq IS NULL")
    op.alter_column("messages", "seq", nullable=False)
    op.create_index("ix_messages_seq", "messages", ["seq"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_messages_seq", table_name="messages")
    op.drop_column("messages", "seq")
    op.execute("DROP SEQUENCE IF EXISTS messages_seq_seq")
