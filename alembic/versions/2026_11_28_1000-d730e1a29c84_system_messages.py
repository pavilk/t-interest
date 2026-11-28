"""Allow system messages without a sender.

Revision ID: d730e1a29c84
Revises: 83f35a20de71
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d730e1a29c84"
down_revision: str | Sequence[str] | None = "83f35a20de71"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("messages", "sender_id", existing_type=sa.Integer(), nullable=True)
    op.create_check_constraint(
        "system_has_no_client_id", "messages", "sender_id IS NOT NULL OR client_msg_id IS NULL"
    )


def downgrade() -> None:
    # Проверка и изменение выполняются под одной блокировкой, чтобы запись
    # системного сообщения не могла вклиниться во время отката.
    op.execute("LOCK TABLE messages IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM messages WHERE sender_id IS NULL)")
    ):
        raise RuntimeError("Cannot downgrade while system messages exist")
    op.drop_constraint(op.f("ck_messages_system_has_no_client_id"), "messages", type_="check")
    op.alter_column("messages", "sender_id", existing_type=sa.Integer(), nullable=False)
