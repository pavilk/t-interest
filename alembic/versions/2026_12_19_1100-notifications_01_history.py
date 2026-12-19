"""Persistent notification history."""

import sqlalchemy as sa

from alembic import op

revision = "notifications_01"
down_revision = "multigroup_01"
branch_labels = None
depends_on = None

kind = sa.Enum(
    "chat_created",
    "relationship_removed",
    "group_closed",
    "account_banned",
    name="notification_kind",
)


def upgrade() -> None:
    op.create_table(
        "notifications",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", kind, nullable=False),
        sa.Column("event_key", sa.String(160), nullable=False),
        sa.Column("actor_id", sa.Integer, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("chat_id", sa.Integer, sa.ForeignKey("chats.id", ondelete="SET NULL")),
        sa.Column("group_id", sa.Integer, sa.ForeignKey("groups.id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("user_id", "event_key"),
    )
    op.create_index("ix_notifications_history", "notifications", ["user_id", "created_at", "id"])
    op.create_index(
        "ix_notifications_unread",
        "notifications",
        ["user_id"],
        postgresql_where=sa.text("read_at IS NULL"),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE notifications IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM notifications)")):
        raise RuntimeError("Cannot downgrade with notification history. Restore a backup.")
    op.drop_table("notifications")
    kind.drop(op.get_bind())
