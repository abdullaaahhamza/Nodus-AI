"""Widen ai_messages.provider: OpenRouter model ids (e.g. "openrouter:nvidia/nemotron-3.5-super-vl:free")
exceed 40 characters.

Revision ID: 0003_ai_message_provider_len
Revises: 0002_rls_audit
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_ai_message_provider_len"
down_revision = "0002_rls_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("ai_messages") as batch:
        batch.alter_column("provider", type_=sa.String(200), existing_type=sa.String(40), existing_nullable=True)


def downgrade() -> None:
    op.execute("UPDATE ai_messages SET provider = substr(provider, 1, 40) WHERE length(provider) > 40")
    with op.batch_alter_table("ai_messages") as batch:
        batch.alter_column("provider", type_=sa.String(40), existing_type=sa.String(200), existing_nullable=True)
