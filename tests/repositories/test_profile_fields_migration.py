import pytest
from alembic.config import Config
from sqlalchemy import text

from alembic import command

pytestmark = pytest.mark.postgres


async def test_profile_migration_preserves_existing_users_and_hides_age(pg_factory):
    async with pg_factory.begin() as session:
        connection = await session.connection()

        def verify(sync_connection):
            config = Config("alembic.ini")
            config.attributes["connection"] = sync_connection
            command.downgrade(config, "f317b084a6d2")
            sync_connection.execute(
                text("INSERT INTO offices(id,city,name) VALUES(1,'Mock','Mock')")
            )
            sync_connection.execute(
                text(
                    "INSERT INTO users(id,email,password_hash,name,office_id) "
                    "VALUES(1,'fictional@example.com','unused','Mock',1)"
                )
            )
            command.upgrade(config, "head")
            row = sync_connection.execute(
                text("SELECT name,last_name,position,age,show_age FROM users WHERE id=1")
            ).one()
            assert tuple(row) == ("Mock", None, None, None, False)

        await connection.run_sync(verify)
