import asyncio

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.db import get_outbox
from app.core.errors import NotFoundError
from app.core.rate_limit import TokenBucketLimiter
from app.core.security import hash_password
from app.models import (
    Chat,
    ChatMember,
    ChatType,
    GroupMember,
    GroupMemberRole,
    Match,
    Message,
    User,
)
from app.repositories.account import SqlAccountRepository
from app.repositories.chat import SqlChatRepository
from app.repositories.interest import SqlInterestRepository
from app.repositories.match import SqlMatchRepository
from app.repositories.office import SqlOfficeRepository
from app.repositories.survey import SqlSurveyRepository
from app.repositories.user import SqlUserRepository
from app.schemas.account import DeleteAccountRequest
from app.services.account import AccountService
from app.services.chat import ChatService
from app.services.identity import IdentityService
from app.services.matching import MatchingService
from app.services.survey import SurveyService
from tests.repositories.conftest import make_group

pytestmark = pytest.mark.postgres
PASSWORD = "fictional-match-deletion-password"


def matching(session: AsyncSession, settings: Settings) -> MatchingService:
    identity = IdentityService(SqlUserRepository(session), SqlOfficeRepository(session), settings)
    survey = SurveyService(SqlSurveyRepository(session), SqlInterestRepository(session), identity)
    chat = ChatService(SqlChatRepository(session), get_outbox(session), TokenBucketLimiter(10, 10))
    return MatchingService(SqlMatchRepository(session), survey, identity, chat)


def account(session: AsyncSession) -> AccountService:
    return AccountService(
        SqlUserRepository(session), SqlAccountRepository(session), get_outbox(session)
    )


async def prepare_users(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory.begin() as session:
        for user in await session.scalars(select(User)):
            user.survey_completed = True
            user.password_hash = hash_password(PASSWORD)


async def test_like_after_skip_and_target_deletion_do_not_deadlock(
    pg_data: async_sessionmaker[AsyncSession], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    await prepare_users(pg_data)
    async with pg_data.begin() as session:
        await matching(session, settings).skip(2, 1)

    pair_locked = asyncio.Event()
    resume_like = asyncio.Event()
    deletion_pid: asyncio.Queue[int] = asyncio.Queue()
    original = SqlMatchRepository.get_or_create_for_update

    async def pause_with_pair_lock(self: SqlMatchRepository, user_a: int, user_b: int) -> Match:
        pair = await original(self, user_a, user_b)
        pair_locked.set()
        await resume_like.wait()
        return pair

    monkeypatch.setattr(SqlMatchRepository, "get_or_create_for_update", pause_with_pair_lock)

    async def like() -> int:
        async with pg_data.begin() as session:
            return (await matching(session, settings).like(2, 1)).chat_id

    async def delete() -> None:
        async with pg_data.begin() as session:
            pid = await session.scalar(text("SELECT pg_backend_pid()"))
            assert isinstance(pid, int)
            deletion_pid.put_nowait(pid)
            await account(session).delete_account(
                1, DeleteAccountRequest(current_password=PASSWORD)
            )

    like_task = asyncio.create_task(like())
    delete_task: asyncio.Task[None] | None = None
    try:
        await asyncio.wait_for(pair_locked.wait(), 5)
        delete_task = asyncio.create_task(delete())
        pid = await asyncio.wait_for(deletion_pid.get(), 5)
        # Observe an actual DB lock wait, not a timing-dependent sleep. Before
        # the fix deletion waits on Match while holding User; after the fix it
        # waits on User before touching Match. Resuming like must work in both.
        async with pg_data() as observer, asyncio.timeout(5):
            while not await observer.scalar(  # noqa: ASYNC110 - PostgreSQL exposes no wait event.
                text("SELECT cardinality(pg_blocking_pids(:pid)) > 0"), {"pid": pid}
            ):
                await asyncio.sleep(0.01)
        resume_like.set()
        chat_id, _ = await asyncio.wait_for(asyncio.gather(like_task, delete_task), 10)
    finally:
        for task in (like_task, delete_task):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *[task for task in (like_task, delete_task) if task is not None],
            return_exceptions=True,
        )

    async with pg_data() as session:
        user = await session.get(User, 1)
        assert user is not None and user.is_deleted
        assert await session.scalar(select(func.count()).select_from(Match)) == 0
        assert await session.get(Chat, chat_id) is not None
        assert await session.get(ChatMember, (chat_id, 1)) is None
        assert await session.get(ChatMember, (chat_id, 2)) is not None
        assert await session.scalar(select(func.count()).select_from(Message)) == 1


@pytest.mark.parametrize("action", ["like", "skip"])
async def test_matching_rechecks_target_deleted_after_it_was_loaded(
    pg_data: async_sessionmaker[AsyncSession], settings: Settings, action: str
) -> None:
    await prepare_users(pg_data)
    async with pg_data() as stale_session:
        stale = await SqlUserRepository(stale_session).get_by_id(1)
        assert stale is not None and not stale.is_deleted
        async with pg_data.begin() as session:
            await account(session).delete_account(
                1, DeleteAccountRequest(current_password=PASSWORD)
            )
        with pytest.raises(NotFoundError) as error:
            service = matching(stale_session, settings)
            await getattr(service, action)(2, 1)
        assert error.value.code == "user_not_found"
        await stale_session.rollback()
    async with pg_data() as session:
        assert await session.scalar(select(func.count()).select_from(Match)) == 0
        assert await session.scalar(select(func.count()).select_from(ChatMember)) == 0


async def test_legacy_owner_transfer_and_matching_user_locks_do_not_deadlock(
    pg_data: async_sessionmaker[AsyncSession], settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    await prepare_users(pg_data)
    async with pg_data.begin() as session:
        group_id = await make_group(session, "Legacy deletion versus matching", 2)
        chat = Chat(type=ChatType.GROUP, group_id=group_id)
        session.add(chat)
        await session.flush()
        chat_id = chat.id
        session.add_all([ChatMember(chat_id=chat_id, user_id=uid) for uid in (1, 2)])

    owner_locked = asyncio.Event()
    resume_deletion = asyncio.Event()
    like_pid: asyncio.Queue[int] = asyncio.Queue()
    original = SqlAccountRepository.remove_personal_data

    async def pause_deletion(self: SqlAccountRepository, user_id: int) -> None:
        owner_locked.set()
        await resume_deletion.wait()
        await original(self, user_id)

    monkeypatch.setattr(SqlAccountRepository, "remove_personal_data", pause_deletion)

    async def delete() -> None:
        async with pg_data.begin() as session:
            await account(session).delete_account(
                2, DeleteAccountRequest(current_password=PASSWORD)
            )

    async def like() -> str:
        async with pg_data.begin() as session:
            pid = await session.scalar(text("SELECT pg_backend_pid()"))
            assert isinstance(pid, int)
            like_pid.put_nowait(pid)
            with pytest.raises(NotFoundError) as error:
                await matching(session, settings).like(1, 2)
            return error.value.code

    delete_task = asyncio.create_task(delete())
    like_task: asyncio.Task[str] | None = None
    try:
        await asyncio.wait_for(owner_locked.wait(), 5)
        like_task = asyncio.create_task(like())
        pid = await asyncio.wait_for(like_pid.get(), 5)
        # Like owns User1 and is blocked on the deleting User2. A legacy
        # promotion inserts GroupMember1, requiring FK KEY SHARE on User1.
        async with pg_data() as observer, asyncio.timeout(5):
            while not await observer.scalar(  # noqa: ASYNC110 - PostgreSQL exposes no wait event.
                text("SELECT cardinality(pg_blocking_pids(:pid)) > 0"), {"pid": pid}
            ):
                await asyncio.sleep(0.01)
        resume_deletion.set()
        _, error_code = await asyncio.wait_for(asyncio.gather(delete_task, like_task), 10)
        assert error_code == "user_not_found"
    finally:
        for task in (delete_task, like_task):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *[task for task in (delete_task, like_task) if task is not None],
            return_exceptions=True,
        )
    async with pg_data() as session:
        owner = await session.get(GroupMember, (group_id, 1))
        assert owner is not None and owner.role == GroupMemberRole.OWNER
        assert await session.get(ChatMember, (chat_id, 2)) is None
        assert await session.scalar(select(func.count()).select_from(Match)) == 0
        deleted = await session.get(User, 2)
        assert deleted is not None and deleted.is_deleted
