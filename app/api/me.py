from typing import Annotated

from fastapi import APIRouter, Depends, Path, status

from app.core.account_deps import AccountServiceDep
from app.core.deps import CurrentUser, IdentityServiceDep, ProfileServiceDep, limit_password_changes
from app.schemas.account import DeleteAccountRequest
from app.schemas.errors import error_responses
from app.schemas.survey import MatchingInterests
from app.schemas.user import MeOut, OfficeOut, PublicProfile, UpdateMeRequest

router = APIRouter(tags=["profile"], responses=error_responses(401, 403))


@router.get("/me")
async def get_me(user: CurrentUser, service: IdentityServiceDep) -> MeOut:
    return await service.get_me(user.id)


@router.put(
    "/me/onboarding", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses(404)
)
async def complete_onboarding(user: CurrentUser, service: IdentityServiceDep) -> None:
    """Запомнить переход с приветственного экрана к анкете."""
    await service.mark_onboarding_seen(user.id)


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


@router.delete(
    "/me",
    dependencies=[Depends(limit_password_changes, scope="function")],
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(404, 422),
)
async def delete_account(
    data: DeleteAccountRequest, user: CurrentUser, service: AccountServiceDep
) -> None:
    """Удалить личные данные, сохранить обезличенную историю и отозвать все сессии."""
    await service.delete_account(user.id, data)
