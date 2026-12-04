import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import ConflictError
from app.models import Group, GroupMemberRole, GroupStatus, Interest, User
from app.repositories.account import SqlAccountRepository
from app.repositories.group import SqlGroupRepository
from app.repositories.interest import SqlInterestRepository

pytestmark = pytest.mark.postgres


def group(interest_id: int, status: GroupStatus = GroupStatus.PENDING) -> Group:
    return Group(name="Тестовая группа", interest_id=interest_id, created_by=1, status=status)


async def test_active_group_conflict_preserves_transaction_and_rejected_history(
    pg_data: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_data() as session:
        repo = SqlGroupRepository(session)
        rejected = await repo.add(group(11, GroupStatus.REJECTED))
        active = await repo.add(group(11))
        assert await repo.get_active_by_interest(11) is active
        assert await repo.latest_request(11) is active
        with pytest.raises(ConflictError) as error:
            await repo.add(group(11, GroupStatus.APPROVED))
        assert error.value.code == "group_exists_for_interest"
        assert await repo.get(rejected.id) is rejected
        async with pg_data() as observer:
            assert list(await observer.scalars(select(Group))) == []
        await session.rollback()
    async with pg_data() as session:
        assert await SqlGroupRepository(session).get_active_by_interest(11) is None


async def test_locked_get_refreshes_previously_loaded_group(
    pg_data: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_data.begin() as session:
        saved = await SqlGroupRepository(session).add(group(11))
        group_id = saved.id
    async with pg_data() as reader:
        repo = SqlGroupRepository(reader)
        stale = await repo.get(group_id)
        async with pg_data.begin() as writer:
            changed = await SqlGroupRepository(writer).get(group_id)
            assert changed is not None
            changed.status = GroupStatus.APPROVED
        refreshed = await repo.get(group_id, for_update=True)
        assert refreshed is stale
        assert refreshed is not None and refreshed.status == GroupStatus.APPROVED


async def test_membership_is_idempotent_and_counts_only_active_users(
    pg_data: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_data.begin() as session:
        repo = SqlGroupRepository(session)
        saved = await repo.add(group(11, GroupStatus.APPROVED))
        await repo.add_member(saved.id, 1, GroupMemberRole.OWNER)
        await repo.add_member(saved.id, 1, GroupMemberRole.MEMBER)
        await repo.add_member(saved.id, 2, GroupMemberRole.MEMBER)
        member = await repo.member(saved.id, 1)
        assert member is not None and member.role == GroupMemberRole.OWNER
        assert await repo.has_owner(saved.id)
        assert await repo.count_members(saved.id) == 2
        user = await session.get(User, 1)
        assert user is not None
        user.is_deleted = True
        await session.flush()
        assert not await repo.has_owner(saved.id)
        assert await repo.count_members(saved.id) == 1
        await repo.remove_member(saved.id, 2)
        await repo.remove_member(saved.id, 2)
        assert await repo.member(saved.id, 2) is None
        assert await repo.count_members(saved.id) == 0


async def test_recommendations_order_exclusions_and_moderation_cursor(
    pg_data: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_data.begin() as session:
        repo = SqlGroupRepository(session)
        sibling = await repo.add(group(12, GroupStatus.APPROVED))
        root = await repo.add(group(10, GroupStatus.APPROVED))
        exact = await repo.add(group(11, GroupStatus.APPROVED))
        pending = await repo.add(group(13))
        rejected = await repo.add(group(13, GroupStatus.REJECTED))
        assert [g.id for g in await repo.recommend(1, {11}, {10}, 20)] == [
            root.id,
            exact.id,
            sibling.id,
        ]
        assert [g.id for g in await repo.recommend(1, {11}, {10}, 1)] == [root.id]
        assert [g.id for g in await repo.recommend(1, {11}, set(), 20)] == [exact.id]
        assert list(await repo.recommend(1, set(), set(), 20)) == []
        await repo.add_member(exact.id, 1, GroupMemberRole.MEMBER)
        assert [g.id for g in await repo.recommend(1, {11}, {10}, 20)] == [root.id, sibling.id]
        assert [g.id for g in await repo.list_moderation(GroupStatus.PENDING, 20, None)] == [
            pending.id
        ]
        assert [g.id for g in await repo.list_moderation(GroupStatus.APPROVED, 1, None)] == [
            exact.id
        ]
        assert [g.id for g in await repo.list_moderation(GroupStatus.APPROVED, 20, exact.id)] == [
            root.id,
            sibling.id,
        ]
        assert await repo.latest_request(13) is rejected


async def test_pending_interest_uniqueness_is_case_insensitive_scoped_and_atomic(
    pg_data: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_data() as session:
        repo = SqlInterestRepository(session)
        root = await repo.add_pending("Новое направление", None)
        leaf = await repo.add_pending("Новое увлечение", 10)
        other = await repo.add_pending("Новое увлечение", root.id)
        assert not root.is_approved and not leaf.is_approved
        assert await repo.get(root.id, for_update=True) is root
        assert await repo.find("НОВОЕ УВЛЕЧЕНИЕ", 10, for_update=True) is leaf
        assert await repo.find("Новое увлечение", root.id) is other
        for name, parent in [("НОВОЕ НАПРАВЛЕНИЕ", None), ("НОВОЕ УВЛЕЧЕНИЕ", 10)]:
            with pytest.raises(ConflictError) as error:
                await repo.add_pending(name, parent)
            assert error.value.code == "interest_exists"
        assert await repo.get(leaf.id) is leaf
        await session.rollback()
    async with pg_data() as session:
        assert await SqlInterestRepository(session).find("Новое направление", None) is None


async def test_recommendations_hide_unapproved_interests_and_parents(
    pg_data: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_data.begin() as session:
        session.add(Interest(id=20, name="Скрытое направление", is_approved=False))
        await session.flush()
        session.add(Interest(id=21, name="Ветка скрытого направления", parent_id=20))
        await session.flush()
        repo = SqlGroupRepository(session)
        for interest_id in (10, 11, 13, 20, 21):
            await repo.add(group(interest_id, GroupStatus.APPROVED))
        recommended = await repo.recommend(1, {11, 13, 21}, {10, 20}, 20)
        assert [g.interest_id for g in recommended] == [10, 11]


@pytest.mark.parametrize("deleting", [False, True])
async def test_membership_gate_is_shared_by_deletion_and_released_on_rollback(
    pg_data: async_sessionmaker[AsyncSession], deleting: bool
) -> None:
    async with pg_data() as holder, pg_data() as observer:
        if deleting:
            await SqlAccountRepository(holder).lock_groups_for_deletion(1)
        else:
            await SqlGroupRepository(holder).lock_membership_users([1, 1])
        assert not await observer.scalar(select(func.pg_try_advisory_xact_lock(7623001, 1)))
        assert await observer.scalar(select(func.pg_try_advisory_xact_lock(7623001, 2)))
        await holder.rollback()
        assert await observer.scalar(select(func.pg_try_advisory_xact_lock(7623001, 1)))
