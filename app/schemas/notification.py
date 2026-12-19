from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.models import NotificationKind


class NotificationOut(BaseModel):
    id: UUID
    kind: NotificationKind
    title: str
    body: str
    target: str
    created_at: datetime
    read_at: datetime | None


class NotificationPage(BaseModel):
    items: list[NotificationOut]
    next_cursor: str | None
    unread_count: int
