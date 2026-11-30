import asyncio

import pytest
from sqlalchemy import select

from app.core.errors import ConflictError
from app.models import Avatar
from app.repositories.avatar import SqlAvatarRepository
from app.repositories.user import SqlUserRepository
from app.services.avatar import AvatarService

pytestmark = pytest.mark.postgres


async def test_avatar_storage_concurrency_and_rollback(pg_data):
    async def upload():
        async with pg_data.begin() as session:
            service = AvatarService(SqlAvatarRepository(session), SqlUserRepository(session))
            return await service.upload(1, b"processed-image")

    results = await asyncio.gather(*(upload() for _ in range(21)), return_exceptions=True)
    assert sum(isinstance(r, ConflictError) for r in results) == 1
    assert all(not isinstance(r, Exception) or isinstance(r, ConflictError) for r in results)
    async with pg_data() as session:
        service = AvatarService(SqlAvatarRepository(session), SqlUserRepository(session))
        gallery = await service.gallery(1)
        assert gallery.current_avatar is not None
        assert len(gallery.previous_avatars) == 19
        selected = gallery.previous_avatars[0]
        await service.select(1, selected.id)
        await session.commit()
        assert (await service.current(1)).id == selected.id
        assert await service.image(selected.id) == b"processed-image"
        await service.delete(1, selected.id)
        await session.rollback()
        assert await service.image(selected.id) == b"processed-image"
        await service.delete(1, selected.id)
        await session.commit()
        assert await service.current(1) is None
        assert len((await service.gallery(1)).previous_avatars) == 19
        rows = (await session.scalars(select(Avatar))).all()
        assert not any(row.is_current for row in rows)


async def test_avatar_migration_protects_photos_and_metadata_is_deferred(pg_data):
    from alembic.config import Config
    from sqlalchemy import inspect

    from alembic import command

    async with pg_data.begin() as session:
        service = AvatarService(SqlAvatarRepository(session), SqlUserRepository(session))
        avatar = await service.upload(1, b"processed-image")
    async with pg_data.begin() as session:
        repo = SqlAvatarRepository(session)
        rows = await repo.list_for_user(1)
        assert "image" in inspect(rows[0]).unloaded
        connection = await session.connection()

        def downgrade(sync_connection):
            config = Config("alembic.ini")
            config.attributes["connection"] = sync_connection
            command.downgrade(config, "d730e1a29c84")

        with pytest.raises(RuntimeError, match="restore a backup"):
            await connection.run_sync(downgrade)
        assert await repo.get_image(avatar.id) == b"processed-image"


async def test_downgrade_waits_for_upload_before_checking_for_photos(pg_data):
    from contextlib import suppress

    from alembic.config import Config
    from sqlalchemy import text

    from alembic import command

    async with pg_data() as uploading, pg_data() as observer:
        service = AvatarService(SqlAvatarRepository(uploading), SqlUserRepository(uploading))
        avatar = await service.upload(1, b"processed-image")
        started = asyncio.Event()
        downgrade_pid = None

        async def downgrade():
            nonlocal downgrade_pid
            async with pg_data.begin() as session:
                downgrade_pid = await session.scalar(text("SELECT pg_backend_pid()"))
                connection = await session.connection()
                started.set()

                def migrate(sync_connection):
                    config = Config("alembic.ini")
                    config.attributes["connection"] = sync_connection
                    command.downgrade(config, "d730e1a29c84")

                await connection.run_sync(migrate)

        async def waiting_query():
            await started.wait()
            while True:
                query = await observer.scalar(
                    text(
                        "SELECT query FROM pg_stat_activity "
                        "WHERE pid=:pid AND wait_event_type='Lock'"
                    ),
                    {"pid": downgrade_pid},
                )
                await observer.rollback()  # refresh the statistics snapshot
                if query:
                    return query
                await asyncio.sleep(0.01)

        task = asyncio.create_task(downgrade())
        try:
            await asyncio.wait_for(waiting_query(), timeout=10)
            await uploading.commit()
            with pytest.raises(RuntimeError, match="restore a backup"):
                await asyncio.wait_for(task, timeout=10)
            assert await SqlAvatarRepository(observer).get_image(avatar.id) == b"processed-image"
        finally:
            await uploading.rollback()
            if not task.done():
                task.cancel()
            with suppress(asyncio.CancelledError, RuntimeError):
                await task
