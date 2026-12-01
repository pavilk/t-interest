import asyncio
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.core.db as db
from app.core.config import Settings
from app.core.db import get_outbox, session_scope
from app.core.errors import UnauthorizedError
from app.repositories.office import SqlOfficeRepository
from app.repositories.user import SqlUserRepository
from app.services.identity import IdentityService
from app.services.notifier import SessionRevoked
from tests.postgres import populate
from tests.tokens import create_token

pytestmark = pytest.mark.postgres


def identity(session: AsyncSession, settings: Settings) -> IdentityService:
    return IdentityService(
        SqlUserRepository(session),
        SqlOfficeRepository(session),
        settings,
        events=get_outbox(session),
    )


class Recorder:
    def __init__(self):
        self.events = []

    def publish(self, event):
        self.events.append(event)


@pytest.mark.parametrize("rollback", [False, True])
async def test_logout_event_and_revocation_commit_together(
    pg_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    rollback: bool,
) -> None:
    await populate(pg_factory)
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_factory)
    recorder = Recorder()
    try:
        async with session_scope(recorder) as session:
            await identity(session, settings).logout(create_token(1, "access", settings))
            assert recorder.events == []
            async with pg_factory() as observer:
                await identity(observer, settings).authenticate_access(
                    create_token(1, "access", settings)
                )
            if rollback:
                raise RuntimeError("abort")
    except RuntimeError:
        if not rollback:
            raise
    assert recorder.events == ([] if rollback else [SessionRevoked(1, UUID(int=1))])
    async with pg_factory() as observer:
        service = identity(observer, settings)
        if rollback:
            await service.authenticate_access(create_token(1, "access", settings))
        else:
            with pytest.raises(UnauthorizedError):
                await service.authenticate_access(create_token(1, "access", settings))


@pytest.mark.parametrize("first", ["refresh", "logout"])
async def test_refresh_logout_race_never_resurrects_session(
    pg_factory: async_sessionmaker[AsyncSession],
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
) -> None:
    await populate(pg_factory)
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_factory)
    ready = asyncio.Event()
    access = create_token(1, "access", settings)
    refresh = create_token(1, "refresh", settings)

    async def competing():
        async with session_scope() as session:
            ready.set()
            service = identity(session, settings)
            if first == "refresh":
                await service.logout(access)
                return None
            try:
                return await service.refresh(refresh)
            except UnauthorizedError:
                return None

    async with session_scope() as session:
        service = identity(session, settings)
        if first == "refresh":
            pair = await service.refresh(refresh)
        else:
            await service.logout(access)
        task = asyncio.create_task(competing())
        await asyncio.wait_for(ready.wait(), 3)
        await asyncio.sleep(0.05)
        assert not task.done()
    result = await asyncio.wait_for(task, 5)
    assert result is None
    async with pg_factory() as session:
        service = identity(session, settings)
        with pytest.raises(UnauthorizedError):
            await service.refresh(refresh)
        if first == "refresh":
            with pytest.raises(UnauthorizedError):
                await service.authenticate_access(pair.access_token)
            with pytest.raises(UnauthorizedError):
                await service.refresh(pair.refresh_token)
