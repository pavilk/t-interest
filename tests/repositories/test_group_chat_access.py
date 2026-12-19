import asyncio

import pytest
from sqlalchemy import text

import app.core.db as db
from app.core.db import get_outbox, session_scope
from app.core.errors import NotFoundError
from app.models import Chat, ChatMember, ChatType, GroupStatus
from app.repositories.chat import SqlChatRepository
from app.services.chat import ChatService
from app.services.notifier import ChatChanged, ChatRemoved, MessageCreated
from tests.fakes.repositories import FakeRateLimiter
from tests.repositories.test_group_transactions import prepare, service

pytestmark = pytest.mark.postgres


def chat_service(session):
    return ChatService(SqlChatRepository(session), get_outbox(session), FakeRateLimiter())


@pytest.mark.parametrize("status", [GroupStatus.PENDING, GroupStatus.REJECTED])
async def test_legacy_hidden_group_chat_is_inaccessible(pg_data, settings, status):
    gid = await prepare(pg_data)
    async with pg_data.begin() as session:
        await session.execute(
            text("UPDATE groups SET status=:status WHERE id=:gid"),
            {"status": status.value, "gid": gid},
        )
        chat = Chat(type=ChatType.GROUP, group_id=gid)
        session.add(chat)
        await session.flush()
        session.add(ChatMember(chat_id=chat.id, user_id=1))
        cid = chat.id

    async with pg_data.begin() as session:
        chats = chat_service(session)
        assert await chats.list_chats(1) == []
        for request in (
            chats.get_chat(1, cid),
            chats.get_messages(1, cid, before_id=None, after_id=None, limit=20),
            chats.send_message(1, cid, "Hidden", None),
            chats.mark_read(1, cid, 1),
        ):
            with pytest.raises(NotFoundError) as error:
                await request
            assert error.value.code == "chat_not_found"


async def test_leave_waits_for_inflight_send_before_removing_recipient(
    pg_data, settings, monkeypatch
):
    gid = await prepare(pg_data)
    async with pg_data.begin() as session:
        await service(session, settings).approve(gid, 2)
        cid = await service(session, settings).join(gid, 2)
    monkeypatch.setattr(db, "get_session_factory", lambda: pg_data)

    class Recorder:
        def __init__(self):
            self.events = []

        def publish(self, event):
            self.events.append(event)

    recorder = Recorder()
    sent = asyncio.Event()
    release = asyncio.Event()
    leaver_pid = asyncio.Future()

    async def send():
        async with session_scope(recorder) as session:
            await chat_service(session).send_message(1, cid, "Before leave", None)
            sent.set()
            await release.wait()

    async def leave():
        async with session_scope(recorder) as session:
            leaver_pid.set_result(await session.scalar(text("SELECT pg_backend_pid()")))
            await service(session, settings).leave(gid, 2)

    sender = asyncio.create_task(send())
    await asyncio.wait_for(sent.wait(), 10)
    leaver = asyncio.create_task(leave())
    pid = await leaver_pid
    blocked = False
    try:
        async with asyncio.timeout(10), pg_data() as observer:
            while not leaver.done():
                blocked = bool(
                    await observer.scalar(
                        text("SELECT cardinality(pg_blocking_pids(:pid)) > 0"), {"pid": pid}
                    )
                )
                if blocked:
                    break
        assert blocked, "leave must wait for the sender's chat lock"
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(sender, leaver), 10)

    assert [type(event) for event in recorder.events] == [MessageCreated, ChatRemoved, ChatChanged]
    assert recorder.events[0].recipient_ids == (1, 2)
    assert recorder.events[2].user_ids == (1,)
    async with session_scope(recorder) as session:
        await chat_service(session).send_message(1, cid, "After leave", None)
    assert recorder.events[-1].recipient_ids == (1,)
