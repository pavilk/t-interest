import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from alembic import command
from app.models import Base

pytestmark = pytest.mark.postgres


async def test_migrations_match_models_and_round_trip(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory() as session:
        connection = await session.connection()

        def verify(sync_connection):
            assert (
                compare_metadata(MigrationContext.configure(sync_connection), Base.metadata) == []
            )
            config = Config("alembic.ini")
            config.attributes["connection"] = sync_connection
            command.downgrade(config, "base")
            assert inspect(sync_connection).get_enums() == []
            command.upgrade(config, "head")
            assert (
                compare_metadata(MigrationContext.configure(sync_connection), Base.metadata) == []
            )

        await connection.run_sync(verify)


async def test_system_messages_migration_preserves_history_and_guards_downgrade(
    pg_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_factory.begin() as session:
        connection = await session.connection()

        def verify(sync_connection):
            config = Config("alembic.ini")
            config.attributes["connection"] = sync_connection
            command.downgrade(config, "83f35a20de71")
            sync_connection.execute(
                text("INSERT INTO offices (id, city, name) VALUES (1, 'Test', 'Test')")
            )
            sync_connection.execute(
                text("""
                INSERT INTO users (id, email, password_hash, name, office_id)
                VALUES (1, 'test@example.com', 'unused', 'Test', 1)
            """)
            )
            sync_connection.execute(
                text("INSERT INTO chats (id, type, direct_key) VALUES (1, 'direct', '1:2')")
            )
            sync_connection.execute(
                text("INSERT INTO messages (chat_id, sender_id, text) VALUES (1, 1, 'hello')")
            )
            command.upgrade(config, "head")
            assert sync_connection.scalar(text("SELECT count(*) FROM messages")) == 1
            assert sync_connection.scalar(text("SELECT sender_id FROM messages")) == 1
            command.downgrade(config, "83f35a20de71")
            command.upgrade(config, "head")
            sync_connection.execute(
                text("INSERT INTO messages (chat_id, text) VALUES (1, 'welcome')")
            )
            with pytest.raises(RuntimeError, match="system messages exist"):
                command.downgrade(config, "83f35a20de71")
            assert sync_connection.scalar(text("SELECT count(*) FROM messages")) == 2
            assert (
                sync_connection.scalar(text("SELECT version_num FROM alembic_version"))
                == "d730e1a29c84"
            )

        await connection.run_sync(verify)


@pytest.mark.parametrize("duplicate_status", ["pending", "approved"])
async def test_multiple_groups_migration_preserves_chats_and_guards_downgrade(
    pg_data: async_sessionmaker[AsyncSession], duplicate_status: str
) -> None:
    async with pg_data.begin() as session:
        connection = await session.connection()

        def verify(sync_connection):
            config = Config("alembic.ini")
            config.attributes["connection"] = sync_connection
            command.downgrade(config, "7da19c4f2e60")
            sync_connection.execute(
                text(
                    "INSERT INTO groups(id,name,interest_id,created_by,status) "
                    "VALUES (1,'Original',11,1,'approved')"
                )
            )
            sync_connection.execute(
                text("INSERT INTO chats(id,type,group_id) VALUES (1,'group',1)")
            )
            sync_connection.execute(
                text(
                    "INSERT INTO messages(id,chat_id,sender_id,text) "
                    "VALUES (1,1,1,'Original history')"
                )
            )

            def index(name: str):
                return next(
                    i for i in inspect(sync_connection).get_indexes("groups") if i["name"] == name
                )

            command.upgrade(config, "multigroup_01")
            assert index("ix_groups_active_interest")["unique"] is False
            command.downgrade(config, "7da19c4f2e60")
            assert index("uq_groups_active_interest")["unique"] is True
            command.upgrade(config, "multigroup_01")
            sync_connection.execute(
                text(
                    "INSERT INTO groups(id,name,interest_id,created_by,status) "
                    "VALUES (2,'Second',11,1,cast(:status as group_status))"
                ),
                {"status": duplicate_status},
            )
            if duplicate_status == "approved":
                sync_connection.execute(
                    text("INSERT INTO chats(id,type,group_id) VALUES (2,'group',2)")
                )
                sync_connection.execute(
                    text(
                        "INSERT INTO messages(id,chat_id,sender_id,text) "
                        "VALUES (2,2,1,'Separate history')"
                    )
                )

            with pytest.raises(RuntimeError, match="multiple active groups"):
                command.downgrade(config, "7da19c4f2e60")
            assert (
                sync_connection.scalar(text("SELECT version_num FROM alembic_version"))
                == "multigroup_01"
            )
            assert index("ix_groups_active_interest")["unique"] is False
            assert sync_connection.execute(
                text("SELECT id, name FROM groups ORDER BY id")
            ).all() == [(1, "Original"), (2, "Second")]
            expected_chats = [(1, 1)]
            expected_messages = [(1, 1, "Original history")]
            if duplicate_status == "approved":
                expected_chats.append((2, 2))
                expected_messages.append((2, 2, "Separate history"))
            assert (
                sync_connection.execute(text("SELECT id,group_id FROM chats ORDER BY id")).all()
                == expected_chats
            )
            assert (
                sync_connection.execute(
                    text("SELECT id,chat_id,text FROM messages ORDER BY id")
                ).all()
                == expected_messages
            )

        await connection.run_sync(verify)
