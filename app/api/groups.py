from typing import Annotated

from fastapi import APIRouter, Body, Depends, Path, Query

from app.core.deps import CurrentUser, GroupServiceDep, SurveyCompletedUser
from app.models import GroupStatus, User
from app.schemas.errors import error_responses
from app.schemas.group import CreateGroup, GroupOut, JoinGroupOut, RejectGroup
from app.services.groups import require_moderator

router = APIRouter(tags=["groups"], responses=error_responses(401, 403, 404, 409, 422))
GroupId = Annotated[int, Path(ge=1, le=2_147_483_647)]


def moderator(user: CurrentUser) -> User:
    require_moderator(user)
    return user


Moderator = Annotated[User, Depends(moderator)]


@router.post("/groups", status_code=201)
async def create(
    data: CreateGroup, user: SurveyCompletedUser, service: GroupServiceDep
) -> GroupOut:
    return await service.create_request(user.id, data)


@router.get("/groups/{group_id}")
async def get(group_id: GroupId, user: SurveyCompletedUser, service: GroupServiceDep) -> GroupOut:
    return await service.get(group_id, user)


@router.post("/groups/{group_id}/join")
async def join(
    group_id: GroupId, user: SurveyCompletedUser, service: GroupServiceDep
) -> JoinGroupOut:
    return JoinGroupOut(chat_id=await service.join(group_id, user.id))


@router.post("/groups/{group_id}/leave", status_code=204)
async def leave(group_id: GroupId, user: SurveyCompletedUser, service: GroupServiceDep) -> None:
    await service.leave(group_id, user.id)


@router.get("/recommendations/groups")
async def recommendations(
    user: SurveyCompletedUser,
    service: GroupServiceDep,
    limit: Annotated[int, Query(ge=1, le=20)] = 20,
) -> list[GroupOut]:
    return await service.recommendations(user.id, limit)


@router.get("/moderation/groups")
async def moderation(
    user: Moderator,
    service: GroupServiceDep,
    status: GroupStatus = GroupStatus.PENDING,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    before_id: Annotated[int | None, Query(ge=1, le=2_147_483_647)] = None,
) -> list[GroupOut]:
    return await service.moderation(user, status, limit, before_id)


@router.post("/moderation/groups/{group_id}/approve")
async def approve(group_id: GroupId, user: Moderator, service: GroupServiceDep) -> GroupOut:
    return await service.approve(group_id, user.id)


@router.post("/moderation/groups/{group_id}/reject")
async def reject(
    group_id: GroupId,
    user: Moderator,
    service: GroupServiceDep,
    data: Annotated[RejectGroup | None, Body()] = None,
) -> GroupOut:
    return await service.reject(group_id, user.id, data.reason if data else None)
