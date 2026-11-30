from collections.abc import Sequence

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Avatar


class SqlAvatarRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_user(self, user_id: int) -> Sequence[Avatar]:
        return (
            await self._session.scalars(
                select(Avatar)
                .where(Avatar.user_id == user_id)
                .order_by(Avatar.created_at.desc(), Avatar.id.desc())
            )
        ).all()

    async def current_for_users(self, user_ids: Sequence[int]) -> Sequence[Avatar]:
        return (
            await self._session.scalars(
                select(Avatar).where(Avatar.user_id.in_(user_ids), Avatar.is_current)
            )
        ).all()

    async def get_image(self, avatar_id: int) -> bytes | None:
        return await self._session.scalar(select(Avatar.image).where(Avatar.id == avatar_id))

    async def add(self, user_id: int, image: bytes) -> Avatar:
        avatar = Avatar(user_id=user_id, image=image, is_current=False)
        self._session.add(avatar)
        await self._session.flush()
        return avatar

    async def select(self, user_id: int, avatar_id: int | None) -> None:
        await self._session.execute(
            update(Avatar)
            .where(Avatar.user_id == user_id, Avatar.is_current)
            .values(is_current=False)
        )
        if avatar_id is not None:
            await self._session.execute(
                update(Avatar)
                .where(Avatar.user_id == user_id, Avatar.id == avatar_id)
                .values(is_current=True)
            )

    async def delete(self, user_id: int, avatar_id: int) -> bool:
        result = await self._session.scalar(
            delete(Avatar)
            .where(Avatar.user_id == user_id, Avatar.id == avatar_id)
            .returning(Avatar.id)
        )
        return result is not None
