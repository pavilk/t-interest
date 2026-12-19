from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ChatMember,
    Group,
    GroupMember,
    GroupStatus,
    Notification,
    NotificationKind,
    User,
)
from app.repositories.interfaces import NotificationContext


class SqlNotificationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert(
        self,
        user_id: int,
        kind: NotificationKind,
        event_key: str,
        *,
        actor_id: int | None,
        chat_id: int | None,
        group_id: int | None,
    ) -> Notification | None:
        return await self._session.scalar(
            insert(Notification)
            .values(
                user_id=user_id,
                kind=kind,
                event_key=event_key,
                actor_id=actor_id,
                chat_id=chat_id,
                group_id=group_id,
            )
            .on_conflict_do_nothing(index_elements=[Notification.user_id, Notification.event_key])
            .returning(Notification)
        )

    async def list_for_user(
        self, user_id: int, limit: int, before: tuple[datetime, UUID] | None
    ) -> Sequence[NotificationContext]:
        return await self._contexts(user_id, limit, before=before)

    async def get_for_user(self, user_id: int, notification_id: UUID) -> NotificationContext | None:
        rows = await self._contexts(user_id, 1, notification_id=notification_id)
        return rows[0] if rows else None

    async def _contexts(
        self,
        user_id: int,
        limit: int,
        *,
        before: tuple[datetime, UUID] | None = None,
        notification_id: UUID | None = None,
    ) -> Sequence[NotificationContext]:
        stmt = (
            select(
                Notification,
                User.name,
                User.last_name,
                Group.name,
                Group.status,
                ChatMember.chat_id,
                GroupMember.group_id,
            )
            .outerjoin(User, and_(User.id == Notification.actor_id, User.is_deleted.is_(False)))
            .outerjoin(
                ChatMember,
                and_(ChatMember.chat_id == Notification.chat_id, ChatMember.user_id == user_id),
            )
            .outerjoin(Group, Group.id == Notification.group_id)
            .outerjoin(
                GroupMember,
                and_(GroupMember.group_id == Notification.group_id, GroupMember.user_id == user_id),
            )
            .where(Notification.user_id == user_id)
            .order_by(Notification.created_at.desc(), Notification.id.desc())
            .limit(limit)
        )
        if notification_id is not None:
            stmt = stmt.where(Notification.id == notification_id)
        if before is not None:
            stmt = stmt.where(tuple_(Notification.created_at, Notification.id) < before)
        result = []
        for (
            event,
            name,
            last_name,
            group_name,
            status,
            chat_id,
            member,
        ) in await self._session.execute(stmt):
            available = chat_id is not None and (
                event.group_id is None or (status == GroupStatus.APPROVED and member is not None)
            )
            result.append(
                NotificationContext(
                    notification=event,
                    actor_name=f"{name} {last_name or ''}".strip() if name else None,
                    group_name=group_name if member is not None else None,
                    chat_available=available,
                )
            )
        return result

    async def count_unread(self, user_id: int) -> int:
        return (
            await self._session.scalar(
                select(func.count())
                .select_from(Notification)
                .where(Notification.user_id == user_id, Notification.read_at.is_(None))
            )
        ) or 0

    async def mark_read(self, user_id: int, notification_id: UUID) -> bool | None:
        own = and_(Notification.id == notification_id, Notification.user_id == user_id)
        changed = await self._session.scalar(
            update(Notification)
            .where(own, Notification.read_at.is_(None))
            .values(read_at=func.now())
            .returning(Notification.id)
        )
        if changed is not None:
            return True
        exists = await self._session.scalar(select(Notification.id).where(own))
        return False if exists is not None else None
