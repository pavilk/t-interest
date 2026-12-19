from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_outbox, get_session
from app.repositories.notification import SqlNotificationRepository
from app.repositories.web_push import SqlPushRepository
from app.services.notifications import NotificationService
from app.services.web_push import WebPushService


def get_notification_service(
    session: Annotated[AsyncSession, Depends(get_session, scope="function")],
    settings: Annotated[Settings, Depends(get_settings)],
) -> NotificationService:
    return NotificationService(
        SqlNotificationRepository(session),
        get_outbox(session),
        WebPushService(SqlPushRepository(session), settings),
    )


NotificationServiceDep = Annotated[NotificationService, Depends(get_notification_service)]
