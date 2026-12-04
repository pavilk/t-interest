from contextlib import asynccontextmanager

import pytest
from sqlalchemy import func, select

from app.models import Chat, Group, GroupMember, GroupStatus, Interest, Office, User
from seeds import demo_chat

pytestmark = pytest.mark.postgres


@pytest.fixture
def demo_seed(pg_factory, monkeypatch):
    @asynccontextmanager
    async def scope():
        async with pg_factory.begin() as session:
            yield session

    monkeypatch.setattr(demo_chat, "session_scope", scope)
    return demo_chat.main


@pytest.mark.parametrize("status", list(GroupStatus))
async def test_demo_seed_ignores_same_name_group_for_another_interest(
    pg_factory, demo_seed, status
):
    async with pg_factory.begin() as session:
        office = Office(city="Тест", name="Чужой офис")
        session.add(office)
        await session.flush()
        owner = User(
            email="owner@example.com", name="Автор", password_hash="unused", office_id=office.id
        )
        interest = Interest(name="Чужой интерес")
        session.add_all([owner, interest])
        await session.flush()
        unrelated = Group(
            name="Волейбол", interest_id=interest.id, created_by=owner.id, status=status
        )
        session.add(unrelated)
        await session.flush()
        unrelated_id = unrelated.id

    await demo_seed()
    await demo_seed()

    async with pg_factory() as session:
        unrelated = await session.get(Group, unrelated_id)
        assert unrelated.status == status
        assert (
            await session.scalar(
                select(func.count())
                .select_from(GroupMember)
                .where(GroupMember.group_id == unrelated_id)
            )
            == 0
        )
        assert await session.scalar(select(Chat.id).where(Chat.group_id == unrelated_id)) is None
        groups = list(await session.scalars(select(Group).where(Group.id != unrelated_id)))
        assert len(groups) == 1
        assert groups[0].status == GroupStatus.APPROVED
        assert (
            await session.scalar(select(User.email).where(User.id == groups[0].created_by))
            == "anya@example.com"
        )
        assert (
            await session.scalar(
                select(func.count())
                .select_from(GroupMember)
                .where(GroupMember.group_id == groups[0].id)
            )
            == 3
        )


@pytest.mark.parametrize(
    "status,email",
    [
        (GroupStatus.PENDING, "owner@example.com"),
        (GroupStatus.APPROVED, "owner@example.com"),
        (GroupStatus.PENDING, "anya@example.com"),
        (GroupStatus.REJECTED, "anya@example.com"),
    ],
)
async def test_demo_seed_aborts_when_volleyball_group_cannot_be_reused(
    pg_factory, demo_seed, status, email
):
    async with pg_factory.begin() as session:
        office = Office(city="Тест", name="Чужой офис")
        session.add(office)
        await session.flush()
        owner = User(email=email, name="Автор", password_hash="unused", office_id=office.id)
        session.add(owner)
        volleyball = await session.scalar(select(Interest).where(Interest.name == "Волейбол"))
        await session.flush()
        group = Group(
            name="Волейбол", interest_id=volleyball.id, created_by=owner.id, status=status
        )
        session.add(group)
        await session.flush()
        group_id, owner_id = group.id, owner.id

    with pytest.raises(RuntimeError, match="group"):
        await demo_seed()

    async with pg_factory() as session:
        group = await session.get(Group, group_id)
        assert (group.created_by, group.status) == (owner_id, status)
        assert await session.scalar(select(func.count()).select_from(GroupMember)) == 0
        assert await session.scalar(select(func.count()).select_from(Chat)) == 0
        assert (
            await session.scalar(select(User.id).where(User.email == "boris@example.com")) is None
        )


@pytest.mark.parametrize("hidden_parent", [False, True])
async def test_demo_seed_does_not_bypass_hidden_interest_moderation(
    pg_factory, demo_seed, hidden_parent
):
    async with pg_factory.begin() as session:
        volleyball = await session.scalar(select(Interest).where(Interest.name == "Волейбол"))
        target = await session.get(Interest, volleyball.parent_id) if hidden_parent else volleyball
        target.is_approved = False
        target_id = target.id

    with pytest.raises(RuntimeError, match="approved"):
        await demo_seed()

    async with pg_factory() as session:
        assert (await session.get(Interest, target_id)).is_approved is False
        assert await session.scalar(select(func.count()).select_from(Group)) == 0
