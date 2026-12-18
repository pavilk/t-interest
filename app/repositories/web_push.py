from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.errors import ConflictError, ForbiddenError, UnauthorizedError
from app.models import AuthSession, ChatMember, Message, PushJob, PushSubscription, User
from app.schemas.web_push import PushSubscriptionIn


class SqlPushRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def subscribe(self, user_id: int, sid: UUID, data: PushSubscriptionIn) -> UUID:
        user = await self.session.scalar(
            select(User)
            .where(User.id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        auth = await self.session.scalar(
            select(AuthSession)
            .where(AuthSession.id == sid)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        now = datetime.now(UTC)
        if (
            user is None
            or user.is_deleted
            or auth is None
            or auth.user_id != user_id
            or auth.revoked_at is not None
            or auth.expires_at <= now
        ):
            raise UnauthorizedError("invalid_token", "Токен недействителен")
        if not user.survey_completed:
            raise ForbiddenError("survey_required", "Сначала заполни анкету")
        expiry = (
            datetime.fromtimestamp(data.expiration_time / 1000, UTC)
            if data.expiration_time is not None
            else None
        )
        values = dict(
            user_id=user_id,
            session_id=sid,
            endpoint=data.endpoint,
            p256dh=data.keys.p256dh,
            auth=data.keys.auth,
            expires_at=expiry,
        )
        for _ in range(3):
            new_id = await self.session.scalar(
                insert(PushSubscription)
                .values(**values)
                .on_conflict_do_nothing(index_elements=[PushSubscription.endpoint])
                .returning(PushSubscription.id)
            )
            if isinstance(new_id, UUID):
                return new_id
            existing = await self.session.scalar(
                select(PushSubscription)
                .where(PushSubscription.endpoint == data.endpoint)
                .with_for_update()
            )
            if existing is not None:
                break
        else:
            raise ConflictError("push_subscription_changed", "Повтори регистрацию подписки")
        old_session = await self.session.get(AuthSession, existing.session_id)
        if (
            existing.session_id != sid
            and old_session is not None
            and old_session.revoked_at is None
            and old_session.expires_at > now
        ):
            raise ConflictError(
                "push_subscription_in_use", "Подписка уже используется другой сессией"
            )
        if (
            existing.session_id != sid
            or existing.p256dh != data.keys.p256dh
            or existing.auth != data.keys.auth
        ):
            await self.session.execute(
                delete(PushJob).where(PushJob.subscription_id == existing.id)
            )
        existing.session_id = sid
        existing.user_id = user_id
        existing.p256dh = data.keys.p256dh
        existing.auth = data.keys.auth
        existing.expires_at = expiry
        return existing.id

    async def unsubscribe(self, sid: UUID, subscription_id: UUID) -> None:
        await self.session.execute(
            delete(PushSubscription).where(
                PushSubscription.id == subscription_id, PushSubscription.session_id == sid
            )
        )

    async def delete_session(self, sid: UUID) -> None:
        await self._delete_subscriptions(PushSubscription.session_id == sid)

    async def delete_user(self, user_id: int) -> None:
        await self._delete_subscriptions(PushSubscription.user_id == user_id)

    async def _delete_subscriptions(
        self, condition: ColumnElement[bool], *, skip_locked: bool = False
    ) -> None:
        # Enqueue locks subscriptions by UUID too. Keep bulk deletion in that order.
        ids = list(
            await self.session.scalars(
                select(PushSubscription.id)
                .where(condition)
                .order_by(PushSubscription.id)
                .with_for_update(skip_locked=skip_locked)
            )
        )
        if ids:
            await self.session.execute(delete(PushSubscription).where(PushSubscription.id.in_(ids)))

    async def enqueue(self, message_id: int, chat_id: int, sender_id: int) -> None:
        now = datetime.now(UTC)
        subscriptions = await self.session.scalars(
            select(PushSubscription.id)
            .join(AuthSession, AuthSession.id == PushSubscription.session_id)
            .join(User, User.id == PushSubscription.user_id)
            .join(ChatMember, ChatMember.user_id == User.id)
            .where(
                ChatMember.chat_id == chat_id,
                User.id != sender_id,
                User.is_deleted.is_(False),
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
                or_(PushSubscription.expires_at.is_(None), PushSubscription.expires_at > now),
            )
            .order_by(PushSubscription.id)
            .with_for_update(read=True, key_share=True, of=PushSubscription)
        )
        for subscription_id in subscriptions:
            await self.session.execute(
                insert(PushJob)
                .values(
                    message_id=message_id,
                    subscription_id=subscription_id,
                    expires_at=now + timedelta(minutes=5),
                    next_attempt_at=now + timedelta(seconds=3),
                )
                .on_conflict_do_nothing()
            )

    async def claim(self) -> tuple[UUID, UUID] | None:
        now = datetime.now(UTC)
        expired_sessions = select(AuthSession.id).where(
            or_(AuthSession.revoked_at.is_not(None), AuthSession.expires_at <= now)
        )
        await self._delete_subscriptions(
            or_(
                PushSubscription.session_id.in_(expired_sessions),
                PushSubscription.expires_at <= now,
            ),
            skip_locked=True,
        )
        await self.session.execute(
            delete(PushJob).where(
                or_(
                    PushJob.expires_at <= now,
                    and_(PushJob.attempts >= 3, PushJob.lease_until <= now),
                )
            )
        )
        job = await self.session.scalar(
            select(PushJob)
            .where(
                PushJob.next_attempt_at <= now,
                PushJob.expires_at > now,
                PushJob.attempts < 3,
                or_(PushJob.lease_until.is_(None), PushJob.lease_until <= now),
            )
            .order_by(PushJob.next_attempt_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if job is None:
            return None
        job.lease_token = uuid4()
        job.lease_until = now + timedelta(seconds=60)
        job.attempts += 1
        return job.id, job.lease_token

    async def delivery(self, job_id: UUID, token: UUID) -> tuple[PushSubscription, int] | None:
        from app.models import Chat, ChatType, Group, GroupStatus

        now = datetime.now(UTC)
        row = (
            await self.session.execute(
                select(PushSubscription, PushJob.expires_at)
                .join(PushJob, PushJob.subscription_id == PushSubscription.id)
                .join(Message, Message.id == PushJob.message_id)
                .join(Chat, Chat.id == Message.chat_id)
                .outerjoin(Group, Group.id == Chat.group_id)
                .join(
                    ChatMember,
                    and_(
                        ChatMember.chat_id == Message.chat_id,
                        ChatMember.user_id == PushSubscription.user_id,
                    ),
                )
                .join(User, User.id == PushSubscription.user_id)
                .join(AuthSession, AuthSession.id == PushSubscription.session_id)
                .where(
                    PushJob.id == job_id,
                    or_(Chat.type == ChatType.DIRECT, Group.status == GroupStatus.APPROVED),
                    PushJob.lease_token == token,
                    PushJob.lease_until > now,
                    PushJob.expires_at > now,
                    User.is_deleted.is_(False),
                    AuthSession.revoked_at.is_(None),
                    AuthSession.expires_at > now,
                    or_(PushSubscription.expires_at.is_(None), PushSubscription.expires_at > now),
                    func.coalesce(ChatMember.last_read_message_id, 0) < Message.id,
                    Message.sender_id.is_not(None),
                    Message.sender_id != User.id,
                )
            )
        ).one_or_none()
        if row is None:
            return None
        return row[0], max(0, int((row[1] - now).total_seconds()))

    async def finish(
        self,
        job_id: UUID,
        token: UUID,
        *,
        expired: bool = False,
        retry_seconds: float | None = None,
    ) -> None:
        subscription_id = await self.session.scalar(
            select(PushJob.subscription_id).where(PushJob.id == job_id)
        )
        if subscription_id is None:
            return
        await self.session.scalar(
            select(PushSubscription.id)
            .where(PushSubscription.id == subscription_id)
            .with_for_update()
        )
        job = await self.session.scalar(
            select(PushJob)
            .where(
                PushJob.id == job_id,
                PushJob.lease_token == token,
                PushJob.lease_until > datetime.now(UTC),
            )
            .with_for_update()
        )
        if job is None:
            return
        if expired:
            await self.session.execute(
                delete(PushSubscription).where(PushSubscription.id == job.subscription_id)
            )
        elif retry_seconds is not None and job.attempts < 3:
            job.next_attempt_at = datetime.now(UTC) + timedelta(seconds=retry_seconds)
            job.lease_token = None
            job.lease_until = None
        else:
            await self.session.delete(job)
