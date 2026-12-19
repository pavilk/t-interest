import hashlib
import hmac
from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import urlsplit
from uuid import UUID

from app.core.config import Settings
from app.core.errors import DomainValidationError, NotFoundError, ServiceUnavailableError
from app.models.web_push import PushContext, PushSubscription
from app.schemas.web_push import (
    PushConfigOut,
    PushPreferences,
    PushPreviewOut,
    PushSubscriptionIn,
    PushSubscriptionOut,
)
from app.services.notifications import render_notification


def validate_endpoint(endpoint: str, allowed_hosts: frozenset[str]) -> None:
    try:
        url = urlsplit(endpoint)
        if (
            url.scheme != "https"
            or url.hostname not in allowed_hosts
            or url.port not in (None, 443)
            or url.username is not None
            or url.password is not None
            or url.fragment
            or any(ord(char) <= 32 or ord(char) >= 127 for char in endpoint)
            or "\\" in endpoint
        ):
            raise ValueError
    except ValueError:
        raise ValueError("Invalid push endpoint") from None


class PushRepository(Protocol):
    async def subscribe(self, user_id: int, sid: UUID, data: PushSubscriptionIn) -> UUID: ...
    async def unsubscribe(self, sid: UUID, subscription_id: UUID) -> None: ...
    async def issue_preview(
        self, sid: UUID, channel_id: UUID, digest: bytes
    ) -> tuple[PushSubscription, datetime]: ...
    async def update_preferences(
        self, sid: UUID, channel_id: UUID, data: PushPreferences
    ) -> bool: ...
    async def enqueue_notification(self, notification_id: UUID) -> None: ...
    async def prepare_ban(self, user_id: int, notification_id: UUID, *, enabled: bool) -> None: ...
    async def preview(self, job_id: UUID, digest: bytes) -> PushContext | None: ...
    async def enqueue(self, message_id: int, chat_id: int, sender_id: int) -> None: ...


class WebPushService:
    def __init__(self, repository: PushRepository, settings: Settings):
        self.repository = repository
        self.settings = settings

    def config(self) -> PushConfigOut:
        return PushConfigOut(
            enabled=self.settings.web_push_enabled,
            vapid_public_key=self.settings.web_push_public_key
            if self.settings.web_push_enabled
            else None,
        )

    async def subscribe(
        self, user_id: int, sid: UUID, data: PushSubscriptionIn
    ) -> PushSubscriptionOut:
        if not self.settings.web_push_enabled:
            raise ServiceUnavailableError("push_disabled", "Уведомления недоступны")
        try:
            validate_endpoint(data.endpoint, self.settings.web_push_hosts)
        except ValueError:
            raise DomainValidationError(
                "invalid_push_endpoint", "Недопустимый адрес подписки"
            ) from None
        if (
            data.expiration_time is not None
            and data.expiration_time <= datetime.now(UTC).timestamp() * 1000
        ):
            raise DomainValidationError("push_expired", "Подписка истекла")
        channel_id = await self.repository.subscribe(user_id, sid, data)
        # Re-registering the same channel from another tab must not invalidate it.
        token = hmac.new(
            self.settings.jwt_secret.encode(),
            b"push-preview-v1:" + sid.bytes + channel_id.bytes,
            hashlib.sha256,
        ).hexdigest()
        channel, deadline = await self.repository.issue_preview(
            sid, channel_id, hashlib.sha256(token.encode()).digest()
        )
        return PushSubscriptionOut(
            id=channel_id,
            channel_id=channel_id,
            preview_token=token,
            preview_expires_at=deadline,
            preferences=PushPreferences.model_validate(channel, from_attributes=True),
        )

    async def update_preferences(
        self, sid: UUID, channel_id: UUID, preferences: PushPreferences
    ) -> None:
        if not await self.repository.update_preferences(sid, channel_id, preferences):
            raise NotFoundError("subscription_not_found", "Подписка не найдена")

    async def preview(self, event_id: UUID, token: str) -> PushPreviewOut:
        ctx = await self.repository.preview(event_id, hashlib.sha256(token.encode()).digest())
        if ctx is None or not self.settings.web_push_enabled:
            raise NotFoundError("preview_not_found", "Уведомление недоступно")
        title, body, target = "Tinterest", "Новое уведомление", "/notifications"
        generic_title, generic_body = title, body
        tag = f"tinterest-event-{event_id}"
        if ctx.available and ctx.notification is not None:
            tag = f"tinterest-notification-{ctx.notification.id}"
            item = render_notification(
                ctx.notification,
                actor_name=ctx.actor_name,
                group_name=ctx.group_name,
                chat_available=ctx.chat_id is not None,
            )
            title, body, target = item.title, item.body, item.target
            generic = render_notification(ctx.notification, chat_available=ctx.chat_id is not None)
            generic_title, generic_body = generic.title, generic.body
        elif ctx.available and ctx.chat_id is not None:
            tag = f"tinterest-chat-{ctx.chat_id}"
            target = f"/chats?chat_id={ctx.chat_id}"
            body = generic_body = "Новое сообщение"
            if ctx.actor_name:
                title = ctx.actor_name
                if ctx.group_name:
                    title += f" в группе «{ctx.group_name}»"
        return PushPreviewOut(
            title=title,
            body=body,
            generic_title=generic_title,
            generic_body=generic_body,
            target=target,
            tag=tag,
            expires_at=ctx.expires_at,
        )

    async def enqueue_notification(self, notification_id: UUID) -> None:
        if self.settings.web_push_enabled:
            await self.repository.enqueue_notification(notification_id)

    async def prepare_ban(self, user_id: int, notification_id: UUID) -> None:
        await self.repository.prepare_ban(
            user_id, notification_id, enabled=self.settings.web_push_enabled
        )

    async def unsubscribe(self, sid: UUID, subscription_id: UUID) -> None:
        await self.repository.unsubscribe(sid, subscription_id)

    async def enqueue(self, message_id: int, chat_id: int, sender_id: int) -> None:
        if self.settings.web_push_enabled:
            await self.repository.enqueue(message_id, chat_id, sender_id)
