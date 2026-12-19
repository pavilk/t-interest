from base64 import b64decode, urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from app.core.errors import DomainValidationError, NotFoundError
from app.models import Notification, NotificationKind
from app.repositories.interfaces import NotificationContext, NotificationRepository
from app.schemas.notification import NotificationOut, NotificationPage
from app.services.notifier import ChatEventSink, NotificationCreated, NotificationRead


class NotificationPush(Protocol):
    async def enqueue_notification(self, notification_id: UUID) -> None: ...
    async def prepare_ban(self, user_id: int, notification_id: UUID) -> None: ...


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def _encode_cursor(event: Notification) -> str:
    micros = (event.created_at - _EPOCH) // timedelta(microseconds=1)
    return urlsafe_b64encode(micros.to_bytes(8, signed=True) + event.id.bytes).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        data = b64decode(cursor, altchars=b"-_", validate=True)
        if len(data) != 24:
            raise ValueError
        timestamp = _EPOCH + timedelta(microseconds=int.from_bytes(data[:8], signed=True))
        return timestamp, UUID(bytes=data[8:])
    except ValueError, OverflowError:
        raise DomainValidationError("invalid_cursor", "Неверный курсор уведомлений") from None


def render_notification(
    notification: Notification,
    *,
    actor_name: str | None = None,
    group_name: str | None = None,
    chat_available: bool = False,
) -> NotificationOut:
    target = f"/notifications?id={notification.id}"
    if chat_available and notification.chat_id is not None:
        target = f"/chats?chat_id={notification.chat_id}"
    group = f"Группа «{group_name}»" if group_name else "Группа"
    match notification.kind:
        case NotificationKind.CHAT_CREATED:
            title = "Новый чат"
            if notification.group_id is not None:
                body = (
                    f"{group} одобрена. Чат доступен" if chat_available else "Чат группы недоступен"
                )
            else:
                body = f"Новый собеседник — {actor_name}" if actor_name else "Создан личный чат"
        case NotificationKind.RELATIONSHIP_REMOVED:
            title = "Общение прекращено"
            body = "История чата доступна для чтения" if chat_available else "Чат недоступен"
            if actor_name:
                body = f"Собеседник — {actor_name}. {body}"
        case NotificationKind.GROUP_CLOSED:
            title = "Группа закрыта"
            body = f"{group} закрыта"
        case NotificationKind.ACCOUNT_BANNED:
            # История доступна только после разблокировки и повторного входа.
            title = "Блокировка аккаунта"
            body = "Модератор временно ограничивал доступ к аккаунту"
    return NotificationOut(
        id=notification.id,
        kind=notification.kind,
        title=title,
        body=body,
        target=target,
        created_at=notification.created_at,
        read_at=notification.read_at,
    )


def _render_context(row: NotificationContext) -> NotificationOut:
    return render_notification(
        row.notification,
        actor_name=row.actor_name,
        group_name=row.group_name,
        chat_available=row.chat_available,
    )


class NotificationService:
    def __init__(
        self,
        repository: NotificationRepository,
        events: ChatEventSink,
        push: NotificationPush | None = None,
    ) -> None:
        self._repository = repository
        self._events = events
        self._push = push

    async def record(
        self,
        user_id: int,
        kind: NotificationKind,
        event_key: str,
        *,
        actor_id: int | None = None,
        chat_id: int | None = None,
        group_id: int | None = None,
    ) -> Notification | None:
        notification = await self._repository.insert(
            user_id, kind, event_key, actor_id=actor_id, chat_id=chat_id, group_id=group_id
        )
        if notification is None:
            return None
        if kind == NotificationKind.ACCOUNT_BANNED:
            # При блокировке вкладки получат 4403. Закрытие сокета сбрасывает очередь.
            if self._push is not None:
                await self._push.prepare_ban(user_id, notification.id)
        else:
            self._events.add(NotificationCreated(user_id, notification.id))
            if self._push is not None:
                await self._push.enqueue_notification(notification.id)
        return notification

    async def page(self, user_id: int, limit: int, cursor: str | None) -> NotificationPage:
        before = _decode_cursor(cursor) if cursor is not None else None
        rows = await self._repository.list_for_user(user_id, limit + 1, before)
        return NotificationPage(
            items=[_render_context(row) for row in rows[:limit]],
            next_cursor=_encode_cursor(rows[limit - 1].notification) if len(rows) > limit else None,
            unread_count=await self._repository.count_unread(user_id),
        )

    async def get(self, user_id: int, notification_id: UUID) -> NotificationOut:
        row = await self._repository.get_for_user(user_id, notification_id)
        if row is None:
            raise NotFoundError("notification_not_found", "Уведомление не найдено")
        return _render_context(row)

    async def read(self, user_id: int, notification_id: UUID) -> None:
        changed = await self._repository.mark_read(user_id, notification_id)
        if changed is None:
            raise NotFoundError("notification_not_found", "Уведомление не найдено")
        if changed:
            self._events.add(NotificationRead(user_id, notification_id))
