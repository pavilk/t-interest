import pytest
from pydantic import ValidationError

from app.schemas.web_push import PushSubscriptionIn
from app.services.web_push import validate_endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://push.example.com/x",
        "https://push.example.com.evil/x",
        "https://u@push.example.com/x",
        "https://push.example.com:444/x",
        "https://push.example.com/x#secret",
        "https://127.0.0.1/x",
    ],
)
def test_reject_unsafe_endpoint(endpoint):
    with pytest.raises(ValueError):
        validate_endpoint(endpoint, frozenset({"push.example.com"}))


def test_accept_endpoint():
    validate_endpoint("https://push.example.com/x", frozenset({"push.example.com"}))


def test_invalid_subscription_keys():
    with pytest.raises(ValidationError):
        PushSubscriptionIn(
            endpoint="https://push.example.com/x", keys={"p256dh": "bad", "auth": "bad"}
        )


async def test_preview_tags_group_messages_but_keep_events_separate(settings):
    from datetime import UTC, datetime, timedelta
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.models import Notification, NotificationKind, PushSubscription
    from app.models.web_push import PushContext
    from app.services.web_push import WebPushService

    settings.web_push_enabled = True
    repository = AsyncMock()
    service = WebPushService(repository, settings)
    now = datetime.now(UTC)
    channel = PushSubscription()

    async def tag(job_id, *, notification=None, available=True):
        repository.preview.return_value = PushContext(
            channel, now + timedelta(minutes=5), available, notification, 42, None, None
        )
        return (await service.preview(job_id, "fictional")).tag

    first, second = uuid4(), uuid4()
    assert await tag(first) == await tag(second) == "tinterest-chat-42"
    assert await tag(first, available=False) == f"tinterest-event-{first}"
    for job in (first, second):
        event = Notification(
            id=uuid4(), kind=NotificationKind.CHAT_CREATED, chat_id=42, created_at=now
        )
        assert await tag(job, notification=event) == f"tinterest-notification-{event.id}"
        assert await tag(job, notification=event, available=False) == f"tinterest-event-{job}"
