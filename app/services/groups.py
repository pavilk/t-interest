from collections.abc import Sequence

from app.core.errors import ConflictError, DomainValidationError, ForbiddenError, NotFoundError
from app.models import Group, GroupMemberRole, GroupStatus, User, UserRole
from app.repositories.interfaces import GroupRepository, InterestRepository, UserRepository
from app.schemas.group import CreateGroup, GroupInterest, GroupOut
from app.services.chat import ChatService
from app.services.identity import require_moderator, require_unbanned
from app.services.survey import SurveyService


class GroupService:
    def __init__(
        self,
        groups: GroupRepository,
        interests: InterestRepository,
        users: UserRepository,
        chats: ChatService,
        survey: SurveyService,
    ) -> None:
        self._groups = groups
        self._interests = interests
        self._users = users
        self._chats = chats
        self._survey = survey

    async def _lock_user(self, user_id: int) -> User:
        user = await self._users.get_by_id_for_update(user_id, no_key_update=True)
        if user is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        require_unbanned(user)
        return user

    async def _require_survey(self, user_id: int) -> None:
        user = await self._lock_user(user_id)
        if not user.survey_completed:
            raise ForbiddenError("survey_required", "Заполните анкету")

    async def _get(self, group_id: int, *, lock: bool = False) -> Group:
        group = await self._groups.get(group_id, for_update=lock)
        if group is None:
            raise NotFoundError("group_not_found", "Группа не найдена")
        return group

    async def _card(self, group: Group, user_id: int) -> GroupOut:
        return (await self.get_cards([group], user_id))[0]

    async def get_cards(self, groups: Sequence[Group], user_id: int) -> list[GroupOut]:
        details = await self._groups.card_details([group.id for group in groups], user_id)
        cards = []
        for group in groups:
            detail = details.get(group.id)
            if detail is None:
                raise NotFoundError("interest_not_found", "Интерес не найден")
            interest = GroupInterest.model_validate(detail.interest)
            cards.append(
                GroupOut(
                    id=group.id,
                    name=group.name,
                    description=group.description,
                    interest=interest,
                    interests=[
                        interest,
                        *(
                            GroupInterest.model_validate(value)
                            for value in detail.additional_interests
                        ),
                    ],
                    created_by=group.created_by,
                    status=group.status,
                    reject_reason=group.reject_reason,
                    created_at=group.created_at,
                    members_count=detail.members_count,
                    is_member=detail.is_member,
                )
            )
        return cards

    async def get(self, group_id: int, user: User) -> GroupOut:
        group = await self._get(group_id)
        if (
            group.status != GroupStatus.APPROVED
            and group.created_by != user.id
            and user.role not in (UserRole.MODERATOR, UserRole.ADMIN)
        ):
            raise NotFoundError("group_not_found", "Группа не найдена")
        return await self._card(group, user.id)

    async def create_request(self, user_id: int, data: CreateGroup) -> GroupOut:
        await self._groups.lock_membership_users([user_id])
        await self._require_survey(user_id)
        additional_interests: list[int] = []
        if data.new_interest is not None:
            new = data.new_interest
            parent = await self._interests.get(new.parent_id)
            if parent is None or parent.parent_id is not None or not parent.is_approved:
                raise DomainValidationError(
                    "parent_not_direction", "Выберите одобренное направление"
                )
            interest = await self._interests.find(new.name, new.parent_id, for_update=True)
            if interest is not None:
                latest = await self._groups.latest_request(interest.id)
                if (
                    interest.is_approved
                    or latest is None
                    or latest.created_by != user_id
                    or latest.status != GroupStatus.REJECTED
                ):
                    raise ConflictError("interest_exists", "Интерес уже существует")
            else:
                interest = await self._interests.add_pending(new.name, new.parent_id)
        elif data.interest_ids is not None:
            primary_id, *additional_interests = data.interest_ids
            approved = {value.id: value for value in await self._interests.list_approved()}
            if any(
                (value := approved.get(interest_id)) is None
                or (value.parent_id is not None and value.parent_id not in approved)
                for interest_id in data.interest_ids
            ):
                raise NotFoundError("interest_not_found", "Интерес не найден")
            interest = approved[primary_id]
        else:
            assert data.interest_id is not None
            interest = await self._interests.get(data.interest_id)
            if interest is None or not interest.is_approved:
                raise NotFoundError("interest_not_found", "Интерес не найден")
        if await self._groups.get_active_by_interest(interest.id) is not None:
            raise ConflictError(
                "group_exists_for_interest", "Для интереса уже есть группа или заявка"
            )
        group = await self._groups.add(
            Group(
                name=data.name,
                description=data.description,
                interest_id=interest.id,
                created_by=user_id,
                status=GroupStatus.PENDING,
            )
        )
        if additional_interests:
            await self._groups.add_interests(group.id, additional_interests)
        return await self._card(group, user_id)

    async def approve(self, group_id: int, moderator_id: int) -> GroupOut:
        author_id = (await self._get(group_id)).created_by
        # Pending groups cannot gain members through the API. Snapshot both legacy
        # membership tables before taking the deletion gates, then lock the group.
        candidate_ids = set(await self._groups.membership_user_ids(group_id)) | {author_id}
        await self._groups.lock_membership_users(sorted(candidate_ids | {moderator_id}))
        group = await self._get(group_id, lock=True)
        users = {}
        for user_id in sorted(candidate_ids | {moderator_id}):
            user = await self._users.get_by_id_for_update(user_id, no_key_update=True)
            if user is not None:
                users[user_id] = user
        moderator = users.get(moderator_id)
        if moderator is None:
            raise NotFoundError("user_not_found", "Пользователь не найден")
        require_unbanned(moderator)
        require_moderator(moderator)
        self._pending(group)
        if group.created_by not in users:
            raise ConflictError("author_deleted", "Автор заявки удалён")
        interest = await self._interests.get(group.interest_id, for_update=True)
        if interest is None:
            raise NotFoundError("interest_not_found", "Интерес не найден")
        interest.is_approved = True
        group.status = GroupStatus.APPROVED
        # A deletion may have completed while approval waited for its gate. Use
        # current memberships and locked active users, never the stale snapshot.
        member_ids = set(await self._groups.membership_user_ids(group_id)) | {author_id}
        active_ids = sorted(member_ids & users.keys())
        for user_id in sorted(member_ids - users.keys()):
            await self._groups.remove_member(group.id, user_id)
            await self._chats.remove_group_member(group.id, user_id)
        joined_at = await self._groups.reconcile_approval_members(group.id, author_id, active_ids)
        await self._chats.create_group_chat(
            group.id, active_ids, joined_at=joined_at, notify_existing=True
        )
        return await self._card(group, moderator_id)

    async def reject(self, group_id: int, moderator_id: int, reason: str | None) -> GroupOut:
        group = await self._get(group_id, lock=True)
        require_moderator(await self._lock_user(moderator_id))
        self._pending(group)
        group.status = GroupStatus.REJECTED
        group.reject_reason = reason or None
        return await self._card(group, moderator_id)

    @staticmethod
    def _pending(group: Group) -> None:
        if group.status != GroupStatus.PENDING:
            raise ConflictError("not_pending", "Заявка уже рассмотрена")

    async def join(self, group_id: int, user_id: int) -> int:
        await self._groups.lock_membership_users([user_id])
        group = await self._get(group_id, lock=True)
        await self._require_survey(user_id)
        if group.status != GroupStatus.APPROVED:
            raise NotFoundError("group_not_found", "Группа не найдена")
        if await self._groups.member(group_id, user_id) is not None:
            raise ConflictError("already_member", "Вы уже состоите в группе")
        role = (
            GroupMemberRole.MEMBER
            if await self._groups.has_owner(group_id)
            else GroupMemberRole.OWNER
        )
        await self._groups.add_member(group_id, user_id, role)
        return await self._chats.add_group_member(group_id, user_id)

    async def leave(self, group_id: int, user_id: int) -> None:
        group = await self._get(group_id, lock=True)
        await self._require_survey(user_id)
        if group.status != GroupStatus.APPROVED:
            raise NotFoundError("group_not_found", "Группа не найдена")
        member = await self._groups.member(group_id, user_id)
        if member is None:
            raise ConflictError("not_member", "Вы не состоите в группе")
        if member.role == GroupMemberRole.OWNER:
            raise ConflictError("owner_cannot_leave", "Владелец не может покинуть группу")
        await self._groups.remove_member(group_id, user_id)
        await self._chats.remove_group_member(group_id, user_id)

    async def recommendations(self, user_id: int, limit: int) -> list[GroupOut]:
        profile = (await self._survey.get_matching_interests([user_id]))[user_id]
        groups = await self._groups.recommend(
            user_id, {i.id for i in profile.interests}, {i.id for i in profile.categories}, limit
        )
        return await self.get_cards(groups, user_id)

    async def moderation(
        self, user: User, status: GroupStatus, limit: int, before_id: int | None
    ) -> list[GroupOut]:
        require_moderator(user)
        groups = await self._groups.list_moderation(status, limit, before_id)
        return await self.get_cards(groups, user.id)
