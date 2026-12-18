from typing import Annotated

from fastapi import APIRouter, Body, File, Form, Path, Query, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.core.deps import CurrentUser, GroupServiceDep, Moderator, SurveyCompletedUser
from app.core.errors import PayloadTooLargeError
from app.models import GroupStatus
from app.schemas.errors import error_responses
from app.schemas.group import (
    CreateGroup,
    GroupChangeInput,
    GroupChangeOut,
    GroupMemberOut,
    GroupOut,
    JoinGroupOut,
    RejectGroup,
)
from app.services.avatar import MAX_AVATAR_BYTES, prepare_avatar

router = APIRouter(tags=["groups"], responses=error_responses(401, 403, 404, 409, 422))
GroupId = Annotated[int, Path(ge=1, le=2_147_483_647)]


@router.post("/groups", status_code=201)
async def create(
    data: CreateGroup, user: SurveyCompletedUser, service: GroupServiceDep
) -> GroupOut:
    return await service.create_request(user.id, data)


@router.get("/groups/{group_id}")
async def get(group_id: GroupId, user: CurrentUser, service: GroupServiceDep) -> GroupOut:
    return await service.get(group_id, user)


@router.get("/groups/{group_id}/members")
async def members(
    group_id: GroupId,
    user: CurrentUser,
    service: GroupServiceDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    after_id: Annotated[int, Query(ge=0, le=2_147_483_647)] = 0,
) -> list[GroupMemberOut]:
    return await service.members(group_id, user, limit, after_id)


@router.post("/groups/{group_id}/close", status_code=204)
async def close(group_id: GroupId, user: CurrentUser, service: GroupServiceDep) -> None:
    await service.close(group_id, user.id)


@router.post("/groups/{group_id}/changes", status_code=201, responses=error_responses(413))
async def submit_change(
    group_id: GroupId,
    user: SurveyCompletedUser,
    service: GroupServiceDep,
    name: Annotated[str, Form()],
    interest_ids: Annotated[list[int], Form()],
    description: Annotated[str, Form()] = "",
    expected_version: Annotated[int, Form(ge=0)] = 0,
    remove_avatar: Annotated[bool, Form()] = False,
    file: Annotated[UploadFile | None, File()] = None,
) -> GroupChangeOut:
    image = None
    try:
        if file is not None:
            raw = await file.read(MAX_AVATAR_BYTES + 1)
            if len(raw) > MAX_AVATAR_BYTES:
                raise PayloadTooLargeError("avatar_too_large", "Файл превышает 5 МиБ")
            image = await run_in_threadpool(prepare_avatar, raw)
        try:
            data = GroupChangeInput(
                name=name,
                description=description,
                interest_ids=interest_ids,
                expected_version=expected_version,
                remove_avatar=remove_avatar,
            )
        except ValidationError as exc:
            raise RequestValidationError(exc.errors()) from exc
        return await service.submit_change(group_id, user.id, data, image)
    finally:
        if file is not None:
            await file.close()


@router.get("/groups/{group_id}/changes")
async def latest_change(
    group_id: GroupId, user: CurrentUser, service: GroupServiceDep
) -> GroupChangeOut | None:
    return await service.latest_change(group_id, user)


@router.get("/groups/{group_id}/avatar/image")
async def group_image(group_id: GroupId, user: CurrentUser, service: GroupServiceDep) -> Response:
    return Response(
        await service.image(group_id, user),
        media_type="image/webp",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/groups/{group_id}/changes/{change_id}/avatar/image")
async def change_image(
    group_id: GroupId, change_id: GroupId, user: CurrentUser, service: GroupServiceDep
) -> Response:
    return Response(
        await service.image(group_id, user, change_id),
        media_type="image/webp",
        headers={"Cache-Control": "private, no-store"},
    )


@router.get("/moderation/group-changes")
async def change_queue(
    user: Moderator,
    service: GroupServiceDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    before_id: Annotated[int | None, Query(ge=1, le=2_147_483_647)] = None,
) -> list[GroupChangeOut]:
    return await service.change_queue(limit, before_id)


@router.post("/moderation/group-changes/{change_id}/approve")
async def approve_change(
    change_id: GroupId, user: Moderator, service: GroupServiceDep
) -> GroupChangeOut:
    return await service.resolve_change(change_id, user.id, approve=True)


@router.post("/moderation/group-changes/{change_id}/reject")
async def reject_change(
    change_id: GroupId,
    user: Moderator,
    service: GroupServiceDep,
    data: Annotated[RejectGroup | None, Body()] = None,
) -> GroupChangeOut:
    return await service.resolve_change(
        change_id, user.id, approve=False, reason=data.reason if data else None
    )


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
