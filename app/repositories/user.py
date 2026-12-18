from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuthSession, User
from app.repositories.web_push import SqlPushRepository


class SqlUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_banned(self, limit: int, before_id: int | None, query: str) -> Sequence[User]:
        stmt = select(User).where(User.banned_at.is_not(None), User.is_deleted.is_(False))
        if before_id is not None:
            stmt = stmt.where(User.id < before_id)
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            stmt = stmt.where(
                (User.name + " " + func.coalesce(User.last_name, "")).ilike(
                    f"%{escaped}%", escape="\\"
                )
            )
        return (await self._session.scalars(stmt.order_by(User.id.desc()).limit(limit))).all()

    async def get_by_id(self, user_id: int) -> User | None:
        return await self._session.scalar(
            select(User).where(User.id == user_id, User.is_deleted.is_(False))
        )

    async def get_by_id_for_update(
        self, user_id: int, *, no_key_update: bool = False
    ) -> User | None:
        # Refresh an object possibly loaded by authentication before waiting for the lock.
        return await self._session.scalar(
            select(User)
            .where(User.id == user_id, User.is_deleted.is_(False))
            .with_for_update(key_share=no_key_update)
            .execution_options(populate_existing=True)
        )

    async def list_by_ids(self, user_ids: Sequence[int]) -> Sequence[User]:
        return (
            await self._session.scalars(
                select(User).where(User.id.in_(user_ids), User.is_deleted.is_(False))
            )
        ).all()

    async def get_by_email(self, email: str) -> User | None:
        return await self._session.scalar(
            select(User).where(User.email == email, User.is_deleted.is_(False))
        )

    async def add(self, user: User) -> User | None:
        # A concurrent registration may commit after get_by_email. Handle only
        # this unique key, leaving other integrity errors visible to the caller.
        values = {key: value for key, value in vars(user).items() if key in User.__table__.columns}
        return await self._session.scalar(
            insert(User)
            .values(values)
            .on_conflict_do_nothing(index_elements=[User.email])
            .returning(User)
        )

    async def add_auth_session(self, auth_session: AuthSession) -> AuthSession:
        self._session.add(auth_session)
        await self._session.flush()
        return auth_session

    async def get_auth_session(self, session_id: UUID) -> AuthSession | None:
        return await self._session.scalar(
            select(AuthSession)
            .where(AuthSession.id == session_id)
            .execution_options(populate_existing=True)
        )

    async def get_auth_session_for_update(self, session_id: UUID) -> AuthSession | None:
        return await self._session.scalar(
            select(AuthSession)
            .where(AuthSession.id == session_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def revoke_auth_session(self, session_id: UUID, revoked_at: datetime) -> None:
        await SqlPushRepository(self._session).delete_session(session_id)
        await self._session.execute(
            update(AuthSession)
            .where(AuthSession.id == session_id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=revoked_at)
        )

    async def revoke_all_auth_sessions(self, user_id: int, revoked_at: datetime) -> None:
        await self._session.execute(
            update(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=revoked_at)
        )
