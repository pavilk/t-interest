"""Интерфейсы репозиториев. Сервисы зависят только от них, а не от SQLAlchemy.

Реальные реализации — в соседних модулях (`SqlUserRepository` в user.py и т.д.),
фейки для unit-тестов — в tests/fakes/repositories.py.

Правила для каждого репозитория:
- принимает AsyncSession в конструкторе;
- никогда не вызывает commit (это делает get_session);
- вызывает flush, если после add нужен id;
- возвращает модели или простые значения, не Pydantic-схемы.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.models import (
    AnswerOption,
    AuthSession,
    Avatar,
    ChatType,
    Group,
    GroupChange,
    GroupMember,
    GroupMemberRole,
    GroupStatus,
    Interest,
    Match,
    Notification,
    NotificationKind,
    Office,
    Question,
    Report,
    ReportStatus,
    User,
    UserAnswer,
)


class SearchRepository(Protocol):
    async def find_people(self, query: str, viewer_id: int) -> Sequence[int]: ...

    async def find_groups(self, query: str) -> Sequence[Group]: ...


class UserRepository(Protocol):
    async def list_banned(
        self, limit: int, before_id: int | None, query: str
    ) -> Sequence[User]: ...
    async def get_by_id(self, user_id: int) -> User | None: ...

    async def get_by_id_for_update(
        self, user_id: int, *, no_key_update: bool = False
    ) -> User | None: ...

    async def list_by_ids(self, user_ids: Sequence[int]) -> Sequence[User]: ...

    async def get_by_email(self, email: str) -> User | None: ...

    async def add(self, user: User) -> User | None: ...

    async def add_auth_session(self, auth_session: AuthSession) -> AuthSession: ...

    async def get_auth_session(self, session_id: UUID) -> AuthSession | None: ...

    async def get_auth_session_for_update(self, session_id: UUID) -> AuthSession | None: ...

    async def revoke_auth_session(self, session_id: UUID, revoked_at: datetime) -> None: ...

    async def revoke_all_auth_sessions(self, user_id: int, revoked_at: datetime) -> None: ...


class OfficeRepository(Protocol):
    async def get_by_id(self, office_id: int) -> Office | None: ...

    async def list_all(self) -> Sequence[Office]: ...


class ReportRepository(Protocol):
    async def add(self, report: Report) -> int | None: ...

    async def list(
        self, status: ReportStatus, limit: int, before_id: int | None, *, group: bool = False
    ) -> Sequence[Report]: ...

    async def get_for_update(self, report_id: int, *, group: bool = False) -> Report | None: ...


class SurveyRepository(Protocol):
    async def list_active_text_answers(self, user_ids: Sequence[int]) -> Sequence[UserAnswer]: ...

    async def list_matching_candidate_ids(
        self,
        interest_ids: set[int],
        category_ids: set[int],
        office_id: int,
        excluded_user_ids: set[int],
        limit: int,
    ) -> Sequence[int]: ...

    async def get_user_matching_interests(
        self, user_ids: Sequence[int]
    ) -> dict[int, list[Interest]]: ...

    async def list_active_questions(self) -> Sequence[Question]: ...

    async def list_options(self, question_ids: Sequence[int]) -> Sequence[AnswerOption]: ...

    async def list_active_answers(self, user_id: int) -> Sequence[UserAnswer]: ...

    async def replace_active_answers(
        self, user_id: int, question_ids: Sequence[int], answers: Sequence[UserAnswer]
    ) -> None: ...


class InterestRepository(Protocol):
    async def get(self, interest_id: int, *, for_update: bool = False) -> Interest | None: ...

    async def find(
        self, name: str, parent_id: int | None, *, for_update: bool = False
    ) -> Interest | None: ...

    async def add_pending(self, name: str, parent_id: int | None) -> Interest: ...

    async def list_approved(self) -> Sequence[Interest]: ...

    async def replace_user_interests(self, user_id: int, interest_ids: set[int]) -> None: ...

    async def get_user_interest_ids(self, user_ids: Sequence[int]) -> dict[int, set[int]]: ...


class MatchRepository(Protocol):
    async def get_pair(self, user_a: int, user_b: int) -> Match | None: ...
    async def excluded_user_ids(self, user_id: int) -> set[int]: ...

    async def get_or_create_for_update(self, user_a: int, user_b: int) -> Match: ...


# --- chat ---


@dataclass(frozen=True)
class UserBriefView:
    id: int
    name: str


@dataclass(frozen=True)
class MessageView:
    id: int
    chat_id: int
    sender: UserBriefView | None
    text: str
    created_at: datetime
    client_msg_id: UUID | None


@dataclass(frozen=True)
class ChatSummaryView:
    """Чат глазами одного участника: собеседник, последнее сообщение, непрочитанные."""

    id: int
    type: ChatType
    group_id: int | None
    group_name: str | None
    peer: UserBriefView | None  # только для direct; None, если собеседника уже нет
    last_message: MessageView | None
    unread_count: int  # чужие сообщения с id > last_read_message_id
    last_read_message_id: int | None
    created_at: datetime
    can_send: bool = True
    group_avatar_version: int | None = None


class ChatRepository(Protocol):
    async def can_send(self, chat_id: int) -> bool: ...
    # чтение чатов
    async def get_user_chat(self, user_id: int, chat_id: int) -> ChatSummaryView | None:
        """None, если чата нет или пользователь в нём не состоит."""
        ...

    async def list_user_chats(self, user_id: int, limit: int) -> Sequence[ChatSummaryView]:
        """По последней активности: coalesce(последнее сообщение, создание чата) desc, id desc."""
        ...

    async def is_member(self, chat_id: int, user_id: int) -> bool: ...

    async def list_member_ids(self, chat_id: int) -> Sequence[int]: ...

    # создание чатов и участники
    async def get_or_create_direct(self, key: str, member_ids: tuple[int, int]) -> tuple[int, bool]:
        """(chat_id, создан ли сейчас). Безопасно при гонке двух вызовов с одним ключом."""
        ...

    async def get_or_create_group_chat(self, group_id: int) -> tuple[int, bool]: ...

    async def get_group_chat_id(self, group_id: int) -> int | None: ...

    async def add_members(
        self,
        chat_id: int,
        user_ids: Sequence[int],
        *,
        joined_at: Mapping[int, datetime] | None = None,
    ) -> Sequence[int]:
        """Возвращает только реально добавленных: уже состоящие пропускаются."""
        ...

    async def remove_member(self, chat_id: int, user_id: int) -> bool: ...

    # сообщения
    async def add_system_message(self, chat_id: int, text: str) -> MessageView: ...

    async def lock_chat(self, chat_id: int) -> None:
        """Блокирует чат до конца транзакции: сообщения одного чата коммитятся в порядке id."""
        ...

    async def find_by_client_id(
        self, sender_id: int, client_msg_id: UUID
    ) -> MessageView | None: ...

    async def add_message(
        self, chat_id: int, sender_id: int, text: str, client_msg_id: UUID | None
    ) -> tuple[MessageView, bool]:
        """(сообщение, создано ли сейчас). При повторе client_msg_id возвращает существующее."""
        ...

    async def list_messages(
        self, chat_id: int, *, before_id: int | None, after_id: int | None, limit: int
    ) -> tuple[Sequence[MessageView], bool]:
        """(сообщения по возрастанию id, есть ли ещё в направлении курсора).

        Без курсора — последние limit, before_id — ближайшие старше, after_id — ближайшие новее.
        """
        ...

    async def message_in_chat(self, chat_id: int, message_id: int) -> bool: ...

    async def advance_read(self, chat_id: int, user_id: int, message_id: int) -> int | None:
        """Двигает курсор вперёд; None, если участник уже удалён."""
        ...


@dataclass(frozen=True)
class GroupCardDetailsView:
    interest: Interest
    members_count: int
    is_member: bool
    additional_interests: list[Interest] = field(default_factory=list)
    my_role: GroupMemberRole | None = None
    chat_id: int | None = None
    published: Group | None = None


class GroupRepository(Protocol):
    async def active_member_ids(self, group_id: int) -> Sequence[int]: ...

    async def lock_interests(self, interest_ids: Sequence[int]) -> None: ...
    async def list_members(
        self, group_id: int, limit: int, after_id: int
    ) -> Sequence[tuple[int, GroupMemberRole]]: ...
    async def add_change(self, change: GroupChange) -> GroupChange: ...
    async def get_change(self, change_id: int) -> GroupChange | None: ...
    async def latest_change(self, group_id: int) -> GroupChange | None: ...
    async def pending_changes(self, limit: int, before_id: int | None) -> Sequence[GroupChange]: ...
    async def replace_interests(self, group_id: int, ids: Sequence[int]) -> None: ...
    async def membership_user_ids(self, group_id: int) -> Sequence[int]: ...

    async def reconcile_approval_members(
        self, group_id: int, author_id: int, active_ids: Sequence[int]
    ) -> dict[int, datetime]: ...

    async def lock_membership_users(self, user_ids: Sequence[int]) -> None: ...

    async def get(self, group_id: int, *, for_update: bool = False) -> Group | None: ...

    async def add(self, group: Group) -> Group: ...

    async def add_interests(self, group_id: int, interest_ids: Sequence[int]) -> None: ...

    async def latest_request(self, interest_id: int) -> Group | None: ...

    async def member(self, group_id: int, user_id: int) -> GroupMember | None: ...

    async def add_member(self, group_id: int, user_id: int, role: GroupMemberRole) -> None: ...

    async def remove_member(self, group_id: int, user_id: int) -> None: ...

    async def has_owner(self, group_id: int) -> bool: ...

    async def card_details(
        self, group_ids: Sequence[int], user_id: int
    ) -> dict[int, GroupCardDetailsView]: ...

    async def count_members(self, group_id: int) -> int: ...

    async def list_moderation(
        self, status: GroupStatus, limit: int, before_id: int | None
    ) -> Sequence[Group]: ...

    async def recommend(
        self, user_id: int, interest_ids: set[int], category_ids: set[int], limit: int
    ) -> Sequence[Group]: ...


class AvatarRepository(Protocol):
    async def list_for_user(self, user_id: int) -> Sequence[Avatar]: ...
    async def current_for_users(self, user_ids: Sequence[int]) -> Sequence[Avatar]: ...
    async def get_image(self, avatar_id: int) -> bytes | None: ...
    async def add(self, user_id: int, image: bytes) -> Avatar: ...
    async def select(self, user_id: int, avatar_id: int | None) -> None: ...
    async def delete(self, user_id: int, avatar_id: int) -> bool: ...


@dataclass(frozen=True)
class NotificationContext:
    notification: Notification
    actor_name: str | None
    group_name: str | None
    chat_available: bool


class NotificationRepository(Protocol):
    async def insert(
        self,
        user_id: int,
        kind: NotificationKind,
        event_key: str,
        *,
        actor_id: int | None,
        chat_id: int | None,
        group_id: int | None,
    ) -> Notification | None: ...

    async def list_for_user(
        self, user_id: int, limit: int, before: tuple[datetime, UUID] | None
    ) -> Sequence[NotificationContext]: ...

    async def get_for_user(
        self, user_id: int, notification_id: UUID
    ) -> NotificationContext | None: ...

    async def count_unread(self, user_id: int) -> int: ...

    async def mark_read(self, user_id: int, notification_id: UUID) -> bool | None:
        """True если изменено, False если уже прочитано, None если недоступно."""
        ...
