"""User avatar gallery stored in the company database."""

import sqlalchemy as sa

from alembic import op

revision = "e2a74810c9bd"
down_revision = "d730e1a29c84"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "avatars",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("image", sa.LargeBinary(), nullable=False),
        sa.Column("is_current", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_avatars_user_id", "avatars", ["user_id"])
    op.create_index(
        "uq_avatars_current",
        "avatars",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_current"),
    )


def downgrade():
    # Serialize the guard and table removal with in-flight uploads.
    op.execute("LOCK TABLE avatars IN ACCESS EXCLUSIVE MODE")
    connection = op.get_bind()
    if connection.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM avatars)")):
        raise RuntimeError("Avatar data exists: restore a backup to downgrade")
    op.drop_table("avatars")
