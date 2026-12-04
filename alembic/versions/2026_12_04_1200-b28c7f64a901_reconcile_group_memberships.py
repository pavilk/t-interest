"""Reconcile approved group and chat memberships before exposing groups API.

Revision ID: b28c7f64a901
Revises: 4ea6b079d213

Stop the entire API (HTTP and WebSocket) before upgrading. Existing chat IDs,
messages and read markers are retained. Deleted users' links are ignored.
"""

import sqlalchemy as sa

from alembic import op

revision = "b28c7f64a901"
down_revision = "4ea6b079d213"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    # Account deletion also locks groups before users. Quiescence prevents new
    # memberships arriving after these locks have been acquired.
    connection.execute(
        sa.text("SELECT id FROM groups WHERE status = 'approved' ORDER BY id FOR UPDATE")
    ).all()
    connection.execute(sa.text("SELECT id FROM users ORDER BY id FOR UPDATE")).all()
    conflict = connection.scalar(
        sa.text("""
            SELECT gm.group_id FROM group_members gm
            JOIN groups g ON g.id = gm.group_id
            JOIN users u ON u.id = gm.user_id
            WHERE g.status = 'approved' AND gm.role = 'owner' AND NOT u.is_deleted
            GROUP BY gm.group_id HAVING count(*) > 1 LIMIT 1
        """)
    )
    if conflict is not None:
        raise RuntimeError("Cannot reconcile groups: multiple active owners; inspect memberships")

    connection.execute(
        sa.text("""
            INSERT INTO chats (type, group_id, created_at)
            SELECT 'group', g.id, g.created_at FROM groups g
            WHERE g.status = 'approved'
            ON CONFLICT (group_id) DO NOTHING
        """)
    )
    # Group membership is authoritative where both links already exist.
    # Never overwrite last_read_message_id.
    connection.execute(
        sa.text("""
            INSERT INTO chat_members (chat_id, user_id, joined_at)
            SELECT c.id, gm.user_id, gm.joined_at FROM group_members gm
            JOIN groups g ON g.id = gm.group_id
            JOIN chats c ON c.group_id = g.id
            JOIN users u ON u.id = gm.user_id
            WHERE g.status = 'approved' AND NOT u.is_deleted
            ON CONFLICT (chat_id, user_id)
            DO UPDATE SET joined_at = EXCLUDED.joined_at
        """)
    )
    connection.execute(
        sa.text("""
            INSERT INTO group_members (group_id, user_id, joined_at, role)
            SELECT c.group_id, cm.user_id, cm.joined_at, 'member'
            FROM chat_members cm
            JOIN chats c ON c.id = cm.chat_id
            JOIN groups g ON g.id = c.group_id
            JOIN users u ON u.id = cm.user_id
            WHERE g.status = 'approved' AND NOT u.is_deleted
            ON CONFLICT (group_id, user_id) DO NOTHING
        """)
    )
    # Preserve an existing active owner. Otherwise prefer the historical creator
    # only when they are actually a member, then oldest active member and ID.
    connection.execute(
        sa.text("""
            WITH candidates AS (
                SELECT gm.group_id, gm.user_id,
                       row_number() OVER (
                           PARTITION BY gm.group_id
                           ORDER BY (gm.user_id = g.created_by) DESC,
                                    gm.joined_at, gm.user_id
                       ) AS priority
                FROM group_members gm
                JOIN groups g ON g.id = gm.group_id
                JOIN users u ON u.id = gm.user_id
                WHERE g.status = 'approved' AND NOT u.is_deleted
                  AND NOT EXISTS (
                      SELECT 1 FROM group_members owner
                      JOIN users ou ON ou.id = owner.user_id
                      WHERE owner.group_id = g.id AND owner.role = 'owner'
                            AND NOT ou.is_deleted
                  )
            )
            UPDATE group_members gm SET role = 'owner'
            FROM candidates c
            WHERE c.priority = 1 AND gm.group_id = c.group_id AND gm.user_id = c.user_id
        """)
    )


def downgrade() -> None:
    # The preceding schema supports these links. Their provenance cannot be
    # recovered safely, so keep reconciled data rather than revoke membership.
    pass
