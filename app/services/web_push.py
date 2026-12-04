from datetime import UTC, datetime
from typing import Protocol
from urllib.parse import urlsplit
from uuid import UUID

from app.core.config import Settings
from app.core.errors import DomainValidationError, ServiceUnavailableError
from app.schemas.web_push import PushConfigOut, PushSubscriptionIn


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

    async def subscribe(self, user_id: int, sid: UUID, data: PushSubscriptionIn) -> UUID:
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
        return await self.repository.subscribe(user_id, sid, data)

    async def unsubscribe(self, sid: UUID, subscription_id: UUID) -> None:
        await self.repository.unsubscribe(sid, subscription_id)

    async def enqueue(self, message_id: int, chat_id: int, sender_id: int) -> None:
        if self.settings.web_push_enabled:
            await self.repository.enqueue(message_id, chat_id, sender_id)
