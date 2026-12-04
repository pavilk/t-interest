"""Reconcile real legacy links without rewriting chat history or read markers."""

from collections.abc import AsyncIterator

import pytest
from alembic.config import Config
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alembic import command

pytestmark = pytest.mark.postgres
OLD_HEAD = "4ea6b079d213"


def _legacy(connection: Connection) -> Config:
    config = Config("alembic.ini")
    config.attributes["connection"] = connection
    command.downgrade(config, OLD_HEAD)
    connection.execute(text("INSERT INTO offices (id, city, name) VALUES (1, 'Test', 'Test')"))
    connection.execute(
        text("""
        INSERT INTO users (id, email, password_hash, name, office_id, is_deleted)
        SELECT n, 'migration' || n || '@example.com', 'unused', 'Test', 1, n = 7
        FROM generate_series(1, 7) AS n
    """)
    )
    connection.execute(
        text("""
        INSERT INTO interests (id, name) SELECT 9000 + n, 'Migration ' || n
        FROM generate_series(1, 7) AS n
    """)
    )
    connection.execute(
        text("""
        INSERT INTO groups (id, name, interest_id, created_by, status)
        SELECT n, 'Migration ' || n, 9000 + n, 1,
               CASE WHEN n = 7 THEN 'pending'::group_status ELSE 'approved'::group_status END
        FROM generate_series(1, 7) AS n
    """)
    )
    return config


async def test_reconciles_legacy_memberships_and_preserves_chat_data(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory.begin() as session:
        connection = await session.connection()

        def verify(connection: Connection) -> None:
            config = _legacy(connection)
            connection.execute(
                text("""
                INSERT INTO chats (type, group_id) VALUES ('group', 1), ('group', 2),
                    ('group', 4), ('group', 7)
            """)
            )
            connection.execute(
                text("""
                INSERT INTO group_members (group_id, user_id, role, joined_at) VALUES
                    (1, 1, 'member', '2020-01-03Z'),
                    (1, 2, 'owner', '2020-01-02Z'),
                    (1, 3, 'member', '2020-01-01Z'),
                    (2, 1, 'member', '2020-02-02Z'),
                    (2, 2, 'member', '2020-02-01Z'),
                    (3, 3, 'member', '2020-03-01Z'),
                    (3, 2, 'member', '2020-03-01Z'),
                    (5, 7, 'owner', '2020-05-01Z'),
                    (7, 2, 'member', '2020-07-01Z')
            """)
            )
            connection.execute(
                text("""
                INSERT INTO chat_members (chat_id, user_id, joined_at, last_read_message_id)
                SELECT id, 2, '2021-01-01Z'::timestamptz, 12345 FROM chats WHERE group_id = 1
                UNION ALL SELECT id, 4, '2020-01-04Z', 45678 FROM chats WHERE group_id = 1
                UNION ALL SELECT id, 3, '2020-04-03Z', NULL FROM chats WHERE group_id = 4
                UNION ALL SELECT id, 7, '2020-04-01Z', NULL FROM chats WHERE group_id = 4
            """)
            )
            connection.execute(
                text("""
                INSERT INTO messages (chat_id, sender_id, text)
                SELECT id, 2, 'Preserved history' FROM chats WHERE group_id = 1
            """)
            )
            old_chat = connection.scalar(text("SELECT id FROM chats WHERE group_id = 1"))
            for _ in range(2):
                command.upgrade(config, "head")
                assert (
                    connection.scalar(text("SELECT id FROM chats WHERE group_id = 1")) == old_chat
                )
                assert connection.scalar(text("SELECT text FROM messages")) == "Preserved history"
                owners = connection.execute(
                    text("""
                    SELECT gm.group_id, gm.user_id FROM group_members gm
                    JOIN users u ON u.id = gm.user_id
                    WHERE gm.role = 'owner' AND NOT u.is_deleted ORDER BY gm.group_id
                """)
                ).all()
                assert owners == [(1, 2), (2, 1), (3, 2), (4, 3)]
                assert connection.scalar(text("SELECT count(*) FROM chats")) == 7
                assert (
                    connection.scalar(
                        text(
                            "SELECT count(*) FROM group_members WHERE group_id = 4 AND user_id = 7"
                        )
                    )
                    == 0
                )
                assert (
                    connection.scalar(
                        text(
                            "SELECT count(*) FROM chat_members cm "
                            "JOIN chats c ON c.id = cm.chat_id WHERE c.group_id = 5"
                        )
                    )
                    == 0
                )
                assert (
                    connection.scalar(text("SELECT count(*) FROM group_members WHERE group_id = 1"))
                    == 4
                )
                assert (
                    connection.scalar(text("SELECT count(*) FROM group_members WHERE group_id = 6"))
                    == 0
                )
                assert (
                    connection.scalar(
                        text(
                            "SELECT count(*) FROM chat_members cm "
                            "JOIN chats c ON c.id = cm.chat_id WHERE c.group_id = 7"
                        )
                    )
                    == 0
                )
                dates = connection.execute(
                    text("""
                    SELECT gm.user_id, gm.joined_at = cm.joined_at, cm.last_read_message_id
                    FROM group_members gm JOIN chats c ON c.group_id = gm.group_id
                    JOIN chat_members cm ON cm.chat_id = c.id AND cm.user_id = gm.user_id
                    WHERE gm.group_id = 1 ORDER BY gm.user_id
                """)
                ).all()
                assert dates == [
                    (1, True, None),
                    (2, True, 12345),
                    (3, True, None),
                    (4, True, 45678),
                ]
                assert (
                    connection.scalar(
                        text(
                            "SELECT joined_at::text FROM group_members "
                            "WHERE group_id = 1 AND user_id = 4"
                        )
                    )
                    == "2020-01-04 00:00:00+00"
                )
                assert (
                    connection.scalar(
                        text(
                            "SELECT count(*) FROM group_members WHERE group_id = 4 AND user_id = 1"
                        )
                    )
                    == 0
                )
                command.downgrade(config, OLD_HEAD)

        await connection.run_sync(verify)


async def test_demo_seed_repeats_with_both_memberships_and_owner(
    pg_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import asynccontextmanager

    from seeds import demo_chat

    @asynccontextmanager
    async def scope() -> AsyncIterator[AsyncSession]:
        async with pg_factory.begin() as session:
            yield session

    monkeypatch.setattr(demo_chat, "session_scope", scope)
    await demo_chat.main()
    await demo_chat.main()
    async with pg_factory() as session:
        assert await session.scalar(text("SELECT count(*) FROM groups")) == 1
        assert await session.scalar(text("SELECT count(*) FROM group_members")) == 3
        assert (
            await session.scalar(text("SELECT count(*) FROM group_members WHERE role = 'owner'"))
            == 1
        )
        assert await session.scalar(text("SELECT count(*) FROM chats")) == 2
        assert await session.scalar(text("SELECT count(*) FROM chat_members")) == 5


async def test_multiple_active_owners_abort_without_partial_reconciliation(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory.begin() as session:
        connection = await session.connection()

        def verify(connection: Connection) -> None:
            config = _legacy(connection)
            connection.execute(
                text("""
                INSERT INTO group_members (group_id, user_id, role)
                VALUES (1, 1, 'owner'), (1, 2, 'owner')
            """)
            )
            with pytest.raises(RuntimeError, match="multiple active owners"):
                with connection.begin_nested():
                    command.upgrade(config, "head")
            assert connection.scalar(text("SELECT count(*) FROM chats")) == 0
            assert connection.scalar(text("SELECT version_num FROM alembic_version")) == OLD_HEAD

        await connection.run_sync(verify)
