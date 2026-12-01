import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_outbox
from app.core.errors import UnauthorizedError
from app.core.security import hash_password
from app.models import (
    AuthSession,
    Avatar,
    Chat,
    ChatMember,
    ChatType,
    Group,
    GroupMember,
    GroupMemberRole,
    Match,
    Message,
    Question,
    QuestionType,
    User,
    UserAnswer,
    UserInterest,
)
from app.repositories.account import SqlAccountRepository
from app.repositories.user import SqlUserRepository
from app.schemas.account import DeleteAccountRequest
from app.services.account import AccountService
from tests.repositories.conftest import MakeUser, SessionFactory, make_group

pytestmark = pytest.mark.postgres
PASSWORD = "fictional-test-password"


def service(session: AsyncSession) -> AccountService:
    return AccountService(
        SqlUserRepository(session), SqlAccountRepository(session), get_outbox(session)
    )


async def test_deletion_anonymizes_and_preserves_history(
    session: AsyncSession,
    make_user: MakeUser,
) -> None:
    owner, peer = await make_user("Owner"), await make_user("Peer")
    user = await session.get(User, owner)
    assert user is not None
    user.password_hash = hash_password(PASSWORD)
    user.about = "fictional biography"
    group_id = await make_group(session, "Deletion history", owner)
    group = await session.get(Group, group_id)
    assert group is not None
    question = Question(text="Private answer", type=QuestionType.TEXT, order=999)
    chat = Chat(type=ChatType.DIRECT, direct_key=f"{owner}:{peer}")
    session.add_all([question, chat])
    await session.flush()
    auth = AuthSession(user_id=owner, expires_at=datetime.now(UTC) + timedelta(days=1))
    message = Message(
        chat_id=chat.id, sender_id=owner, text="Fictional preserved history", client_msg_id=uuid4()
    )
    session.add_all(
        [
            auth,
            message,
            Avatar(user_id=owner, image=b"fictional-photo", is_current=True),
            UserAnswer(user_id=owner, question_id=question.id, text_value="Private survey text"),
            UserInterest(user_id=owner, interest_id=group.interest_id),
            Match(user_a_id=owner, user_b_id=peer, score=1),
            ChatMember(chat_id=chat.id, user_id=owner),
            ChatMember(chat_id=chat.id, user_id=peer),
            GroupMember(group_id=group_id, user_id=owner, role=GroupMemberRole.OWNER),
            GroupMember(group_id=group_id, user_id=peer),
        ]
    )
    await session.commit()
    old_hash, old_email, message_id, chat_id = user.password_hash, user.email, message.id, chat.id
    await service(session).delete_account(owner, DeleteAccountRequest(current_password=PASSWORD))
    await session.commit()
    await session.refresh(user)
    await session.refresh(auth)
    assert user.name == "Удалённый пользователь"
    assert user.is_deleted and not user.survey_completed
    assert user.office_id is None and user.about is None
    assert user.email != old_email and user.email.endswith("@deleted.invalid")
    assert user.password_hash != old_hash and user.role.value == "user"
    assert auth.revoked_at is not None
    for model in (Avatar, UserAnswer, UserInterest, ChatMember, GroupMember):
        assert (
            await session.scalar(
                select(func.count()).select_from(model).where(model.user_id == owner)
            )
            == 0
        )
    assert await session.scalar(select(func.count()).select_from(Match)) == 0
    preserved = await session.get(Message, message_id)
    assert preserved is not None and preserved.sender_id == owner
    assert preserved.text == "Fictional preserved history"
    assert await session.get(Chat, chat_id) is not None
    assert group.created_by == owner
    successor = await session.get(GroupMember, (group_id, peer))
    assert successor is not None and successor.role == GroupMemberRole.OWNER
    assert get_outbox(session).events[-1].user_id == owner
    assert get_outbox(session).events[-1].session_id is None


@pytest.mark.parametrize("mode", ["wrong_password", "rollback"])
async def test_deletion_is_atomic(
    session: AsyncSession,
    make_user: MakeUser,
    mode: str,
) -> None:
    owner = await make_user("Atomic")
    user = await session.get(User, owner)
    assert user is not None
    user.password_hash = hash_password(PASSWORD)
    session.add(Avatar(user_id=owner, image=b"private", is_current=True))
    await session.commit()
    if mode == "wrong_password":
        with pytest.raises(UnauthorizedError) as error:
            await service(session).delete_account(
                owner, DeleteAccountRequest(current_password="wrong")
            )
        assert error.value.code == "invalid_current_password"
        assert not get_outbox(session).events
    else:
        await service(session).delete_account(
            owner, DeleteAccountRequest(current_password=PASSWORD)
        )
    await session.rollback()
    await session.refresh(user)
    assert not user.is_deleted and user.name == "Atomic"
    assert (
        await session.scalar(
            select(func.count()).select_from(Avatar).where(Avatar.user_id == owner)
        )
        == 1
    )


@pytest.mark.parametrize("legacy", [False, True])
async def test_owner_transfer_uses_earliest_member_and_id_tie_break(
    session: AsyncSession,
    make_user: MakeUser,
    legacy: bool,
) -> None:
    owner, late, first, tied = [
        await make_user(name) for name in ("Creator", "Late", "First", "Tied")
    ]
    group_id = await make_group(session, "Transfer", owner)
    chat = Chat(type=ChatType.GROUP, group_id=group_id)
    session.add(chat)
    await session.flush()
    now = datetime.now(UTC)
    for user_id, joined in [
        (owner, now),
        (late, now),
        (first, now - timedelta(days=1)),
        (tied, now - timedelta(days=1)),
    ]:
        session.add(ChatMember(chat_id=chat.id, user_id=user_id, joined_at=joined))
        if not legacy:
            session.add(
                GroupMember(
                    group_id=group_id,
                    user_id=user_id,
                    joined_at=joined,
                    role=GroupMemberRole.OWNER if user_id == owner else GroupMemberRole.MEMBER,
                )
            )
    await session.flush()
    await SqlAccountRepository(session).remove_personal_data(owner)
    await session.flush()
    owners = (
        await session.scalars(
            select(GroupMember.user_id).where(
                GroupMember.group_id == group_id, GroupMember.role == GroupMemberRole.OWNER
            )
        )
    ).all()
    assert owners == [first]


async def test_last_owner_leaves_group_without_owner(
    session: AsyncSession,
    make_user: MakeUser,
) -> None:
    owner = await make_user("Alone")
    group_id = await make_group(session, "Empty group preserved", owner)
    session.add(GroupMember(group_id=group_id, user_id=owner, role=GroupMemberRole.OWNER))
    await session.flush()
    await SqlAccountRepository(session).remove_personal_data(owner)
    await session.flush()
    assert await session.get(Group, group_id) is not None
    assert (
        await session.scalar(
            select(func.count()).select_from(GroupMember).where(GroupMember.group_id == group_id)
        )
        == 0
    )


@pytest.mark.parametrize("legacy", [False, True])
async def test_two_deletions_serialize_group_owner_transfer(
    session: AsyncSession,
    make_user: MakeUser,
    session_factory: SessionFactory,
    legacy: bool,
) -> None:
    owner, successor, remaining = [
        await make_user(name) for name in ("ConcurrentOwner", "ConcurrentSuccessor", "Remaining")
    ]
    for uid in (owner, successor):
        user = await session.get(User, uid)
        assert user is not None
        user.password_hash = hash_password(PASSWORD)
    group_id = await make_group(session, "Concurrent group", owner)
    chat = Chat(type=ChatType.GROUP, group_id=group_id)
    session.add(chat)
    await session.flush()
    now = datetime.now(UTC)
    for offset, uid in enumerate((owner, successor, remaining)):
        joined = now + timedelta(seconds=offset)
        session.add(ChatMember(chat_id=chat.id, user_id=uid, joined_at=joined))
        if not legacy:
            session.add(
                GroupMember(
                    group_id=group_id,
                    user_id=uid,
                    joined_at=joined,
                    role=GroupMemberRole.OWNER if uid == owner else GroupMemberRole.MEMBER,
                )
            )
    await session.commit()
    await SqlAccountRepository(session).lock_groups_for_deletion(owner)
    started = asyncio.Event()

    async def delete_successor() -> None:
        async with session_factory() as other:
            started.set()
            await service(other).delete_account(
                successor, DeleteAccountRequest(current_password=PASSWORD)
            )
            await other.commit()

    task = asyncio.create_task(delete_successor())
    try:
        await started.wait()
        await asyncio.sleep(0.05)
        await asyncio.wait_for(
            service(session).delete_account(owner, DeleteAccountRequest(current_password=PASSWORD)),
            10,
        )
        await session.commit()
        await asyncio.wait_for(task, 10)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    session.expire_all()
    owners = (
        await session.scalars(
            select(GroupMember.user_id).where(
                GroupMember.group_id == group_id, GroupMember.role == GroupMemberRole.OWNER
            )
        )
    ).all()
    assert owners == [remaining]


async def test_member_deletion_keeps_current_owner_and_ignores_tombstone_successors(
    session: AsyncSession,
    make_user: MakeUser,
) -> None:
    creator, owner, deleted, member = [
        await make_user(name)
        for name in ("HistoricalCreator", "CurrentOwner", "Deleted", "ActiveMember")
    ]
    group_id = await make_group(session, "Current ownership", creator)
    tombstone = await session.get(User, deleted)
    assert tombstone is not None
    tombstone.is_deleted = True
    now = datetime.now(UTC)
    session.add_all(
        [
            GroupMember(group_id=group_id, user_id=creator, role=GroupMemberRole.MEMBER),
            GroupMember(group_id=group_id, user_id=owner, role=GroupMemberRole.OWNER),
            GroupMember(group_id=group_id, user_id=deleted, joined_at=now - timedelta(days=2)),
            GroupMember(group_id=group_id, user_id=member, joined_at=now),
        ]
    )
    await session.flush()
    await SqlAccountRepository(session).remove_personal_data(creator)
    await session.flush()
    current = await session.get(GroupMember, (group_id, owner))
    assert current is not None and current.role == GroupMemberRole.OWNER
    await SqlAccountRepository(session).remove_personal_data(owner)
    await session.flush()
    current = await session.get(GroupMember, (group_id, member))
    assert current is not None and current.role == GroupMemberRole.OWNER
    deleted_member = await session.get(GroupMember, (group_id, deleted))
    assert deleted_member is not None and deleted_member.role == GroupMemberRole.MEMBER
