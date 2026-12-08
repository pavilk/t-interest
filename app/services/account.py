from datetime import UTC, datetime
from secrets import token_urlsafe
from uuid import uuid4

from anyio import to_thread

from app.core.errors import NotFoundError, UnauthorizedError
from app.core.security import verify_password
from app.models import UserRole
from app.repositories.account import AccountRepository
from app.repositories.interfaces import UserRepository
from app.schemas.account import DeleteAccountRequest
from app.services.notifier import ChatEventSink, SessionRevoked


class AccountService:
    def __init__(
        self, users: UserRepository, accounts: AccountRepository, events: ChatEventSink
    ) -> None:
        self._users = users
        self._accounts = accounts
        self._events = events

    async def delete_account(self, user_id: int, data: DeleteAccountRequest) -> None:
        # Lock groups before users: inserting a legacy successor membership
        # needs a User FK lock, which must not wait on a deleter holding the
        # successor User row while it waits on our group lock.
        await self._accounts.lock_groups_for_deletion(user_id)
        user = await self._users.get_by_id_for_update(user_id)
        if user is None or user.is_deleted:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        valid = await to_thread.run_sync(
            verify_password, data.current_password.get_secret_value(), user.password_hash
        )
        if not valid:
            raise UnauthorizedError("invalid_current_password", "Неверный текущий пароль")
        # Logout also locks sessions before subscriptions.
        await self._users.revoke_all_auth_sessions(user_id, datetime.now(UTC))
        await self._accounts.remove_personal_data(user_id)
        user.name = "Удалённый пользователь"
        user.email = f"{uuid4().hex}@deleted.invalid"
        # No password can verify against this deliberately unusable credential.
        user.password_hash = f"deleted:{token_urlsafe(48)}"
        user.about = None
        user.last_name = None
        user.position = None
        user.age = None
        user.show_age = False
        user.office_id = None
        user.role = UserRole.USER
        user.survey_completed = False
        user.onboarding_seen = False
        user.is_deleted = True
        self._events.add(SessionRevoked(user_id=user_id, session_id=None))
