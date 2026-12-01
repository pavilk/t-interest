"""Optional profile details and age visibility."""

import sqlalchemy as sa

from alembic import op

revision = "a739f6d21c08"
down_revision = "f317b084a6d2"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("last_name", sa.String(100), nullable=True))
    op.add_column("users", sa.Column("position", sa.String(200), nullable=True))
    op.add_column("users", sa.Column("age", sa.Integer(), nullable=True))
    op.add_column(
        "users", sa.Column("show_age", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.create_check_constraint("age_range", "users", "age BETWEEN 1 AND 120")


def downgrade():
    op.drop_constraint(op.f("ck_users_age_range"), "users", type_="check")
    for column in ("show_age", "age", "position", "last_name"):
        op.drop_column("users", column)
