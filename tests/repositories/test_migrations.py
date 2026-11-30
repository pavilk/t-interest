import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect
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
    from sqlalchemy import text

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
