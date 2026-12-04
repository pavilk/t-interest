import asyncio
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text

from app.core.db import get_outbox
from app.models import Chat, ChatMember, ChatType, GroupMember, GroupMemberRole, Message, User
from app.repositories.account import SqlAccountRepository
from app.repositories.group import SqlGroupRepository
from app.repositories.user import SqlUserRepository
from app.services.notifier import ChatCreated
from tests.repositories.test_group_transactions import prepare, service

pytestmark = pytest.mark.postgres


async def legacy_group(factory):
    gid = await prepare(factory)
    joined = datetime(2020, 1, 2, tzinfo=UTC)
    async with factory.begin() as session:
        session.add_all(
            [
                User(id=3, email="third@example.com", name="Third", password_hash="x", office_id=1),
                User(
                    id=4, email="fourth@example.com", name="Fourth", password_hash="x", office_id=1
                ),
                User(
                    id=5,
                    email="deleted@example.com",
                    name="Deleted",
                    password_hash="x",
                    is_deleted=True,
                ),
            ]
        )
        await session.flush()
        chat = Chat(type=ChatType.GROUP, group_id=gid)
        session.add(chat)
        await session.flush()
        session.add_all(
            [
                GroupMember(group_id=gid, user_id=1, role=GroupMemberRole.MEMBER, joined_at=joined),
                GroupMember(group_id=gid, user_id=3, role=GroupMemberRole.OWNER, joined_at=joined),
                ChatMember(chat_id=chat.id, user_id=1, joined_at=joined, last_read_message_id=42),
                ChatMember(chat_id=chat.id, user_id=4, joined_at=joined, last_read_message_id=43),
                ChatMember(chat_id=chat.id, user_id=5, joined_at=joined),
                Message(chat_id=chat.id, sender_id=1, text="Preserved history"),
            ]
        )
        return gid, chat.id, joined


async def test_approval_reconciles_legacy_members_without_losing_history(pg_data, settings):
    gid, cid, joined = await legacy_group(pg_data)
    async with pg_data.begin() as session:
        await service(session, settings).approve(gid, 2)
        assert [
            event for event in get_outbox(session).events if isinstance(event, ChatCreated)
        ] == [ChatCreated(chat_id=cid, user_ids=(1, 3, 4))]
    async with pg_data() as session:
        members = (
            await session.scalars(select(GroupMember).where(GroupMember.group_id == gid))
        ).all()
        assert {m.user_id: m.role for m in members} == {
            1: GroupMemberRole.OWNER,
            3: GroupMemberRole.MEMBER,
            4: GroupMemberRole.MEMBER,
        }
        assert all(m.joined_at == joined for m in members)
        chat_members = (
            await session.scalars(select(ChatMember).where(ChatMember.chat_id == cid))
        ).all()
        assert {m.user_id for m in chat_members} == {1, 3, 4}
        assert all(m.joined_at == joined for m in chat_members)
        assert {m.user_id: m.last_read_message_id for m in chat_members} == {1: 42, 3: None, 4: 43}
        assert await session.scalar(select(Chat.id).where(Chat.group_id == gid)) == cid
        assert (
            await session.scalar(select(Message.text).where(Message.chat_id == cid))
            == "Preserved history"
        )
        assert await session.scalar(text("SELECT count(*) FROM chat_members WHERE user_id=5")) == 0


@pytest.mark.parametrize("deleted_id", [3, 4])
async def test_approval_waiting_for_legacy_member_deletion_does_not_restore_them(
    pg_data, settings, monkeypatch, deleted_id
):
    gid, cid, _ = await legacy_group(pg_data)
    snapshot_taken = asyncio.Event()
    deletion_done = asyncio.Event()
    original = SqlGroupRepository.lock_membership_users

    async def wait_for_deletion(self, ids):
        snapshot_taken.set()
        await deletion_done.wait()
        await original(self, ids)

    monkeypatch.setattr(SqlGroupRepository, "lock_membership_users", wait_for_deletion)

    async def approve():
        async with pg_data.begin() as session:
            await service(session, settings).approve(gid, 2)

    async def delete():
        await snapshot_taken.wait()
        async with pg_data.begin() as session:
            accounts = SqlAccountRepository(session)
            await accounts.lock_groups_for_deletion(deleted_id)
            user = await SqlUserRepository(session).get_by_id_for_update(deleted_id)
            await accounts.remove_personal_data(deleted_id)
            user.is_deleted = True
            user.office_id = None
        deletion_done.set()

    await asyncio.wait_for(asyncio.gather(approve(), delete()), 20)
    async with pg_data() as session:
        assert await session.get(GroupMember, (gid, deleted_id)) is None
        assert await session.get(ChatMember, (cid, deleted_id)) is None
        assert (await session.get(GroupMember, (gid, 1))).role == GroupMemberRole.OWNER
