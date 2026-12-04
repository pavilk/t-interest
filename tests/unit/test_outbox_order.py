import asyncio

import pytest

import app.core.db as db


async def test_commit_and_publication_cannot_be_overtaken(monkeypatch: pytest.MonkeyPatch):
    release = asyncio.Event()
    events = []

    class Session:
        def __init__(self, pause):
            self.info = {}
            self.pause = pause
            self.flushed = asyncio.Event()
            self.committed = asyncio.Event()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def flush(self):
            self.flushed.set()

        async def commit(self):
            await self.flush()
            # COMMIT has reached PostgreSQL, but its response is delayed.
            self.committed.set()
            if self.pause:
                await release.wait()

        async def rollback(self):
            raise AssertionError("Unexpected rollback")

    class Publisher:
        def publish(self, event):
            events.append(event)

    first, second = Session(True), Session(False)
    sessions = iter([first, second])
    monkeypatch.setattr(db, "get_session_factory", lambda: lambda: next(sessions))

    async def transaction(event):
        async with db.session_scope(Publisher()) as session:
            db.get_outbox(session).add(event)

    sender = asyncio.create_task(transaction("message"))
    await asyncio.wait_for(first.committed.wait(), 2)
    leaver = asyncio.create_task(transaction("removed"))
    try:
        # All SQL writes must be flushed before waiting for publication order.
        await asyncio.wait_for(second.flushed.wait(), 2)
        assert not second.committed.is_set()
        assert events == []
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(sender, leaver), 2)
    assert events == ["message", "removed"]
