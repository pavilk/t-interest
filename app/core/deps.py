"""DI: здесь собираются репозитории и сервисы для роутеров.

Роутеры получают готовый сервис через `...ServiceDep` и ничего не знают про сессию и SQL.
В API-тестах подменяются `get_*_repository` (на фейки) и `get_settings`,
тогда база не нужна. Новый модуль добавляет сюда свои `get_*_repository` и `get_*_service`.
"""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Annotated, Protocol

from anyio import CapacityLimiter
from fastapi import Depends
from fastapi.requests import HTTPConnection
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import EventPublisher, get_event_publisher, get_outbox, get_session, session_scope
from app.core.errors import ForbiddenError, UnauthorizedError
from app.core.notification_deps import NotificationServiceDep as NotificationServiceDep
from app.core.rate_limit import RateLimiter, TokenBucketLimiter
from app.core.security import decode_session_token
from app.models import User
from app.repositories.avatar import SqlAvatarRepository
from app.repositories.chat import SqlChatRepository
from app.repositories.group import SqlGroupRepository
from app.repositories.interest import SqlInterestRepository
from app.repositories.interfaces import (
    AvatarRepository,
    ChatRepository,
    GroupRepository,
    InterestRepository,
    MatchRepository,
    OfficeRepository,
    SearchRepository,
    SurveyRepository,
    UserRepository,
)
from app.repositories.match import SqlMatchRepository
from app.repositories.office import SqlOfficeRepository
from app.repositories.search import SqlSearchRepository
from app.repositories.survey import SqlSurveyRepository
from app.repositories.user import SqlUserRepository
from app.repositories.web_push import SqlPushRepository
from app.services.avatar import AvatarService
from app.services.chat import ChatService
from app.services.groups import GroupService
from app.services.identity import (
    AuthenticatedUser,
    IdentityService,
    require_moderator,
    require_valid_session,
)
from app.services.matching import MatchingService
from app.services.notifier import ChatEventSink
from app.services.profile import ProfileService
from app.services.search import SearchService
from app.services.survey import SurveyService
from app.services.web_push import WebPushService

# scope="function": commit в get_session выполняется до отправки ответа, а не после
SessionDep = Annotated[AsyncSession, Depends(get_session, scope="function")]
SettingsDep = Annotated[Settings, Depends(get_settings)]

# --- репозитории ---


def get_user_repository(session: SessionDep) -> UserRepository:
    return SqlUserRepository(session)


def get_office_repository(session: SessionDep) -> OfficeRepository:
    return SqlOfficeRepository(session)


def get_chat_repository(session: SessionDep) -> ChatRepository:
    return SqlChatRepository(session)


UserRepositoryDep = Annotated[UserRepository, Depends(get_user_repository)]
OfficeRepositoryDep = Annotated[OfficeRepository, Depends(get_office_repository)]
ChatRepositoryDep = Annotated[ChatRepository, Depends(get_chat_repository)]

# --- события и лимиты ---


async def limit_password_changes(conn: HTTPConnection) -> AsyncIterator[None]:
    """Shared password-work admission before login/register/CurrentUser opens a transaction."""
    limiter: CapacityLimiter = conn.app.state.password_change_slots
    async with limiter:
        yield


def get_chat_events(session: SessionDep) -> ChatEventSink:
    """Outbox сессии запроса: события уйдут в WS только после commit в get_session."""
    return get_outbox(session)


def get_rate_limiter(conn: HTTPConnection, settings: SettingsDep) -> RateLimiter:
    """Один лимитер на приложение: общий для REST и WS."""
    limiter: RateLimiter | None = getattr(conn.app.state, "rate_limiter", None)
    if limiter is None:
        limiter = TokenBucketLimiter(settings.chat_rate_per_second, settings.chat_rate_burst)
        conn.app.state.rate_limiter = limiter
    return limiter


ChatEventsDep = Annotated[ChatEventSink, Depends(get_chat_events)]
RateLimiterDep = Annotated[RateLimiter, Depends(get_rate_limiter)]


def get_avatar_repository(session: SessionDep) -> AvatarRepository:
    return SqlAvatarRepository(session)


AvatarRepositoryDep = Annotated[AvatarRepository, Depends(get_avatar_repository)]


def get_avatar_service(avatars: AvatarRepositoryDep, users: UserRepositoryDep) -> AvatarService:
    return AvatarService(avatars, users)


AvatarServiceDep = Annotated[AvatarService, Depends(get_avatar_service)]

# --- сервисы ---


def get_identity_service(
    users: UserRepositoryDep,
    offices: OfficeRepositoryDep,
    settings: SettingsDep,
    avatars: AvatarServiceDep,
    events: ChatEventsDep,
) -> IdentityService:
    return IdentityService(users, offices, settings, avatars, events)


def get_chat_service(
    chats: ChatRepositoryDep,
    events: ChatEventsDep,
    limiter: RateLimiterDep,
    avatars: AvatarServiceDep,
    settings: SettingsDep,
    session: SessionDep,
) -> ChatService:
    return ChatService(
        chats, events, limiter, avatars, WebPushService(SqlPushRepository(session), settings)
    )


IdentityServiceDep = Annotated[IdentityService, Depends(get_identity_service)]
ChatServiceDep = Annotated[ChatService, Depends(get_chat_service)]


def get_survey_repository(session: SessionDep) -> SurveyRepository:
    return SqlSurveyRepository(session)


def get_interest_repository(session: SessionDep) -> InterestRepository:
    return SqlInterestRepository(session)


SurveyRepositoryDep = Annotated[SurveyRepository, Depends(get_survey_repository)]
InterestRepositoryDep = Annotated[InterestRepository, Depends(get_interest_repository)]


def get_survey_service(
    surveys: SurveyRepositoryDep, interests: InterestRepositoryDep, identity: IdentityServiceDep
) -> SurveyService:
    return SurveyService(surveys, interests, identity)


SurveyServiceDep = Annotated[SurveyService, Depends(get_survey_service)]


def get_group_repository(session: SessionDep) -> GroupRepository:
    return SqlGroupRepository(session)


GroupRepositoryDep = Annotated[GroupRepository, Depends(get_group_repository)]


def get_group_service(
    groups: GroupRepositoryDep,
    interests: InterestRepositoryDep,
    users: UserRepositoryDep,
    chats: ChatServiceDep,
    survey: SurveyServiceDep,
    identity: IdentityServiceDep,
    notifications: NotificationServiceDep,
) -> GroupService:
    return GroupService(groups, interests, users, chats, survey, identity, notifications)


GroupServiceDep = Annotated[GroupService, Depends(get_group_service)]


def get_search_repository(session: SessionDep) -> SearchRepository:
    return SqlSearchRepository(session)


SearchRepositoryDep = Annotated[SearchRepository, Depends(get_search_repository)]


def get_search_service(
    search: SearchRepositoryDep, identity: IdentityServiceDep, groups: GroupServiceDep
) -> SearchService:
    return SearchService(search, identity, groups)


SearchServiceDep = Annotated[SearchService, Depends(get_search_service)]


def get_profile_service(identity: IdentityServiceDep, survey: SurveyServiceDep) -> ProfileService:
    return ProfileService(identity, survey)


ProfileServiceDep = Annotated[ProfileService, Depends(get_profile_service)]


def get_match_repository(session: SessionDep) -> MatchRepository:
    return SqlMatchRepository(session)


MatchRepositoryDep = Annotated[MatchRepository, Depends(get_match_repository)]


def get_matching_service(
    matches: MatchRepositoryDep,
    survey: SurveyServiceDep,
    identity: IdentityServiceDep,
    chat: ChatServiceDep,
    notifications: NotificationServiceDep,
) -> MatchingService:
    # chat собран на той же SessionDep: пара и личный чат коммитятся вместе
    return MatchingService(matches, survey, identity, chat, notifications)


MatchingServiceDep = Annotated[MatchingService, Depends(get_matching_service)]

# --- текущий пользователь ---

_bearer = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    users: UserRepositoryDep,
    settings: SettingsDep,
) -> User:
    if credentials is None:
        raise UnauthorizedError("not_authenticated", "Нужна авторизация")
    user_id, _, sid = decode_session_token(credentials.credentials, "access", settings)
    session = await users.get_auth_session(sid)
    user = await users.get_by_id(user_id)
    require_valid_session(user, session, user_id)
    assert user is not None
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def get_moderator(user: CurrentUser) -> User:
    require_moderator(user)
    return user


Moderator = Annotated[User, Depends(get_moderator)]


async def require_survey_completed(user: CurrentUser) -> User:
    """Для всех ручек после анкеты: рекомендации, группы, чаты, поиск."""
    if not user.survey_completed:
        raise ForbiddenError("survey_required", "Сначала заполни анкету")
    return user


SurveyCompletedUser = Annotated[User, Depends(require_survey_completed)]

# --- WebSocket: сессия на каждый фрейм, а не на соединение ---


class ChatUnits(Protocol):
    """То, что нужно WS-эндпоинту. В API-тестах подменяется версией на фейках."""

    async def authenticate(self, access_token: str) -> AuthenticatedUser: ...
    def chat_service(self) -> AbstractAsyncContextManager[ChatService]: ...


class ChatUnitFactory:
    """Собирает сервисы на короткую сессию. Не зависит от SessionDep: соединение живёт долго."""

    def __init__(
        self, settings: Settings, publisher: EventPublisher | None, limiter: RateLimiter
    ) -> None:
        self._settings = settings
        self._publisher = publisher
        self._limiter = limiter

    async def authenticate(self, access_token: str) -> AuthenticatedUser:
        async with session_scope() as session:
            service = IdentityService(
                SqlUserRepository(session), SqlOfficeRepository(session), self._settings
            )
            return await service.authenticate_for_chat(access_token)

    @asynccontextmanager
    async def chat_service(self) -> AsyncIterator[ChatService]:
        """На выходе — commit, затем события уходят в WS-соединения."""
        async with session_scope(self._publisher) as session:
            yield ChatService(
                SqlChatRepository(session),
                get_outbox(session),
                self._limiter,
                push=WebPushService(SqlPushRepository(session), self._settings),
            )


def get_chat_units(
    conn: HTTPConnection, settings: SettingsDep, limiter: RateLimiterDep
) -> ChatUnits:
    return ChatUnitFactory(settings, get_event_publisher(conn), limiter)


ChatUnitsDep = Annotated[ChatUnits, Depends(get_chat_units)]
