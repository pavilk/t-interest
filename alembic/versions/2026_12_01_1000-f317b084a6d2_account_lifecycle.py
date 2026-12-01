"""Login sessions and anonymized account tombstones."""

import sqlalchemy as sa

from alembic import op

revision = "f317b084a6d2"
down_revision = "e2a74810c9bd"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users", sa.Column("is_deleted", sa.Boolean(), server_default=sa.false(), nullable=False)
    )
    op.alter_column("users", "office_id", existing_type=sa.Integer(), nullable=True)
    op.create_check_constraint(
        "active_user_has_office", "users", "is_deleted OR office_id IS NOT NULL"
    )
    op.add_column(
        "group_members",
        sa.Column(
            "joined_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    # Reuse known join times; only memberships without chat history get migration time.
    op.execute("""
        UPDATE group_members AS gm SET joined_at = cm.joined_at
        FROM chats AS c JOIN chat_members AS cm ON cm.chat_id = c.id
        WHERE c.group_id = gm.group_id AND cm.user_id = gm.user_id
    """)
    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])


def downgrade():
    # Wait for concurrent deletion before deciding whether removing the marker is safe.
    op.execute("LOCK TABLE users IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM users WHERE is_deleted)")):
        raise RuntimeError("Deleted accounts exist: restore a backup to downgrade")
    op.drop_table("auth_sessions")
    op.drop_column("group_members", "joined_at")
    op.drop_constraint(op.f("ck_users_active_user_has_office"), "users", type_="check")
    op.alter_column("users", "office_id", existing_type=sa.Integer(), nullable=False)
    op.drop_column("users", "is_deleted")
