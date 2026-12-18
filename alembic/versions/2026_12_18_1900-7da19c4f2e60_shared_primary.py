"""Moderated group changes, group closure and reversible readonly relationships."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "7da19c4f2e60"
down_revision = "3bf31c2af416"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE group_status ADD VALUE IF NOT EXISTS 'closed'")
    op.execute("ALTER TYPE report_status ADD VALUE IF NOT EXISTS 'closed'")
    op.add_column("groups", sa.Column("version", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("groups", sa.Column("avatar_image", sa.LargeBinary(), nullable=True))
    op.add_column(
        "matches",
        sa.Column("relationship_version", sa.Integer(), nullable=False, server_default="0"),
    )
    for name in ("is_removed", "a_restore_consent", "b_restore_consent"):
        op.add_column(
            "matches", sa.Column(name, sa.Boolean(), nullable=False, server_default="false")
        )
    op.create_table(
        "group_changes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "group_id", sa.Integer(), sa.ForeignKey("groups.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("base_version", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.String(1000), nullable=False),
        sa.Column("interest_ids", postgresql.JSONB(), nullable=False),
        sa.Column("avatar_changed", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("avatar_image", sa.LargeBinary(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("reject_reason", sa.String(500), nullable=True),
        sa.Column("resolved_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "uq_group_changes_pending",
        "group_changes",
        ["group_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.scalar(sa.text("SELECT 1 FROM reports WHERE status::text='closed' LIMIT 1")):
        raise RuntimeError("Restore backup before downgrading closed group reports")
    if (
        bind.scalar(sa.text("SELECT 1 FROM group_changes LIMIT 1"))
        or bind.scalar(
            sa.text(
                "SELECT 1 FROM groups WHERE status::text='closed' "
                "OR avatar_image IS NOT NULL OR version<>0 LIMIT 1"
            )
        )
        or bind.scalar(
            sa.text(
                "SELECT 1 FROM matches WHERE is_removed OR relationship_version<>0 "
                "OR a_restore_consent OR b_restore_consent LIMIT 1"
            )
        )
    ):
        raise RuntimeError("Restore backup before downgrading used group/relationship features")
    op.drop_table("group_changes")
    op.drop_column("groups", "avatar_image")
    op.drop_column("groups", "version")
    op.drop_column("matches", "relationship_version")
    for name in ("b_restore_consent", "a_restore_consent", "is_removed"):
        op.drop_column("matches", name)
    # Removing an unused enum label keeps the preceding schema exact.
    op.drop_index("uq_groups_active_interest", table_name="groups")
    op.execute("ALTER TABLE groups ALTER COLUMN status DROP DEFAULT")
    op.execute("ALTER TYPE group_status RENAME TO group_status_with_closed")
    op.execute("CREATE TYPE group_status AS ENUM ('pending','approved','rejected')")
    op.execute(
        "ALTER TABLE groups ALTER COLUMN status TYPE group_status USING status::text::group_status"
    )
    op.execute("ALTER TABLE groups ALTER COLUMN status SET DEFAULT 'pending'::group_status")
    op.execute("DROP TYPE group_status_with_closed")
    op.create_index(
        "uq_groups_active_interest",
        "groups",
        ["interest_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'approved')"),
    )
    op.drop_index("uq_reports_pending_pair", table_name="reports")
    op.drop_index("uq_reports_pending_group_pair", table_name="reports")
    op.execute("ALTER TABLE reports ALTER COLUMN status DROP DEFAULT")
    op.execute("ALTER TYPE report_status RENAME TO report_status_with_closed")
    op.execute("CREATE TYPE report_status AS ENUM ('pending','dismissed','banned')")
    op.execute(
        "ALTER TABLE reports ALTER COLUMN status TYPE report_status "
        "USING status::text::report_status"
    )
    op.execute("ALTER TABLE reports ALTER COLUMN status SET DEFAULT 'pending'::report_status")
    op.execute("DROP TYPE report_status_with_closed")
    op.create_index(
        "uq_reports_pending_pair",
        "reports",
        ["reporter_id", "target_user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "uq_reports_pending_group_pair",
        "reports",
        ["reporter_id", "target_group_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending' AND target_group_id IS NOT NULL"),
    )
