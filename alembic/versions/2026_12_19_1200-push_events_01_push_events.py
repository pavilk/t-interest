"""Add private previews, device consent and transactional event delivery."""

import sqlalchemy as sa

from alembic import op

revision = "push_events_01"
down_revision = "notifications_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name, default in (
        ("messages_enabled", sa.true()),
        ("events_enabled", sa.false()),
        ("show_sender", sa.false()),
    ):
        op.add_column(
            "push_subscriptions",
            sa.Column(name, sa.Boolean(), server_default=default, nullable=False),
        )
    op.add_column("push_subscriptions", sa.Column("preview_digest", sa.LargeBinary()))
    op.add_column(
        "push_subscriptions",
        sa.Column(
            "terminal_notification_id",
            sa.Uuid(),
            sa.ForeignKey("notifications.id", ondelete="CASCADE"),
        ),
    )
    op.add_column("push_subscriptions", sa.Column("terminal_until", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "terminal_window",
        "push_subscriptions",
        "(terminal_notification_id IS NULL) = (terminal_until IS NULL)",
    )
    op.alter_column("push_jobs", "message_id", nullable=True)
    op.add_column(
        "push_jobs",
        sa.Column(
            "notification_id", sa.Uuid(), sa.ForeignKey("notifications.id", ondelete="CASCADE")
        ),
    )
    op.add_column("push_jobs", sa.Column("completed_at", sa.DateTime(timezone=True)))
    op.create_unique_constraint(
        "uq_push_jobs_notification_id", "push_jobs", ["notification_id", "subscription_id"]
    )
    op.create_check_constraint(
        "one_source", "push_jobs", "(message_id IS NULL) <> (notification_id IS NULL)"
    )


def downgrade() -> None:
    # Old workers would resend completed jobs and cannot honor an opt-out.
    op.execute(
        "DELETE FROM push_subscriptions WHERE terminal_until IS NOT NULL OR NOT messages_enabled"
    )
    op.execute(
        "DELETE FROM push_jobs WHERE notification_id IS NOT NULL OR completed_at IS NOT NULL"
    )
    op.drop_constraint("one_source", "push_jobs", type_="check")
    op.drop_constraint("uq_push_jobs_notification_id", "push_jobs", type_="unique")
    op.drop_column("push_jobs", "notification_id")
    op.drop_column("push_jobs", "completed_at")
    op.alter_column("push_jobs", "message_id", nullable=False)
    op.drop_constraint("terminal_window", "push_subscriptions", type_="check")
    for name in (
        "terminal_notification_id",
        "terminal_until",
        "preview_digest",
        "messages_enabled",
        "events_enabled",
        "show_sender",
    ):
        op.drop_column("push_subscriptions", name)
