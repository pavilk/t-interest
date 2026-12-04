from uuid import UUID

from fastapi import APIRouter

from app.core.deps import CurrentUser, SurveyCompletedUser
from app.core.web_push_deps import PushSessionDep, WebPushServiceDep
from app.schemas.errors import error_responses
from app.schemas.web_push import PushConfigOut, PushSubscriptionIn, PushSubscriptionOut

router = APIRouter(prefix="/me/push", tags=["push"])


@router.get("/config", responses=error_responses(401))
async def config(user: CurrentUser, service: WebPushServiceDep) -> PushConfigOut:
    return service.config()


@router.post("/subscriptions", responses=error_responses(401, 403, 409, 422, 503))
async def subscribe(
    data: PushSubscriptionIn,
    user: SurveyCompletedUser,
    sid: PushSessionDep,
    service: WebPushServiceDep,
) -> PushSubscriptionOut:
    return PushSubscriptionOut(id=await service.subscribe(user.id, sid, data))


@router.delete("/subscriptions/{subscription_id}", status_code=204, responses=error_responses(401))
async def unsubscribe(
    subscription_id: UUID, sid: PushSessionDep, service: WebPushServiceDep
) -> None:
    await service.unsubscribe(sid, subscription_id)
