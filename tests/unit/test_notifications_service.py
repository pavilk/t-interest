from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.main import create_app


def test_notification_ws_schemas():
    components = create_app().openapi()["components"]["schemas"]
    for name in ("NotificationCreatedFrame", "NotificationReadFrame"):
        assert name in components
        assert components[name]["properties"]["notification_id"]["format"] == "uuid"


@pytest.mark.parametrize("kind", ["chat_created", "relationship_removed"])
def test_render_notification_unavailable_chat(kind):
    from app.models import Notification, NotificationKind
    from app.services.notifications import render_notification

    notification = Notification(
        id=uuid4(),
        user_id=1,
        kind=NotificationKind(kind),
        actor_id=2,
        chat_id=3,
        created_at=datetime.now(UTC),
    )
    item = render_notification(notification)
    assert item.body and "None" not in item.body
    assert item.target == f"/notifications?id={item.id}"
    available = render_notification(notification, actor_name="Анна", chat_available=True)
    assert "Анна" in available.body and available.target == "/chats?chat_id=3"
