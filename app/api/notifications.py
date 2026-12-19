from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.core.deps import CurrentUser, NotificationServiceDep
from app.schemas.errors import error_responses
from app.schemas.notification import NotificationOut, NotificationPage

router = APIRouter(
    prefix="/me/notifications", tags=["notifications"], responses=error_responses(401, 403, 422)
)


@router.get("")
async def list_notifications(
    user: CurrentUser,
    service: NotificationServiceDep,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    cursor: Annotated[str | None, Query(max_length=32)] = None,
) -> NotificationPage:
    return await service.page(user.id, limit, cursor)


@router.get("/{notification_id}", responses=error_responses(404))
async def get_notification(
    notification_id: UUID, user: CurrentUser, service: NotificationServiceDep
) -> NotificationOut:
    return await service.get(user.id, notification_id)


@router.post("/{notification_id}/read", status_code=204, responses=error_responses(404))
async def read_notification(
    notification_id: UUID, user: CurrentUser, service: NotificationServiceDep
) -> None:
    await service.read(user.id, notification_id)
