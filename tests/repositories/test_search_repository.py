import pytest
from sqlalchemy import select

from app.models import Group, GroupStatus, Interest, User
from app.repositories.search import SqlSearchRepository

pytestmark = pytest.mark.postgres


async def test_people_names_visibility_literal_patterns_and_limit(pg_data):
    async with pg_data.begin() as session:
        viewer = await session.get(User, 1)
        viewer.name = "Анна"
        viewer.survey_completed = True
        second = await session.get(User, 2)
        second.name = "Анна"
        second.last_name = "Тестова"
        second.survey_completed = True
        for i in range(3, 29):
            session.add(
                User(
                    id=i,
                    email=f"fiction-{i}@example.com",
                    password_hash="unused",
                    name="Анна",
                    office_id=1,
                    survey_completed=True,
                )
            )
        await session.flush()
        (await session.get(User, 3)).is_deleted = True
        (await session.get(User, 4)).survey_completed = False
        (await session.get(User, 5)).name = "Ан%_\\на"
    async with pg_data() as session:
        repo = SqlSearchRepository(session)
        assert await repo.find_people("АННА ТЕСТ", 1) == [2]
        assert await repo.find_people("тестова", 1) == [2]
        assert await repo.find_people("%_\\", 1) == [5]
        assert await repo.find_people("Анна", 1) == [2, *range(6, 25)]
        assert await repo.find_people("несуществующий", 1) == []


async def test_groups_name_interest_status_duplicates_and_limit(pg_data):
    async with pg_data.begin() as session:
        ids = []
        for i in range(24):
            interest = Interest(name=f"Клуб интерес {i}")
            session.add(interest)
            await session.flush()
            group = Group(
                name=f"Клуб {i}", interest_id=interest.id, created_by=1, status=GroupStatus.APPROVED
            )
            session.add(group)
            await session.flush()
            ids.append(group.id)
        (await session.get(Group, ids[0])).status = GroupStatus.PENDING
        (await session.get(Group, ids[1])).status = GroupStatus.REJECTED
        (await session.get(Group, ids[2])).name = "Клуб %_\\"
    async with pg_data() as session:
        repo = SqlSearchRepository(session)
        assert [g.id for g in await repo.find_groups("КЛУБ")] == ids[2:22]
        assert [g.id for g in await repo.find_groups("%_\\")] == [ids[2]]
        assert [g.id for g in await repo.find_groups("интерес 23")] == [ids[23]]
        assert await repo.find_groups("несуществующий") == []
        assert len((await session.scalars(select(Group))).all()) == 24
