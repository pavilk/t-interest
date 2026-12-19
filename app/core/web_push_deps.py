from typing import Annotated
from uuid import UUID

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.deps import CurrentUser, SessionDep, SettingsDep, _bearer
from app.core.errors import UnauthorizedError
from app.core.security import decode_session_token
from app.repositories.web_push import SqlPushRepository
from app.services.web_push import WebPushService


def get_web_push_service(session: SessionDep, settings: SettingsDep) -> WebPushService:
    return WebPushService(SqlPushRepository(session), settings)


WebPushServiceDep = Annotated[WebPushService, Depends(get_web_push_service)]


def get_push_session(
    user: CurrentUser,
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> UUID:
    if credentials is None:
        raise UnauthorizedError("not_authenticated", "Нужна авторизация")
    return decode_session_token(credentials.credentials, "access", settings)[2]


PushSessionDep = Annotated[UUID, Depends(get_push_session)]


_preview_bearer = HTTPBearer(scheme_name="PushPreview", auto_error=False)


def get_preview_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_preview_bearer)],
) -> str:
    if credentials is None:
        raise UnauthorizedError("not_authenticated", "Нужна авторизация")
    return credentials.credentials


PreviewTokenDep = Annotated[str, Depends(get_preview_token)]
