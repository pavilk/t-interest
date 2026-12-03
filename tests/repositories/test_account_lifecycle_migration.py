import pytest
from alembic.config import Config
from sqlalchemy import inspect, select

from alembic import command
from app.models import User

pytestmark = pytest.mark.postgres


async def test_account_migration_roundtrip_and_tombstone_guard(pg_factory):
    async with pg_factory.begin() as session:
        connection = await session.connection()

        def roundtrip(sync_connection):
            config = Config("alembic.ini")
            config.attributes["connection"] = sync_connection
            command.downgrade(config, "e2a74810c9bd")
            assert "auth_sessions" not in inspect(sync_connection).get_table_names()
            command.upgrade(config, "head")
            assert "auth_sessions" in inspect(sync_connection).get_table_names()

        await connection.run_sync(roundtrip)
        session.add(
            User(
                id=1,
                email="deleted@example.invalid",
                password_hash="disabled",
                name="Удалённый пользователь",
                office_id=None,
                is_deleted=True,
            )
        )
        await session.flush()

        def guarded_downgrade(sync_connection):
            config = Config("alembic.ini")
            config.attributes["connection"] = sync_connection
            command.downgrade(config, "e2a74810c9bd")

        with pytest.raises(RuntimeError, match="restore a backup"):
            await connection.run_sync(guarded_downgrade)
        # Earlier revisions in the downgrade chain have removed optional profile columns.
        assert await session.scalar(select(User.is_deleted).where(User.id == 1)) is True


async def test_migration_recovers_existing_group_join_dates(pg_factory):
    from datetime import UTC, datetime

    from sqlalchemy import text

    async with pg_factory.begin() as session:
        connection = await session.connection()

        def migrate_existing_data(sync_connection):
            config = Config("alembic.ini")
            config.attributes["connection"] = sync_connection
            command.downgrade(config, "e2a74810c9bd")
            for sql in [
                "INSERT INTO offices(id,city,name) VALUES (1,'Mock','Mock')",
                "INSERT INTO users(id,email,password_hash,name,office_id) "
                "VALUES (1,'mock@example.com','disabled','Mock',1)",
                "INSERT INTO groups(id,name,interest_id,created_by) "
                "SELECT 1,'Mock',min(id),1 FROM interests",
                "INSERT INTO chats(id,type,group_id) VALUES (1,'group',1)",
                "INSERT INTO group_members(group_id,user_id,role) VALUES (1,1,'owner')",
                "INSERT INTO chat_members(chat_id,user_id,joined_at) "
                "VALUES (1,1,'2020-01-01T00:00:00Z')",
            ]:
                sync_connection.execute(text(sql))
            command.upgrade(config, "head")
            return sync_connection.scalar(
                text("SELECT joined_at FROM group_members WHERE group_id=1 AND user_id=1")
            )

        joined_at = await connection.run_sync(migrate_existing_data)
        assert joined_at == datetime(2020, 1, 1, tzinfo=UTC)
