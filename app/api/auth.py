"""Ручки входа. Роутер только принимает запрос, зовёт сервис и отдаёт ответ."""

from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.security import HTTPAuthorizationCredentials

from app.core.deps import CurrentUser, IdentityServiceDep, _bearer, limit_password_changes
from app.core.errors import UnauthorizedError
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
)
from app.schemas.errors import error_responses
from app.schemas.user import OfficeOut

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/offices")
async def list_registration_offices(service: IdentityServiceDep) -> list[OfficeOut]:
    """Офисы, доступные для выбора при регистрации."""
    return await service.list_offices()


@router.post(
    "/register",
    dependencies=[Depends(limit_password_changes, scope="function")],
    status_code=status.HTTP_201_CREATED,
    responses=error_responses(409, 422),
)
async def register(data: RegisterRequest, service: IdentityServiceDep) -> TokenPair:
    return await service.register(data)


@router.post(
    "/login",
    dependencies=[Depends(limit_password_changes, scope="function")],
    responses=error_responses(401, 403),
)
async def login(data: LoginRequest, service: IdentityServiceDep) -> TokenPair:
    return await service.login(data)


@router.post("/refresh", responses=error_responses(401, 403))
async def refresh(data: RefreshRequest, service: IdentityServiceDep) -> TokenPair:
    return await service.refresh(data.refresh_token)


@router.post(
    "/change-password",
    dependencies=[Depends(limit_password_changes, scope="function")],
    status_code=status.HTTP_204_NO_CONTENT,
    responses=error_responses(401, 404, 422),
)
async def change_password(
    data: ChangePasswordRequest, user: CurrentUser, service: IdentityServiceDep
) -> None:
    """Сменить пароль после проверки текущего. Выданные JWT действуют до истечения срока."""
    await service.change_password(user.id, data)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, responses=error_responses(401, 403))
async def logout(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    service: IdentityServiceDep,
) -> None:
    if credentials is None:
        raise UnauthorizedError("not_authenticated", "Нужна авторизация")
    await service.logout(credentials.credentials)
