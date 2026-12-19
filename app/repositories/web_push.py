from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import Numeric, Select, and_, cast, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.core.errors import ConflictError, ForbiddenError, UnauthorizedError
from app.models import (
    AuthSession,
    Chat,
    ChatMember,
    ChatType,
    Group,
    GroupMember,
    GroupStatus,
    Match,
    Message,
    PushJob,
    PushSubscription,
    User,
)
from app.models.notification import Notification, NotificationKind
from app.models.web_push import PushContext
from app.schemas.web_push import PushPreferences, PushSubscriptionIn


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
            or user.banned_at is not None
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
                .execution_options(populate_existing=True)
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
            # A different browser or session must not inherit credentials, consent or jobs.
            await self.session.delete(existing)
            await self.session.flush()
            return (
                await self.session.execute(
                    insert(PushSubscription).values(**values).returning(PushSubscription.id)
                )
            ).scalar_one()
        existing.expires_at = expiry
        return existing.id

    async def issue_preview(
        self, sid: UUID, channel_id: UUID, digest: bytes
    ) -> tuple[PushSubscription, datetime]:
        # subscribe holds the session and channel locks in this transaction.
        channel, deadline = (
            await self.session.execute(
                select(PushSubscription, AuthSession.expires_at)
                .join(AuthSession, AuthSession.id == PushSubscription.session_id)
                .where(PushSubscription.id == channel_id, PushSubscription.session_id == sid)
            )
        ).one()
        channel.preview_digest = digest
        return channel, min(channel.expires_at, deadline) if channel.expires_at else deadline

    async def update_preferences(self, sid: UUID, channel_id: UUID, data: PushPreferences) -> bool:
        now = datetime.now(UTC)
        changed = await self.session.scalar(
            update(PushSubscription)
            .where(
                PushSubscription.id == channel_id,
                PushSubscription.session_id == sid,
                PushSubscription.terminal_until.is_(None),
                or_(PushSubscription.expires_at.is_(None), PushSubscription.expires_at > now),
            )
            .values(**data.model_dump())
            .returning(PushSubscription.id)
        )
        return changed is not None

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
        channels = (
            select(PushSubscription.id)
            .join(ChatMember, ChatMember.user_id == PushSubscription.user_id)
            .where(
                ChatMember.chat_id == chat_id,
                PushSubscription.user_id != sender_id,
                PushSubscription.messages_enabled,
            )
        )
        await self._enqueue(channels, now, message_id=message_id)

    async def enqueue_notification(self, notification_id: UUID) -> None:
        channels = (
            select(PushSubscription.id)
            .join(Notification, Notification.user_id == PushSubscription.user_id)
            .where(
                Notification.id == notification_id,
                Notification.read_at.is_(None),
                Notification.kind != NotificationKind.ACCOUNT_BANNED,
                PushSubscription.events_enabled,
            )
        )
        await self._enqueue(channels, datetime.now(UTC), notification_id=notification_id)

    async def _enqueue(
        self,
        channels: Select[UUID],
        now: datetime,
        *,
        message_id: int | None = None,
        notification_id: UUID | None = None,
    ) -> None:
        subscriptions = await self.session.scalars(
            channels.join(AuthSession, AuthSession.id == PushSubscription.session_id)
            .join(User, User.id == PushSubscription.user_id)
            .where(
                User.is_deleted.is_(False),
                User.banned_at.is_(None),
                AuthSession.user_id == User.id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > now,
                PushSubscription.terminal_until.is_(None),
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
                    notification_id=notification_id,
                    subscription_id=subscription_id,
                    expires_at=now + timedelta(minutes=5),
                    next_attempt_at=now + timedelta(seconds=3) if message_id is not None else now,
                )
                .on_conflict_do_nothing()
            )

    async def prepare_ban(self, user_id: int, notification_id: UUID, *, enabled: bool) -> None:
        # Report holds the user lock. Acquire auth before channels, just like logout.
        sessions = await self.session.scalars(
            select(AuthSession)
            .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
            .order_by(AuthSession.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        deadlines = {auth.id: auth.expires_at for auth in sessions}
        channels = await self.session.scalars(
            select(PushSubscription)
            .where(PushSubscription.user_id == user_id)
            .order_by(PushSubscription.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        now = datetime.now(UTC)
        until = now + timedelta(minutes=5)
        for channel in channels:
            if (
                not enabled
                or not channel.events_enabled
                or deadlines.get(channel.session_id, now) <= now
                or (channel.expires_at is not None and channel.expires_at <= now)
            ):
                await self.session.delete(channel)
                continue
            await self.session.execute(delete(PushJob).where(PushJob.subscription_id == channel.id))
            channel.preview_digest = None
            channel.terminal_notification_id = notification_id
            channel.terminal_until = min(until, channel.expires_at) if channel.expires_at else until
            self.session.add(
                PushJob(
                    subscription_id=channel.id,
                    notification_id=notification_id,
                    expires_at=channel.terminal_until,
                    next_attempt_at=now,
                )
            )

    async def claim(self) -> tuple[UUID, UUID] | None:
        now = datetime.now(UTC)
        expired_sessions = select(AuthSession.id).where(
            or_(AuthSession.revoked_at.is_not(None), AuthSession.expires_at <= now)
        )
        await self._delete_subscriptions(
            or_(
                and_(
                    PushSubscription.terminal_until.is_(None),
                    PushSubscription.session_id.in_(expired_sessions),
                ),
                PushSubscription.terminal_until <= now,
                PushSubscription.expires_at <= now,
            ),
            skip_locked=True,
        )
        await self.session.execute(
            delete(PushJob).where(
                or_(
                    PushJob.expires_at <= now,
                    and_(
                        PushJob.completed_at.is_(None),
                        PushJob.attempts >= 3,
                        PushJob.lease_until <= now,
                    ),
                )
            )
        )
        job = await self.session.scalar(
            select(PushJob)
            .join(PushSubscription, PushSubscription.id == PushJob.subscription_id)
            .where(
                or_(
                    PushSubscription.terminal_until.is_(None),
                    and_(
                        PushSubscription.terminal_until > now,
                        PushSubscription.terminal_notification_id == PushJob.notification_id,
                    ),
                ),
                PushJob.completed_at.is_(None),
                PushJob.next_attempt_at <= now,
                PushJob.expires_at > now,
                PushJob.attempts < 3,
                or_(PushJob.lease_until.is_(None), PushJob.lease_until <= now),
            )
            .order_by(PushJob.next_attempt_at)
            .with_for_update(skip_locked=True, of=PushJob)
            .limit(1)
        )
        if job is None:
            return None
        job.lease_token = uuid4()
        job.lease_until = now + timedelta(seconds=60)
        job.attempts += 1
        return job.id, job.lease_token

    async def delivery(
        self, job_id: UUID, token: UUID
    ) -> tuple[PushSubscription, int, datetime, str] | None:
        now = datetime.now(UTC)
        context = await self._context(job_id, now, lease=token)
        if context is None or not context.available:
            return None
        kind = context.notification.kind.value if context.notification else "new_message"
        ttl = max(0, int((context.expires_at - now).total_seconds()))
        return context.channel, ttl, context.expires_at, kind

    async def preview(self, job_id: UUID, digest: bytes) -> PushContext | None:
        return await self._context(job_id, datetime.now(UTC), digest=digest)

    async def _context(
        self,
        job_id: UUID,
        now: datetime,
        *,
        digest: bytes | None = None,
        lease: UUID | None = None,
    ) -> PushContext | None:
        # A single snapshot for credential, recipient, access, read state and names.
        actor = aliased(User)
        ordinary = and_(
            User.banned_at.is_(None),
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
            PushSubscription.terminal_until.is_(None),
            or_(
                PushJob.message_id.is_not(None),
                Notification.kind != NotificationKind.ACCOUNT_BANNED,
            ),
        )
        if lease is not None:
            terminal = and_(
                User.banned_at.is_not(None),
                PushSubscription.terminal_until > now,
                PushSubscription.terminal_notification_id == PushJob.notification_id,
                Notification.kind == NotificationKind.ACCOUNT_BANNED,
            )
            access = and_(
                PushJob.lease_token == lease,
                PushJob.lease_until > now,
                PushJob.completed_at.is_(None),
                or_(ordinary, terminal),
            )
        elif digest is not None:
            access = and_(ordinary, PushSubscription.preview_digest == digest)
        else:
            return None
        # Cancelling a restore increments the relationship version without a new removal.
        # Compare actual removal versions for both directions of this pair instead.
        removal = aliased(Notification)
        latest_removal_version = (
            select(func.max(cast(func.substring(removal.event_key, ":removed:([0-9]+)$"), Numeric)))
            .where(
                removal.kind == NotificationKind.RELATIONSHIP_REMOVED,
                removal.user_id.in_((Match.user_a_id, Match.user_b_id)),
                removal.event_key.like(func.concat("match:", Match.id, ":removed:%")),
            )
            .correlate(Match)
            .scalar_subquery()
        )
        current_removal = (
            select(Match.id)
            .where(
                Match.user_a_id == func.least(Notification.user_id, Notification.actor_id),
                Match.user_b_id == func.greatest(Notification.user_id, Notification.actor_id),
                Match.is_removed,
                Notification.event_key
                == func.concat("match:", Match.id, ":removed:", latest_removal_version),
            )
            .exists()
        )
        row = (
            await self.session.execute(
                select(
                    PushSubscription,
                    PushJob.expires_at,
                    Notification,
                    Message.sender_id,
                    Chat.id,
                    Chat.type,
                    ChatMember.user_id,
                    ChatMember.last_read_message_id,
                    Group.name,
                    Group.status,
                    GroupMember.user_id,
                    actor.name,
                    actor.last_name,
                    PushJob.message_id,
                    current_removal,
                )
                .select_from(PushJob)
                .join(PushSubscription, PushSubscription.id == PushJob.subscription_id)
                .join(User, User.id == PushSubscription.user_id)
                .join(AuthSession, AuthSession.id == PushSubscription.session_id)
                .outerjoin(Notification, Notification.id == PushJob.notification_id)
                .outerjoin(Message, Message.id == PushJob.message_id)
                .outerjoin(Chat, Chat.id == func.coalesce(Message.chat_id, Notification.chat_id))
                .outerjoin(
                    ChatMember, and_(ChatMember.chat_id == Chat.id, ChatMember.user_id == User.id)
                )
                .outerjoin(Group, Group.id == func.coalesce(Chat.group_id, Notification.group_id))
                .outerjoin(
                    GroupMember,
                    and_(GroupMember.group_id == Group.id, GroupMember.user_id == User.id),
                )
                .outerjoin(
                    actor,
                    and_(
                        actor.id == func.coalesce(Message.sender_id, Notification.actor_id),
                        actor.is_deleted.is_(False),
                    ),
                )
                .where(
                    PushJob.id == job_id,
                    PushJob.expires_at > now,
                    access,
                    User.is_deleted.is_(False),
                    AuthSession.user_id == User.id,
                    or_(PushJob.notification_id.is_(None), Notification.user_id == User.id),
                    or_(PushSubscription.expires_at.is_(None), PushSubscription.expires_at > now),
                )
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if row is None:
            return None
        (
            channel,
            expires_at,
            event,
            sender_id,
            chat_id,
            chat_type,
            member,
            last_read,
            group_name,
            status,
            group_member,
            name,
            last_name,
            message_id,
            removal_current,
        ) = row
        can_open = member is not None and (
            chat_type == ChatType.DIRECT
            or (status == GroupStatus.APPROVED and group_member is not None)
        )
        if event is None:
            available = (
                channel.messages_enabled
                and can_open
                and sender_id is not None
                and sender_id != channel.user_id
                and message_id is not None
                and (last_read or 0) < message_id
            )
        else:
            available = channel.events_enabled and event.read_at is None
            if event.kind == NotificationKind.GROUP_CLOSED:
                available = available and status == GroupStatus.CLOSED
            elif event.kind == NotificationKind.RELATIONSHIP_REMOVED:
                available = available and can_open and removal_current
            elif event.kind != NotificationKind.ACCOUNT_BANNED:
                available = available and can_open
        reveal = available and channel.show_sender
        actor_name = " ".join(filter(None, (name, last_name))) if reveal and name else None
        return PushContext(
            channel,
            expires_at,
            available,
            event,
            chat_id if can_open else None,
            actor_name,
            group_name if reveal else None,
        )

    async def finish(
        self,
        job_id: UUID,
        token: UUID,
        *,
        accepted: bool = False,
        expired: bool = False,
        retry_seconds: float | None = None,
    ) -> None:
        subscription_id = await self.session.scalar(
            select(PushJob.subscription_id).where(PushJob.id == job_id)
        )
        if subscription_id is None:
            return
        terminal = await self.session.scalar(
            select(PushSubscription.terminal_notification_id)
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
        retry = retry_seconds is not None and job.attempts < 3
        if expired or (terminal is not None and not retry):
            await self.session.execute(
                delete(PushSubscription).where(PushSubscription.id == job.subscription_id)
            )
        elif accepted:
            job.completed_at = datetime.now(UTC)
            job.lease_token = None
            job.lease_until = None
        elif retry_seconds is not None and retry:
            job.next_attempt_at = datetime.now(UTC) + timedelta(seconds=retry_seconds)
            job.lease_token = None
            job.lease_until = None
        else:
            await self.session.delete(job)
