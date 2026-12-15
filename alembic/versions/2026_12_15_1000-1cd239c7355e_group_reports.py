"""Allow reports to target a group."""

import sqlalchemy as sa

from alembic import op

revision = "1cd239c7355e"
down_revision = "0f24b8499c71"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("reports", sa.Column("target_group_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        op.f("fk_reports_target_group_id_groups"),
        "reports",
        "groups",
        ["target_group_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.alter_column("reports", "target_user_id", existing_type=sa.Integer(), nullable=True)
    op.create_check_constraint(
        op.f("ck_reports_one_target"),
        "reports",
        "(target_user_id IS NULL) <> (target_group_id IS NULL)",
    )
    op.create_index(
        "uq_reports_pending_group_pair",
        "reports",
        ["reporter_id", "target_group_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending' AND target_group_id IS NOT NULL"),
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text("SELECT 1 FROM reports WHERE target_group_id IS NOT NULL LIMIT 1")
    ):
        raise RuntimeError("Cannot downgrade while group reports exist")
    op.drop_index("uq_reports_pending_group_pair", table_name="reports")
    op.drop_constraint(op.f("ck_reports_one_target"), "reports", type_="check")
    op.alter_column("reports", "target_user_id", existing_type=sa.Integer(), nullable=False)
    op.drop_column("reports", "target_group_id")
