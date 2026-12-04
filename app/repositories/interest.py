from collections.abc import Sequence

from sqlalchemy import Subquery, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import ConflictError
from app.models import Interest, UserInterest


def approved_user_leaves() -> Subquery:
    root = aliased(Interest)
    return (
        select(UserInterest.user_id, Interest.id.label("interest_id"))
        .join(Interest, UserInterest.interest_id == Interest.id)
        .join(root, Interest.parent_id == root.id)
        .where(Interest.is_approved, root.is_approved, root.parent_id.is_(None))
        .subquery()
    )


class SqlInterestRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, interest_id: int, *, for_update: bool = False) -> Interest | None:
        query = select(Interest).where(Interest.id == interest_id)
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        return await self._session.scalar(query)

    async def find(
        self, name: str, parent_id: int | None, *, for_update: bool = False
    ) -> Interest | None:
        query = select(Interest).where(
            func.lower(Interest.name) == func.lower(name), Interest.parent_id == parent_id
        )
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        return await self._session.scalar(query)

    async def add_pending(self, name: str, parent_id: int | None) -> Interest:
        interest: Interest | None = await self._session.scalar(
            insert(Interest)
            .values(name=name, parent_id=parent_id, is_approved=False)
            .on_conflict_do_nothing(index_elements=[func.lower(Interest.name), Interest.parent_id])
            .returning(Interest)
        )
        if interest is None:
            raise ConflictError("interest_exists", "Интерес с таким названием уже существует")
        return interest

    async def list_approved(self) -> Sequence[Interest]:
        return (
            await self._session.scalars(
                select(Interest).where(Interest.is_approved).order_by(Interest.name, Interest.id)
            )
        ).all()

    async def replace_user_interests(self, user_id: int, interest_ids: set[int]) -> None:
        await self._session.execute(delete(UserInterest).where(UserInterest.user_id == user_id))
        self._session.add_all(
            UserInterest(user_id=user_id, interest_id=i) for i in sorted(interest_ids)
        )
        await self._session.flush()

    async def get_user_interest_ids(self, user_ids: Sequence[int]) -> dict[int, set[int]]:
        leaves = approved_user_leaves()
        rows = await self._session.execute(select(leaves).where(leaves.c.user_id.in_(user_ids)))
        result = {user_id: set[int]() for user_id in user_ids}
        for user_id, interest_id in rows:
            result[user_id].add(interest_id)
        return result
