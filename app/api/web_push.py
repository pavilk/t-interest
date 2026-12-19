from uuid import UUID

from fastapi import APIRouter, Response

from app.core.deps import CurrentUser, SurveyCompletedUser
from app.core.web_push_deps import PreviewTokenDep, PushSessionDep, WebPushServiceDep
from app.schemas.errors import error_responses
from app.schemas.web_push import (
    PushConfigOut,
    PushPreferences,
    PushPreviewOut,
    PushSubscriptionIn,
    PushSubscriptionOut,
)

router = APIRouter(tags=["push"])


@router.get("/me/push/config", responses=error_responses(401))
async def config(user: CurrentUser, service: WebPushServiceDep) -> PushConfigOut:
    return service.config()


@router.post("/me/push/subscriptions", responses=error_responses(401, 403, 409, 422, 503))
async def subscribe(
    data: PushSubscriptionIn,
    response: Response,
    user: SurveyCompletedUser,
    sid: PushSessionDep,
    service: WebPushServiceDep,
) -> PushSubscriptionOut:
    response.headers["Cache-Control"] = "no-store"
    return await service.subscribe(user.id, sid, data)


@router.delete(
    "/me/push/subscriptions/{subscription_id}", status_code=204, responses=error_responses(401)
)
async def unsubscribe(
    subscription_id: UUID, sid: PushSessionDep, service: WebPushServiceDep
) -> None:
    await service.unsubscribe(sid, subscription_id)


@router.patch(
    "/me/push/subscriptions/{subscription_id}/preferences",
    status_code=204,
    responses=error_responses(401, 404, 422),
)
async def update_preferences(
    subscription_id: UUID,
    preferences: PushPreferences,
    sid: PushSessionDep,
    service: WebPushServiceDep,
) -> None:
    await service.update_preferences(sid, subscription_id, preferences)


@router.get("/push/previews/{event_id}", responses=error_responses(401, 404))
async def preview(
    event_id: UUID, token: PreviewTokenDep, service: WebPushServiceDep, response: Response
) -> PushPreviewOut:
    response.headers["Cache-Control"] = "no-store"
    return await service.preview(event_id, token)
