"""Фейковые репозитории в памяти для unit-тестов сервисов.

Каждый фейк реализует тот же Protocol из app/repositories/interfaces.py,
что и настоящий Sql*Repository. Если добавляешь метод в Protocol — добавь его и сюда.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.core.errors import ConflictError, RateLimitedError
from app.models import (
    AnswerOption,
    AuthSession,
    ChatType,
    Group,
    Interest,
    Match,
    MatchStatus,
    Office,
    Question,
    QuestionType,
    User,
    UserAnswer,
)
from app.repositories.interfaces import ChatSummaryView, MessageView, UserBriefView
from app.services.notifier import ChatEvent


class FakeSearchRepository:
    def __init__(self) -> None:
        self.people: list[int] = []
        self.groups: list[Group] = []
        self.calls: list[tuple[str, str, int | None]] = []

    async def find_people(self, query: str, viewer_id: int) -> Sequence[int]:
        self.calls.append(("people", query, viewer_id))
        return self.people

    async def find_groups(self, query: str) -> Sequence[Group]:
        self.calls.append(("groups", query, None))
        return self.groups


class FakeUserRepository:
    async def list_banned(self, limit, before_id, query):
        return sorted(
            (
                u
                for u in self.items.values()
                if not u.is_deleted
                and u.banned_at is not None
                and (before_id is None or u.id < before_id)
                and query.casefold() in f"{u.name} {u.last_name or ''}".casefold()
            ),
            key=lambda u: -u.id,
        )[:limit]

    def __init__(self) -> None:
        self.items: dict[int, User] = {}
        self.auth_sessions: dict[UUID, AuthSession] = {}
        self._next_id = 1

    async def get_by_id(self, user_id: int) -> User | None:
        user = self.items.get(user_id)
        return user if user is not None and not user.is_deleted else None

    async def get_by_id_for_update(
        self, user_id: int, *, no_key_update: bool = False
    ) -> User | None:
        user = self.items.get(user_id)
        return user if user is not None and not user.is_deleted else None

    async def list_by_ids(self, user_ids: Sequence[int]) -> Sequence[User]:
        return [u for u in self.items.values() if u.id in user_ids and not u.is_deleted]

    async def get_by_email(self, email: str) -> User | None:
        return next((u for u in self.items.values() if u.email == email and not u.is_deleted), None)

    async def add(self, user: User) -> User | None:
        if any(existing.email == user.email for existing in self.items.values()):
            return None
        user.id = self._next_id  # как flush в БД: объект получает id
        self._next_id += 1
        self.items[user.id] = user
        return user

    async def add_auth_session(self, auth_session: AuthSession) -> AuthSession:
        self.auth_sessions[auth_session.id] = auth_session
        return auth_session

    async def get_auth_session(self, session_id: UUID) -> AuthSession | None:
        return self.auth_sessions.get(session_id)

    async def get_auth_session_for_update(self, session_id: UUID) -> AuthSession | None:
        return self.auth_sessions.get(session_id)

    async def revoke_auth_session(self, session_id: UUID, revoked_at: datetime) -> None:
        session = self.auth_sessions.get(session_id)
        if session is not None and session.revoked_at is None:
            session.revoked_at = revoked_at

    async def revoke_all_auth_sessions(self, user_id: int, revoked_at: datetime) -> None:
        for session in self.auth_sessions.values():
            if session.user_id == user_id and session.revoked_at is None:
                session.revoked_at = revoked_at


class FakeOfficeRepository:
    def __init__(self, offices: Sequence[Office] = ()) -> None:
        self.items: dict[int, Office] = {o.id: o for o in offices}

    async def get_by_id(self, office_id: int) -> Office | None:
        return self.items.get(office_id)

    async def list_all(self) -> Sequence[Office]:
        return sorted(self.items.values(), key=lambda o: (o.city, o.name))


class FakeSurveyRepository:
    def __init__(
        self,
        questions: Sequence[Question] = (),
        options: Sequence[AnswerOption] = (),
        *,
        users: FakeUserRepository | None = None,
        interests: FakeInterestRepository | None = None,
    ) -> None:
        self.questions = list(questions)
        self.options = list(options)
        self.answers: list[UserAnswer] = []
        self.users = users if users is not None else FakeUserRepository()
        self.interests = interests if interests is not None else FakeInterestRepository()

    async def list_active_text_answers(self, user_ids: Sequence[int]) -> Sequence[UserAnswer]:
        active = {q.id: q for q in self.questions if q.is_active and q.type == QuestionType.TEXT}
        return sorted(
            (
                a
                for a in self.answers
                if a.user_id in user_ids and a.question_id in active and a.text_value is not None
            ),
            key=lambda a: (active[a.question_id].order, a.question_id),
        )

    async def list_matching_candidate_ids(
        self,
        interest_ids: set[int],
        category_ids: set[int],
        office_id: int,
        excluded_user_ids: set[int],
        limit: int,
    ) -> Sequence[int]:
        selected = await self.get_user_matching_interests(list(self.users.items))
        candidates = []
        for user in self.users.items.values():
            if user.is_deleted or not user.survey_completed or user.id in excluded_user_ids:
                continue
            ids = {i.id for i in selected[user.id]}
            common_interest = bool(ids & interest_ids)
            if common_interest or ids & category_ids or user.office_id == office_id:
                candidates.append((not common_interest, user.id))
        return [user_id for _, user_id in sorted(candidates)[:limit]]

    async def get_user_matching_interests(
        self, user_ids: Sequence[int]
    ) -> dict[int, list[Interest]]:
        selected = await self.interests.get_user_interest_ids(user_ids)
        active = {
            q.id
            for q in self.questions
            if q.is_active and q.code in ("v2_directions", "v3_directions")
        }
        options = {o.id: o for o in self.options if o.question_id in active}
        for answer in self.answers:
            if answer.user_id not in selected or answer.option_id not in options:
                continue
            option = options[answer.option_id]
            if option.question_id != answer.question_id or option.category_interest_id is None:
                continue
            category = self.interests.items.get(option.category_interest_id)
            if category is not None and category.is_approved and category.parent_id is None:
                selected[answer.user_id].add(category.id)
        return {
            user_id: [self.interests.items[i] for i in ids] for user_id, ids in selected.items()
        }

    async def list_active_questions(self) -> Sequence[Question]:
        return sorted((q for q in self.questions if q.is_active), key=lambda q: (q.order, q.id))

    async def list_options(self, question_ids: Sequence[int]) -> Sequence[AnswerOption]:
        return sorted(
            (o for o in self.options if o.question_id in question_ids),
            key=lambda o: (o.order, o.id),
        )

    async def list_active_answers(self, user_id: int) -> Sequence[UserAnswer]:
        active = {q.id for q in self.questions if q.is_active}
        return [a for a in self.answers if a.user_id == user_id and a.question_id in active]

    async def replace_active_answers(
        self, user_id: int, question_ids: Sequence[int], answers: Sequence[UserAnswer]
    ) -> None:
        self.answers = [
            a for a in self.answers if a.user_id != user_id or a.question_id not in question_ids
        ]
        self.answers.extend(answers)


class FakeInterestRepository:
    def __init__(self, interests: Sequence[Interest] = ()) -> None:
        self.items = {i.id: i for i in interests}
        self.user_interests: dict[int, set[int]] = {}

    async def get(self, interest_id: int, *, for_update: bool = False) -> Interest | None:
        return self.items.get(interest_id)

    async def find(
        self, name: str, parent_id: int | None, *, for_update: bool = False
    ) -> Interest | None:
        return next(
            (
                interest
                for interest in self.items.values()
                if interest.name.lower() == name.lower() and interest.parent_id == parent_id
            ),
            None,
        )

    async def add_pending(self, name: str, parent_id: int | None) -> Interest:
        if await self.find(name, parent_id) is not None:
            raise ConflictError("interest_exists", "Интерес с таким названием уже существует")
        interest = Interest(
            id=max(self.items, default=0) + 1,
            name=name,
            parent_id=parent_id,
            is_approved=False,
        )
        self.items[interest.id] = interest
        return interest

    async def list_approved(self) -> Sequence[Interest]:
        return sorted(
            (i for i in self.items.values() if i.is_approved), key=lambda i: (i.name, i.id)
        )

    async def replace_user_interests(self, user_id: int, interest_ids: set[int]) -> None:
        self.user_interests[user_id] = set(interest_ids)

    async def get_user_interest_ids(self, user_ids: Sequence[int]) -> dict[int, set[int]]:
        visible = {i.id: i for i in await self.list_approved()}
        approved = {
            i.id
            for i in visible.values()
            if i.parent_id in visible and visible[i.parent_id].parent_id is None
        }
        return {u: self.user_interests.get(u, set()) & approved for u in user_ids}


class FakeMatchRepository:
    async def get_pair(self, user_a, user_b):
        a, b = sorted((user_a, user_b))
        return next((m for m in self.items if (m.user_a_id, m.user_b_id) == (a, b)), None)

    def __init__(self, matches: Sequence[Match] = ()) -> None:
        self.items = list(matches)

    async def excluded_user_ids(self, user_id: int) -> set[int]:
        result = {user_id}
        for match in self.items:
            if user_id not in (match.user_a_id, match.user_b_id):
                continue
            own = match.a_status if user_id == match.user_a_id else match.b_status
            if own == MatchStatus.DECLINED or MatchStatus.ACCEPTED in (
                match.a_status,
                match.b_status,
            ):
                result.add(match.user_b_id if user_id == match.user_a_id else match.user_a_id)
        return result

    async def get_or_create_for_update(self, user_a: int, user_b: int) -> Match:
        user_a, user_b = sorted((user_a, user_b))
        for pair in self.items:
            if (pair.user_a_id, pair.user_b_id) == (user_a, user_b):
                return pair
        pair = Match(
            id=len(self.items) + 1,
            user_a_id=user_a,
            user_b_id=user_b,
            score=0.0,
            a_status=MatchStatus.PENDING,
            b_status=MatchStatus.PENDING,
        )
        self.items.append(pair)
        return pair


@dataclass
class FakeChat:
    id: int
    type: ChatType
    group_id: int | None
    direct_key: str | None
    created_at: datetime


class FakeChatRepository:
    """Та же семантика, что у SqlChatRepository: идемпотентность, курсоры, unread."""

    async def can_send(self, chat_id: int) -> bool:
        return chat_id in self.chats

    def __init__(
        self, user_names: dict[int, str] | None = None, group_names: dict[int, str] | None = None
    ) -> None:
        self.user_names: dict[int, str] = user_names or {}
        self.group_names: dict[int, str] = group_names or {}
        self.chats: dict[int, FakeChat] = {}
        self.members: dict[tuple[int, int], int | None] = {}  # (chat_id, user_id) → last_read
        self.messages: list[MessageView] = []
        self.locked: list[int] = []
        self._clock = datetime(2026, 1, 1, tzinfo=UTC)

    def _now(self) -> datetime:
        self._clock += timedelta(seconds=1)
        return self._clock

    def _brief(self, user_id: int) -> UserBriefView:
        return UserBriefView(id=user_id, name=self.user_names.get(user_id, f"user{user_id}"))

    def _add_chat(self, type_: ChatType, group_id: int | None, key: str | None) -> FakeChat:
        chat = FakeChat(len(self.chats) + 1, type_, group_id, key, self._now())
        self.chats[chat.id] = chat
        return chat

    def _summary(self, user_id: int, chat: FakeChat) -> ChatSummaryView:
        last_read = self.members[(chat.id, user_id)]
        chat_messages = [m for m in self.messages if m.chat_id == chat.id]
        peer_id = next((u for (c, u) in self.members if c == chat.id and u != user_id), None)
        return ChatSummaryView(
            id=chat.id,
            type=chat.type,
            group_id=chat.group_id,
            group_name=self.group_names.get(chat.group_id) if chat.group_id else None,
            peer=self._brief(peer_id)
            if chat.type == ChatType.DIRECT and peer_id is not None
            else None,
            last_message=chat_messages[-1] if chat_messages else None,
            unread_count=sum(
                1
                for m in chat_messages
                if m.id > (last_read or 0) and m.sender is not None and m.sender.id != user_id
            ),
            last_read_message_id=last_read,
            created_at=chat.created_at,
        )

    async def get_user_chat(self, user_id: int, chat_id: int) -> ChatSummaryView | None:
        chat = self.chats.get(chat_id)
        if chat is None or (chat_id, user_id) not in self.members:
            return None
        return self._summary(user_id, chat)

    async def list_user_chats(self, user_id: int, limit: int) -> Sequence[ChatSummaryView]:
        summaries = [
            self._summary(user_id, self.chats[c]) for (c, u) in self.members if u == user_id
        ]

        def activity(s: ChatSummaryView) -> tuple[datetime, int]:
            return (s.last_message.created_at if s.last_message else s.created_at, s.id)

        return sorted(summaries, key=activity, reverse=True)[:limit]

    async def is_member(self, chat_id: int, user_id: int) -> bool:
        return (chat_id, user_id) in self.members

    async def list_member_ids(self, chat_id: int) -> Sequence[int]:
        return sorted(u for (c, u) in self.members if c == chat_id)

    async def get_or_create_direct(self, key: str, member_ids: tuple[int, int]) -> tuple[int, bool]:
        existing = next((c for c in self.chats.values() if c.direct_key == key), None)
        if existing is not None:
            return existing.id, False
        chat = self._add_chat(ChatType.DIRECT, None, key)
        await self.add_members(chat.id, member_ids)
        return chat.id, True

    async def get_or_create_group_chat(self, group_id: int) -> tuple[int, bool]:
        existing = await self.get_group_chat_id(group_id)
        if existing is not None:
            return existing, False
        return self._add_chat(ChatType.GROUP, group_id, None).id, True

    async def get_group_chat_id(self, group_id: int) -> int | None:
        return next((c.id for c in self.chats.values() if c.group_id == group_id), None)

    async def add_members(
        self,
        chat_id: int,
        user_ids: Sequence[int],
        *,
        joined_at: Mapping[int, datetime] | None = None,
    ) -> Sequence[int]:
        added = []
        for user_id in user_ids:
            if (chat_id, user_id) not in self.members:
                self.members[(chat_id, user_id)] = None
                added.append(user_id)
        return added

    async def remove_member(self, chat_id: int, user_id: int) -> bool:
        if (chat_id, user_id) not in self.members:
            return False
        del self.members[(chat_id, user_id)]
        return True

    async def lock_chat(self, chat_id: int) -> None:
        self.locked.append(chat_id)

    async def find_by_client_id(self, sender_id: int, client_msg_id: UUID) -> MessageView | None:
        return next(
            (
                m
                for m in self.messages
                if m.sender is not None
                and m.sender.id == sender_id
                and m.client_msg_id == client_msg_id
            ),
            None,
        )

    async def add_message(
        self, chat_id: int, sender_id: int, text: str, client_msg_id: UUID | None
    ) -> tuple[MessageView, bool]:
        if client_msg_id is not None:
            existing = await self.find_by_client_id(sender_id, client_msg_id)
            if existing is not None:
                return existing, False
        message = MessageView(
            id=len(self.messages) + 1,
            chat_id=chat_id,
            sender=self._brief(sender_id),
            text=text,
            created_at=self._now(),
            client_msg_id=client_msg_id,
        )
        self.messages.append(message)
        return message, True

    async def add_system_message(self, chat_id: int, text: str) -> MessageView:
        message = MessageView(
            id=len(self.messages) + 1,
            chat_id=chat_id,
            sender=None,
            text=text,
            created_at=self._now(),
            client_msg_id=None,
        )
        self.messages.append(message)
        return message

    async def list_messages(
        self, chat_id: int, *, before_id: int | None, after_id: int | None, limit: int
    ) -> tuple[Sequence[MessageView], bool]:
        chat_messages = [m for m in self.messages if m.chat_id == chat_id]
        if after_id is not None:
            newer = [m for m in chat_messages if m.id > after_id]
            return newer[:limit], len(newer) > limit
        if before_id is not None:
            chat_messages = [m for m in chat_messages if m.id < before_id]
        return chat_messages[-limit:], len(chat_messages) > limit

    async def message_in_chat(self, chat_id: int, message_id: int) -> bool:
        return any(m.id == message_id and m.chat_id == chat_id for m in self.messages)

    async def advance_read(self, chat_id: int, user_id: int, message_id: int) -> int | None:
        if (chat_id, user_id) not in self.members:
            return None
        current = self.members[(chat_id, user_id)]
        self.members[(chat_id, user_id)] = max(current or 0, message_id)
        return max(current or 0, message_id)


class FakeChatEventSink:
    def __init__(self) -> None:
        self.events: list[ChatEvent] = []

    def add(self, event: ChatEvent) -> None:
        self.events.append(event)


class FakeRateLimiter:
    def __init__(self) -> None:
        self.calls: list[int] = []
        self.deny = False

    def check(self, user_id: int) -> None:
        self.calls.append(user_id)
        if self.deny:
            raise RateLimitedError("rate_limited", "Слишком много сообщений, подожди немного")


class FakeAvatarRepository:
    def __init__(self):
        self.items = {}
        self.next_id = 1

    async def list_for_user(self, user_id):
        return sorted(
            (a for a in self.items.values() if a.user_id == user_id),
            key=lambda a: (a.created_at, a.id),
            reverse=True,
        )

    async def current_for_users(self, user_ids):
        return [a for a in self.items.values() if a.user_id in user_ids and a.is_current]

    async def get_image(self, avatar_id):
        avatar = self.items.get(avatar_id)
        return avatar.image if avatar else None

    async def add(self, user_id, image):
        from app.models import Avatar

        avatar = Avatar(
            id=self.next_id,
            user_id=user_id,
            image=image,
            is_current=False,
            created_at=datetime.now(UTC),
        )
        self.items[avatar.id] = avatar
        self.next_id += 1
        return avatar

    async def select(self, user_id, avatar_id):
        for avatar in self.items.values():
            if avatar.user_id == user_id:
                avatar.is_current = avatar.id == avatar_id

    async def delete(self, user_id, avatar_id):
        avatar = self.items.get(avatar_id)
        if avatar is None or avatar.user_id != user_id:
            return False
        del self.items[avatar_id]
        return True
