import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.models import (
    AnswerOption,
    Group,
    GroupMemberRole,
    GroupStatus,
    Interest,
    Question,
    QuestionType,
    User,
    UserAnswer,
    UserRole,
)
from app.repositories.group import SqlGroupRepository
from tests.repositories.test_group_transactions import service

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("size", [1, 100])
async def test_moderation_cards_have_bounded_reads_and_active_member_counts(
    pg_data: async_sessionmaker[AsyncSession], settings: Settings, size: int
) -> None:
    async with pg_data.begin() as session:
        repo = SqlGroupRepository(session)
        saved = []
        for index in range(size):
            row = await repo.add(
                Group(
                    name=f"Заявка {index}",
                    description="Описание",
                    interest_id=13,
                    created_by=1,
                    status=GroupStatus.REJECTED,
                    reject_reason="Причина",
                )
            )
            saved.append(row.id)
        await repo.add_member(saved[-1], 1, GroupMemberRole.MEMBER)
        await repo.add_member(saved[-1], 2, GroupMemberRole.OWNER)
        deleted = await session.get(User, 2)
        assert deleted is not None
        deleted.is_deleted = True

    async with pg_data() as session:
        viewer = await session.get(User, 1)
        assert viewer is not None
        viewer.role = UserRole.MODERATOR
        await session.flush()
        connection = (await session.connection()).sync_connection
        statements = []

        def count_reads(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(connection, "before_cursor_execute", count_reads)
        try:
            cards = await service(session, settings).moderation(
                viewer, GroupStatus.REJECTED, 100, None
            )
        finally:
            event.remove(connection, "before_cursor_execute", count_reads)

        assert [card.id for card in cards] == saved[::-1]
        assert (cards[0].members_count, cards[0].is_member) == (1, True)
        assert all(card.members_count == 0 and not card.is_member for card in cards[1:])
        assert all(card.interest.id == 13 and card.reject_reason == "Причина" for card in cards)
        assert len(statements) <= 2, f"{size} cards executed {len(statements)} queries"


async def test_recommendation_cards_keep_priority_and_bounded_reads(
    pg_data: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    async with pg_data.begin() as session:
        session.add(
            Question(
                id=100, code="v3_directions", text="Направления", type=QuestionType.MULTI, order=100
            )
        )
        session.add_all(
            Interest(id=100 + index, name=f"Увлечение {index}", parent_id=10) for index in range(20)
        )
        await session.flush()
        session.add(
            AnswerOption(id=100, question_id=100, text="Спорт", order=1, category_interest_id=10)
        )
        await session.flush()
        session.add(UserAnswer(user_id=1, question_id=100, option_id=100))
        repo = SqlGroupRepository(session)
        saved = []
        for interest_id in range(100, 120):
            row = await repo.add(
                Group(
                    name=f"Клуб {interest_id}",
                    interest_id=interest_id,
                    created_by=1,
                    status=GroupStatus.APPROVED,
                )
            )
            saved.append(row.id)
        # A category match precedes its children even though its ID is greater.
        root = await repo.add(
            Group(name="Спорт", interest_id=10, created_by=1, status=GroupStatus.APPROVED)
        )
        root_id = root.id
        await repo.add_member(saved[0], 1, GroupMemberRole.MEMBER)
        await repo.add_member(root_id, 2, GroupMemberRole.OWNER)

    async with pg_data() as session:
        connection = (await session.connection()).sync_connection
        statements = []

        def count_reads(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(connection, "before_cursor_execute", count_reads)
        try:
            cards = await service(session, settings).recommendations(1, 20)
        finally:
            event.remove(connection, "before_cursor_execute", count_reads)
        assert [card.id for card in cards] == [root_id, *saved[1:]]
        assert cards[0].members_count == 1
        assert all(card.members_count == 0 for card in cards[1:])
        assert not any(card.is_member for card in cards)
        assert len(statements) <= 3, f"20 cards executed {len(statements)} queries"
