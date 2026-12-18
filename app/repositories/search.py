from collections.abc import Sequence

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Group, GroupStatus, Interest, User
from app.repositories.group import additional_interest_matches


def _pattern(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class SqlSearchRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find_people(self, query: str, viewer_id: int) -> Sequence[int]:
        full_name = func.concat_ws(" ", User.name, User.last_name)
        return (
            await self._session.scalars(
                select(User.id)
                .where(
                    User.is_deleted.is_(False),
                    User.banned_at.is_(None),
                    User.survey_completed.is_(True),
                    User.id != viewer_id,
                    or_(
                        User.name.ilike(_pattern(query), escape="\\"),
                        User.last_name.ilike(_pattern(query), escape="\\"),
                        full_name.ilike(_pattern(query), escape="\\"),
                    ),
                )
                .order_by(User.id)
                .limit(20)
            )
        ).all()

    async def find_groups(self, query: str) -> Sequence[Group]:
        pattern = _pattern(query)
        return (
            await self._session.scalars(
                select(Group)
                .join(Interest, Interest.id == Group.interest_id)
                .where(
                    Group.status == GroupStatus.APPROVED,
                    or_(
                        Group.name.ilike(pattern, escape="\\"),
                        Interest.name.ilike(pattern, escape="\\"),
                        additional_interest_matches(Interest.name.ilike(pattern, escape="\\")),
                    ),
                )
                .order_by(Group.id)
                .limit(20)
            )
        ).all()
