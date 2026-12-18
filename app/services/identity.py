from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from app.core.config import Settings
from app.core.errors import (
    ConflictError,
    DomainValidationError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
)
from app.core.security import (
    TokenType,
    create_token,
    decode_session_token,
    hash_password,
    run_password_work,
    verify_password,
)
from app.models import AuthSession, Office, User, UserRole
from app.repositories.interfaces import OfficeRepository, UserRepository
from app.schemas.auth import ChangePasswordRequest, LoginRequest, RegisterRequest, TokenPair
from app.schemas.user import MeOut, OfficeOut, PublicIdentityOut, UpdateMeRequest
from app.services.avatar import AvatarService
from app.services.notifier import ChatEventSink, SessionRevoked

# Хэш для сравнения, когда пользователя нет: вход по несуществующему email
# занимает столько же времени, сколько по существующему.
_DUMMY_PASSWORD_HASH = hash_password("dummy-password-for-timing")


def require_moderator(user: User) -> None:
    if user.role not in (UserRole.MODERATOR, UserRole.ADMIN):
        raise ForbiddenError("forbidden", "Недостаточно прав")


def require_unbanned(user: User) -> None:
    if user.banned_at is not None:
        raise ForbiddenError("account_banned", "Аккаунт заблокирован")


def require_valid_session(user: User | None, session: AuthSession | None, user_id: int) -> None:
    if (
        user is None
        or user.is_deleted
        or session is None
        or session.user_id != user_id
        or session.expires_at <= datetime.now(UTC)
    ):
        raise UnauthorizedError("invalid_token", "Токен недействителен")
    require_unbanned(user)
    if session.revoked_at is not None:
        raise UnauthorizedError("invalid_token", "Токен недействителен")


@dataclass(frozen=True)
class AuthenticatedUser:
    user_id: int
    expires_at: datetime  # когда истечёт access-токен: WS-соединение закрывается в этот момент
    session_id: UUID | None = None


class IdentityService:
    """Регистрация, вход, токены и профиль текущего пользователя."""

    def __init__(
        self,
        users: UserRepository,
        offices: OfficeRepository,
        settings: Settings,
        avatars: AvatarService | None = None,
        events: ChatEventSink | None = None,
    ) -> None:
        self._events = events
        self._avatars = avatars
        self._users = users
        self._offices = offices
        self._settings = settings

    async def register(self, data: RegisterRequest) -> TokenPair:
        email = data.email.lower()
        domain = email.rsplit("@", 1)[1]
        if domain not in self._settings.allowed_domains:
            raise DomainValidationError(
                "email_domain_not_allowed", "Регистрация доступна только с корпоративной почты"
            )
        await self._get_office(data.office_id)
        if await self._users.get_by_email(email) is not None:
            raise ConflictError("email_taken", "Пользователь с такой почтой уже есть")
        user = await self._users.add(
            User(
                email=email,
                password_hash=await run_password_work(hash_password, data.password),
                name=data.name.strip(),
                office_id=data.office_id,
                role=UserRole.USER,
                survey_completed=False,
            )
        )
        if user is None:
            raise ConflictError("email_taken", "Пользователь с такой почтой уже есть")
        return await self._new_session(user.id)

    async def login(self, data: LoginRequest) -> TokenPair:
        user = await self._users.get_by_email(data.email.lower())
        password_hash = user.password_hash if user is not None else _DUMMY_PASSWORD_HASH
        if (
            not await run_password_work(verify_password, data.password, password_hash)
            or user is None
        ):
            # одна ошибка для «нет пользователя» и «неверный пароль»
            raise UnauthorizedError("invalid_credentials", "Неверная почта или пароль")
        return await self._new_session(user.id)

    async def change_password(self, user_id: int, data: ChangePasswordRequest) -> None:
        # Refresh after acquiring the lock: concurrent changes must verify the latest hash.
        user = await self._users.get_by_id_for_update(user_id)
        if user is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        require_unbanned(user)
        # AnyIO's bounded worker pool keeps Argon2 off the HTTP/WS event loop.
        valid = await run_password_work(
            verify_password, data.current_password.get_secret_value(), user.password_hash
        )
        if not valid:
            raise UnauthorizedError("invalid_current_password", "Неверный текущий пароль")
        user.password_hash = await run_password_work(
            hash_password, data.new_password.get_secret_value()
        )

    async def _validate_token(
        self, token: str, token_type: TokenType, *, lock: bool = False
    ) -> tuple[User, AuthSession, datetime]:
        user_id, expiry, sid = decode_session_token(token, token_type, self._settings)
        session = await (
            self._users.get_auth_session_for_update(sid)
            if lock
            else self._users.get_auth_session(sid)
        )
        user = await self._users.get_by_id(user_id)
        require_valid_session(user, session, user_id)
        assert user is not None and session is not None
        return user, session, min(expiry, session.expires_at)

    async def refresh(self, refresh_token: str) -> TokenPair:
        user, session, _ = await self._validate_token(refresh_token, "refresh", lock=True)
        return self._issue_tokens(user.id, session)

    async def authenticate_access(self, access_token: str) -> AuthenticatedUser:
        user, session, expiry = await self._validate_token(access_token, "access")
        return AuthenticatedUser(user.id, expiry, session.id)

    async def logout(self, access_token: str) -> None:
        user, session, _ = await self._validate_token(access_token, "access", lock=True)
        await self._users.revoke_auth_session(session.id, datetime.now(UTC))
        if self._events is not None:
            self._events.add(SessionRevoked(user.id, session.id))

    async def authenticate_for_chat(self, access_token: str) -> AuthenticatedUser:
        user, session, expiry = await self._validate_token(access_token, "access")
        if not user.survey_completed:
            raise ForbiddenError("survey_required", "Сначала заполни анкету")
        return AuthenticatedUser(user.id, expiry, session.id)

    async def get_me(self, user_id: int) -> MeOut:
        user = await self._get_user(user_id)
        office = await self._get_office(user.office_id)
        result = self._to_me(user, office)
        if self._avatars is not None:
            result.avatar = await self._avatars.current(user_id)
        return result

    async def update_me(self, user_id: int, data: UpdateMeRequest) -> MeOut:
        # Serialize with account deletion; refresh an authentication-loaded row.
        user = await self._users.get_by_id_for_update(user_id)
        if user is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        if data.office_id is not None:
            await self._get_office(data.office_id)
            user.office_id = data.office_id
        if data.name is not None:
            user.name = data.name.strip()
        if data.about is not None:
            user.about = data.about.strip() or None
        for field in ("last_name", "position", "age", "show_age"):
            if field in data.model_fields_set:
                setattr(user, field, getattr(data, field))
        # изменения объекта попадут в БД при commit в get_session
        office = await self._get_office(user.office_id)
        result = self._to_me(user, office)
        if self._avatars is not None:
            result.avatar = await self._avatars.current(user_id)
        return result

    async def list_offices(self) -> list[OfficeOut]:
        return [OfficeOut.model_validate(o) for o in await self._offices.list_all()]

    async def has_completed_survey(self, user_id: int) -> bool:
        return (await self._get_user(user_id)).survey_completed

    async def lock_for_survey(self, user_id: int) -> None:
        user = await self._users.get_by_id_for_update(user_id)
        if user is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        require_unbanned(user)

    async def lock_active_users(self, user_ids: Sequence[int]) -> None:
        # Always acquire users before Match rows and membership FK checks.
        # NO KEY UPDATE serializes deletion but allows a legacy group ownership
        # transfer to insert its successor's FK while we wait on the other user.
        for user_id in sorted(set(user_ids)):
            user = await self._users.get_by_id_for_update(user_id, no_key_update=True)
            if user is None or user.banned_at is not None:
                raise NotFoundError("user_not_found", "Пользователь не найден")

    async def mark_survey_completed(self, user_id: int) -> MeOut:
        user = await self._get_user(user_id)
        user.survey_completed = True
        user.onboarding_seen = True
        return await self.get_me(user_id)

    async def mark_onboarding_seen(self, user_id: int) -> None:
        user = await self._users.get_by_id_for_update(user_id, no_key_update=True)
        if user is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        require_unbanned(user)
        user.onboarding_seen = True

    async def get_locations(self, user_ids: Sequence[int]) -> dict[int, tuple[int, str]]:
        if not user_ids:
            return {}
        users = await self._users.list_by_ids(user_ids)
        offices = {office.id: office for office in await self._offices.list_all()}
        return {
            user.id: (user.office_id, offices[user.office_id].city)
            for user in users
            if user.office_id is not None
        }

    async def get_public_profiles(self, user_ids: Sequence[int]) -> dict[int, PublicIdentityOut]:
        if not user_ids:
            return {}
        users = await self._users.list_by_ids(user_ids)
        offices = {office.id: office for office in await self._offices.list_all()}
        avatars = await self._avatars.current_for_users(user_ids) if self._avatars else {}
        return {
            user.id: PublicIdentityOut(
                avatar=avatars.get(user.id),
                id=user.id,
                name=user.name,
                last_name=user.last_name,
                position=user.position,
                age=user.age if user.show_age else None,
                about=user.about,
                office=OfficeOut.model_validate(offices[user.office_id]),
            )
            for user in users
            if user.office_id is not None
        }

    async def _get_user(self, user_id: int) -> User:
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        return user

    async def _get_office(self, office_id: int | None) -> Office:
        office = await self._offices.get_by_id(office_id) if office_id is not None else None
        if office is None:
            raise DomainValidationError("office_not_found", "Офис не найден")
        return office

    async def _new_session(self, user_id: int) -> TokenPair:
        # Serialize session creation with account deletion and moderation.
        user = await self._users.get_by_id_for_update(user_id)
        if user is None:
            raise UnauthorizedError("invalid_token", "Токен недействителен")
        require_unbanned(user)
        session = await self._users.add_auth_session(
            AuthSession(
                id=uuid4(),
                user_id=user_id,
                expires_at=datetime.now(UTC)
                + timedelta(days=self._settings.refresh_token_ttl_days),
            )
        )
        return self._issue_tokens(user_id, session)

    def _issue_tokens(self, user_id: int, session: AuthSession) -> TokenPair:
        return TokenPair(
            access_token=create_token(
                user_id,
                "access",
                self._settings,
                session_id=session.id,
                expires_at=session.expires_at,
            ),
            refresh_token=create_token(
                user_id,
                "refresh",
                self._settings,
                session_id=session.id,
                expires_at=session.expires_at,
            ),
        )

    @staticmethod
    def _to_me(user: User, office: Office) -> MeOut:
        return MeOut(
            id=user.id,
            email=user.email,
            name=user.name,
            last_name=user.last_name,
            position=user.position,
            age=user.age,
            show_age=bool(user.show_age),
            about=user.about,
            office=OfficeOut.model_validate(office),
            role=user.role,
            survey_completed=user.survey_completed,
            onboarding_seen=bool(user.onboarding_seen or user.survey_completed),
        )
