"""Add reports, account bans and onboarding state."""

import sqlalchemy as sa

from alembic import op

revision = "0f24b8499c71"
down_revision = "c46ef298a510"
branch_labels = None
depends_on = None

report_status = sa.Enum("pending", "dismissed", "banned", name="report_status")


def upgrade() -> None:
    op.add_column("users", sa.Column("banned_at", sa.DateTime(timezone=True)))
    op.add_column(
        "users",
        sa.Column("onboarding_seen", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute("UPDATE users SET onboarding_seen = true WHERE survey_completed")
    op.create_table(
        "reports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reporter_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("target_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("reason", sa.String(120), nullable=False),
        sa.Column("comment", sa.String(1000)),
        sa.Column("status", report_status, nullable=False, server_default="pending"),
        sa.Column("resolved_by", sa.Integer(), sa.ForeignKey("users.id")),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("reporter_id <> target_user_id", name="no_self_report"),
    )
    op.create_index("ix_reports_status_id", "reports", ["status", "id"])
    op.create_index(
        "uq_reports_pending_pair",
        "reports",
        ["reporter_id", "target_user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_table("reports")
    report_status.drop(op.get_bind())
    op.drop_column("users", "onboarding_seen")
    op.drop_column("users", "banned_at")
