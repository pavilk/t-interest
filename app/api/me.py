from typing import Annotated

from fastapi import APIRouter, Path

from app.core.deps import CurrentUser, IdentityServiceDep, ProfileServiceDep
from app.schemas.errors import error_responses
from app.schemas.survey import MatchingInterests
from app.schemas.user import MeOut, OfficeOut, PublicProfile, UpdateMeRequest

router = APIRouter(tags=["profile"], responses=error_responses(401))


@router.get("/me")
async def get_me(user: CurrentUser, service: IdentityServiceDep) -> MeOut:
    return await service.get_me(user.id)


@router.patch("/me", responses=error_responses(422))
async def update_me(data: UpdateMeRequest, user: CurrentUser, service: IdentityServiceDep) -> MeOut:
    return await service.update_me(user.id, data)


@router.get("/offices")
async def list_offices(user: CurrentUser, service: IdentityServiceDep) -> list[OfficeOut]:
    return await service.list_offices()


@router.get("/users/{user_id}", responses=error_responses(404, 422))
async def get_public_profile(
    user_id: Annotated[int, Path(ge=1, le=2_147_483_647)],
    user: CurrentUser,
    service: ProfileServiceDep,
) -> PublicProfile:
    """Публичная карточка коллеги с аватаром, интересами и активными текстовыми ответами."""
    return await service.get_public_profile(user_id)


@router.get("/me/interests")
async def get_my_interests(user: CurrentUser, service: ProfileServiceDep) -> MatchingInterests:
    """Одобренные поднаправления и явно выбранные категории текущего пользователя."""
    return await service.get_interests(user.id)
