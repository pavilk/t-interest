"""Store additional group interests."""

import sqlalchemy as sa

from alembic import op

revision = "3bf31c2af416"
down_revision = "1cd239c7355e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "group_additional_interests",
        sa.Column(
            "group_id",
            sa.Integer(),
            sa.ForeignKey("groups.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("interest_id", sa.Integer(), sa.ForeignKey("interests.id"), primary_key=True),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM group_additional_interests LIMIT 1")):
        raise RuntimeError("Cannot downgrade while groups have additional interests")
    op.drop_table("group_additional_interests")
