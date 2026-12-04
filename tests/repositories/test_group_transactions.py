import asyncio

import pytest
from sqlalchemy import select, text

from app.core.db import get_outbox
from app.core.errors import ConflictError, NotFoundError
from app.core.rate_limit import TokenBucketLimiter
from app.models import Group, GroupMember, GroupStatus
from app.repositories.account import SqlAccountRepository
from app.repositories.chat import SqlChatRepository
from app.repositories.group import SqlGroupRepository
from app.repositories.interest import SqlInterestRepository
from app.repositories.user import SqlUserRepository
from app.services.chat import ChatService
from app.services.groups import GroupService
from tests.postgres import survey_service

pytestmark = pytest.mark.postgres


def service(session, settings):
    return GroupService(
        SqlGroupRepository(session),
        SqlInterestRepository(session),
        SqlUserRepository(session),
        ChatService(SqlChatRepository(session), get_outbox(session), TokenBucketLimiter(100, 100)),
        survey_service(session, settings),
    )


async def prepare(factory):
    async with factory.begin() as session:
        await session.execute(text("UPDATE users SET survey_completed=true"))
        await session.execute(text("UPDATE users SET role='moderator' WHERE id=2"))
        group = Group(name="Test", interest_id=11, created_by=1, status=GroupStatus.PENDING)
        session.add(group)
        await session.flush()
        return group.id


async def test_competing_approvals_and_joins_have_one_winner(pg_data, settings):
    gid = await prepare(pg_data)

    async def approve():
        async with pg_data.begin() as session:
            return await service(session, settings).approve(gid, 2)

    result = await asyncio.wait_for(
        asyncio.gather(approve(), approve(), return_exceptions=True), 20
    )
    errors = [r for r in result if isinstance(r, Exception)]
    assert len(errors) == 1 and isinstance(errors[0], ConflictError)
    assert errors[0].code == "not_pending"

    async def join():
        async with pg_data.begin() as session:
            return await service(session, settings).join(gid, 2)

    result = await asyncio.wait_for(asyncio.gather(join(), join(), return_exceptions=True), 20)
    errors = [r for r in result if isinstance(r, Exception)]
    assert len(errors) == 1 and isinstance(errors[0], ConflictError)
    assert errors[0].code == "already_member"
    async with pg_data() as session:
        assert (
            await session.scalar(
                text("SELECT count(*) FROM chats WHERE group_id=:gid"), {"gid": gid}
            )
            == 1
        )
        assert len((await session.scalars(select(GroupMember))).all()) == 2


async def test_approval_chat_failure_rolls_back_group_interest_and_membership(
    pg_data, settings, monkeypatch
):
    gid = await prepare(pg_data)
    async with pg_data.begin() as session:
        await session.execute(text("UPDATE interests SET is_approved=false WHERE id=11"))
    original = ChatService.create_group_chat

    async def fail(self, group_id, member_ids, **kwargs):
        await original(self, group_id, member_ids, **kwargs)
        raise RuntimeError("Injected chat failure")

    monkeypatch.setattr(ChatService, "create_group_chat", fail)
    with pytest.raises(RuntimeError, match="Injected"):
        async with pg_data.begin() as session:
            await service(session, settings).approve(gid, 2)
    async with pg_data() as session:
        assert (await session.get(Group, gid)).status == GroupStatus.PENDING
        assert await session.scalar(text("SELECT is_approved FROM interests WHERE id=11")) is False
        assert await session.scalar(text("SELECT count(*) FROM group_members")) == 0
        assert (
            await session.scalar(
                text("SELECT count(*) FROM chats WHERE group_id=:gid"), {"gid": gid}
            )
            == 0
        )


@pytest.mark.parametrize("action", ["approve", "join"])
async def test_account_deletion_racing_membership_does_not_restore_deleted_user(
    pg_data, settings, action
):
    gid = await prepare(pg_data)
    uid = 1 if action == "approve" else 2
    if action == "join":
        async with pg_data.begin() as session:
            await service(session, settings).approve(gid, 2)

    async def mutate():
        async with pg_data.begin() as session:
            groups = service(session, settings)
            if action == "approve":
                return await groups.approve(gid, 2)
            return await groups.join(gid, uid)

    async def delete():
        async with pg_data.begin() as session:
            accounts = SqlAccountRepository(session)
            await accounts.lock_groups_for_deletion(uid)
            user = await SqlUserRepository(session).get_by_id_for_update(uid)
            await accounts.remove_personal_data(uid)
            user.is_deleted = True
            user.office_id = None
            user.survey_completed = False

    result = await asyncio.wait_for(asyncio.gather(mutate(), delete(), return_exceptions=True), 20)
    assert result[1] is None
    if isinstance(result[0], Exception):
        assert isinstance(result[0], (ConflictError, NotFoundError))
        assert result[0].code in ("author_deleted", "user_not_found")
    async with pg_data() as session:
        assert (
            await session.scalar(
                text("SELECT count(*) FROM group_members WHERE user_id=:uid"), {"uid": uid}
            )
            == 0
        )
        assert (
            await session.scalar(
                text("SELECT count(*) FROM chat_members WHERE user_id=:uid"), {"uid": uid}
            )
            == 0
        )
