from typing import Annotated

from fastapi import APIRouter, File, Path, UploadFile, status
from fastapi.responses import Response
from pydantic import WithJsonSchema
from starlette.concurrency import run_in_threadpool

from app.core.deps import AvatarServiceDep, CurrentUser
from app.core.errors import PayloadTooLargeError
from app.schemas.avatar import AvatarGallery, AvatarOut, SelectAvatarRequest
from app.schemas.errors import error_responses
from app.services.avatar import MAX_AVATAR_BYTES, prepare_avatar

router = APIRouter(tags=["profile"], responses=error_responses(401, 404, 422))
PositiveId = Annotated[int, Path(ge=1, le=2_147_483_647)]


@router.post(
    "/me/avatars", status_code=status.HTTP_201_CREATED, responses=error_responses(409, 413)
)
async def upload_avatar(
    file: Annotated[UploadFile, File(), WithJsonSchema({"type": "string", "format": "binary"})],
    user: CurrentUser,
    service: AvatarServiceDep,
) -> AvatarOut:
    """Загрузить JPEG/PNG/WebP до 5 МиБ и сделать текущим. Максимум 20 фото."""
    try:
        data = await file.read()
        if len(data) > MAX_AVATAR_BYTES:
            raise PayloadTooLargeError("avatar_too_large", "Файл превышает 5 МиБ")
        image = await run_in_threadpool(prepare_avatar, data)
        return await service.upload(user.id, image)
    finally:
        await file.close()


@router.get("/me/avatar")
async def current_avatar(user: CurrentUser, service: AvatarServiceDep) -> AvatarOut | None:
    return await service.current(user.id)


@router.get("/users/{user_id}/avatars")
async def avatar_gallery(
    user_id: PositiveId, user: CurrentUser, service: AvatarServiceDep
) -> AvatarGallery:
    """Текущий аватар и предыдущие фото от новых к старым. Доступно всем коллегам."""
    return await service.gallery(user_id)


@router.put("/me/avatar")
async def select_avatar(
    data: SelectAvatarRequest, user: CurrentUser, service: AvatarServiceDep
) -> AvatarOut | None:
    """Выбрать своё фото. avatar_id=null сбрасывает аватар, сохраняя галерею."""
    return await service.select(user.id, data.avatar_id)


@router.delete("/me/avatars/{avatar_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_avatar(
    avatar_id: PositiveId, user: CurrentUser, service: AvatarServiceDep
) -> None:
    """Удалить фото. Удаление текущего возвращает заглушку."""
    await service.delete(user.id, avatar_id)


@router.get(
    "/avatars/{avatar_id}/image",
    response_class=Response,
    responses={
        200: {"content": {"image/webp": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
async def avatar_image(
    avatar_id: PositiveId, user: CurrentUser, service: AvatarServiceDep
) -> Response:
    return Response(
        await service.image(avatar_id),
        media_type="image/webp",
        headers={"Cache-Control": "private, no-store"},
    )
