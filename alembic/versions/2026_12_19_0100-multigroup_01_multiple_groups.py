"""Allow multiple active groups per primary interest."""

import sqlalchemy as sa

from alembic import op

revision = "multigroup_01"
down_revision = "7da19c4f2e60"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("uq_groups_active_interest", table_name="groups")
    op.create_index(
        "ix_groups_active_interest",
        "groups",
        ["interest_id"],
        postgresql_where=sa.text("status IN ('pending', 'approved')"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    # Prevent writes between the duplicate check and restoring the unique index.
    bind.execute(sa.text("LOCK TABLE groups IN ACCESS EXCLUSIVE MODE"))
    if bind.scalar(
        sa.text(
            "SELECT 1 FROM groups WHERE status IN ('pending', 'approved') "
            "GROUP BY interest_id HAVING count(*) > 1 LIMIT 1"
        )
    ):
        raise RuntimeError("Cannot downgrade with multiple active groups for one interest")

    op.drop_index("ix_groups_active_interest", table_name="groups")
    op.create_index(
        "uq_groups_active_interest",
        "groups",
        ["interest_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'approved')"),
    )
