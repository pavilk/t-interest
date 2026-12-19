from collections.abc import Sequence

from app.core.errors import ConflictError, DomainValidationError, ForbiddenError, NotFoundError
from app.models import (
    Group,
    GroupChange,
    GroupMemberRole,
    GroupStatus,
    NotificationKind,
    User,
    UserRole,
)
from app.repositories.interfaces import GroupRepository, InterestRepository, UserRepository
from app.schemas.group import (
    CreateGroup,
    GroupChangeInput,
    GroupChangeOut,
    GroupInterest,
    GroupMemberOut,
    GroupOut,
)
from app.services.chat import ChatService
from app.services.identity import IdentityService, require_moderator, require_unbanned
from app.services.notifications import NotificationService
from app.services.survey import SurveyService


class GroupService:
    def __init__(
        self,
        groups: GroupRepository,
        interests: InterestRepository,
        users: UserRepository,
        chats: ChatService,
        survey: SurveyService,
        identity: IdentityService | None = None,
        notifications: NotificationService | None = None,
    ) -> None:
        self._notifications = notifications
        self._groups = groups
        self._interests = interests
        self._users = users
        self._chats = chats
        self._survey = survey
        self._identity = identity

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
            group = detail.published or group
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
                    my_role=detail.my_role,
                    chat_id=detail.chat_id if detail.is_member else None,
                    avatar_url=self._avatar_url(group),
                    version=group.version or 0,
                )
            )
        return cards

    async def get(self, group_id: int, user: User) -> GroupOut:
        self._viewer(user)
        group = await self._get(group_id)
        card = await self._card(group, user.id)
        if group.status == GroupStatus.CLOSED and user.role == UserRole.USER:
            raise NotFoundError("group_not_found", "Группа не найдена")
        if (
            group.status != GroupStatus.APPROVED
            and group.created_by != user.id
            and user.role not in (UserRole.MODERATOR, UserRole.ADMIN)
        ):
            raise NotFoundError("group_not_found", "Группа не найдена")
        return card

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
        await self._groups.lock_interests([interest.id])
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
        chat_id = await self._chats.create_group_chat(
            group.id, active_ids, joined_at=joined_at, notify_existing=True
        )
        if self._notifications is not None:
            for recipient in active_ids:
                if recipient != moderator_id and users[recipient].banned_at is None:
                    await self._notifications.record(
                        recipient,
                        NotificationKind.CHAT_CREATED,
                        f"group:{group.id}:created",
                        chat_id=chat_id,
                        group_id=group.id,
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
        chat_id = await self._chats.add_group_member(group_id, user_id)
        await self._chats.group_changed(group_id)
        return chat_id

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
        await self._chats.group_changed(group_id)

    async def recommendations(self, user_id: int, limit: int) -> list[GroupOut]:
        profile = (await self._survey.get_matching_interests([user_id]))[user_id]
        groups = await self._groups.recommend(
            user_id, {i.id for i in profile.interests}, {i.id for i in profile.categories}, limit
        )
        return await self.get_cards(groups, user_id)

    @staticmethod
    def _viewer(user: User) -> None:
        require_unbanned(user)
        if not user.survey_completed and user.role == UserRole.USER:
            raise ForbiddenError("survey_required", "Заполните анкету")

    @staticmethod
    def _avatar_url(group: Group) -> str | None:
        return (
            f"/api/v1/groups/{group.id}/avatar/image?v={group.version or 0}"
            if group.avatar_image
            else None
        )

    async def members(
        self, group_id: int, user: User, limit: int, after_id: int
    ) -> list[GroupMemberOut]:
        self._viewer(user)
        group = await self._get(group_id)
        if group.status != GroupStatus.APPROVED:
            raise NotFoundError("group_not_found", "Группа не найдена")
        rows = await self._groups.list_members(group_id, limit, after_id)
        assert self._identity is not None
        profiles = await self._identity.get_public_profiles([uid for uid, _ in rows])
        return [
            GroupMemberOut(user=profiles[uid], role=role) for uid, role in rows if uid in profiles
        ]

    async def _owned(self, group_id: int, user_id: int) -> Group:
        await self._groups.lock_membership_users([user_id])
        group = await self._get(group_id, lock=True)
        await self._require_survey(user_id)
        if group.status != GroupStatus.APPROVED:
            raise NotFoundError("group_not_found", "Группа не найдена")
        member = await self._groups.member(group_id, user_id)
        if member is None or member.role != GroupMemberRole.OWNER:
            raise ForbiddenError("owner_required", "Действие доступно текущему владельцу")
        return group

    async def _validate_change_interests(self, group: Group, ids: list[int]) -> None:
        approved = {i.id: i for i in await self._interests.list_approved()}
        if any(
            (value := approved.get(i)) is None
            or (value.parent_id is not None and value.parent_id not in approved)
            for i in ids
        ):
            raise NotFoundError("interest_not_found", "Интерес не найден")
        await self._groups.lock_interests([group.interest_id, ids[0]])

    async def submit_change(
        self, group_id: int, user_id: int, data: GroupChangeInput, image: bytes | None
    ) -> GroupChangeOut:
        group = await self._owned(group_id, user_id)
        if data.expected_version != group.version:
            raise ConflictError("stale_group_version", "Группа изменилась, обновите страницу")
        if image is not None and data.remove_avatar:
            raise DomainValidationError("invalid_avatar", "Выберите загрузку или удаление аватара")
        latest = await self._groups.latest_change(group_id)
        if latest is not None and latest.status == "pending":
            if latest.author_id == user_id:
                raise ConflictError("change_pending", "Изменения уже ожидают модерации")
            latest.status = "rejected"
            latest.reject_reason = "Владелец группы изменился"
        await self._validate_change_interests(group, data.interest_ids)
        change = await self._groups.add_change(
            GroupChange(
                group_id=group_id,
                author_id=user_id,
                base_version=group.version,
                name=data.name,
                description=data.description,
                interest_ids=data.interest_ids,
                avatar_changed=image is not None or data.remove_avatar,
                avatar_image=image,
                status="pending",
            )
        )
        return self._change_out(change, group)

    def _change_out(self, change: GroupChange, group: Group) -> GroupChangeOut:
        url = (
            (
                f"/api/v1/groups/{group.id}/changes/{change.id}/avatar/image"
                if change.avatar_image
                else None
            )
            if change.avatar_changed
            else self._avatar_url(group)
        )
        return GroupChangeOut(
            id=change.id,
            group_id=group.id,
            author_id=change.author_id,
            base_version=change.base_version,
            name=change.name,
            description=change.description,
            interest_ids=change.interest_ids,
            avatar_url=url,
            status=change.status,
            reject_reason=change.reject_reason,
            created_at=change.created_at,
        )

    async def latest_change(self, group_id: int, user: User) -> GroupChangeOut | None:
        if user.role in (UserRole.MODERATOR, UserRole.ADMIN):
            group = await self._get(group_id)
        else:
            group = await self._owned(group_id, user.id)
        change = await self._groups.latest_change(group_id)
        return self._change_out(change, group) if change is not None else None

    async def change_queue(self, limit: int, before_id: int | None) -> list[GroupChangeOut]:
        return [
            self._change_out(change, await self._get(change.group_id))
            for change in await self._groups.pending_changes(limit, before_id)
        ]

    async def resolve_change(
        self, change_id: int, moderator_id: int, *, approve: bool, reason: str | None = None
    ) -> GroupChangeOut:
        initial = await self._groups.get_change(change_id)
        if initial is None:
            raise NotFoundError("change_not_found", "Изменения не найдены")
        await self._groups.lock_membership_users([initial.author_id, moderator_id])
        group = await self._get(initial.group_id, lock=True)
        # Report moderation and matching lock these same users in ascending ID order.
        users = {
            uid: await self._lock_user(uid)
            for uid in sorted({moderator_id, initial.author_id} if approve else {moderator_id})
        }
        require_moderator(users[moderator_id])
        change = await self._groups.get_change(change_id)
        assert change is not None
        if change.status != "pending" or group.status != GroupStatus.APPROVED:
            raise ConflictError(
                "change_not_pending", "Изменения уже рассмотрены или группа закрыта"
            )
        if approve:
            owner = await self._groups.member(group.id, change.author_id)
            if (
                owner is None
                or owner.role != GroupMemberRole.OWNER
                or group.version != change.base_version
            ):
                raise ConflictError("stale_group_version", "Владелец или версия группы изменились")
            await self._validate_change_interests(group, change.interest_ids)
            group.name, group.description = change.name, change.description
            group.interest_id = change.interest_ids[0]
            await self._groups.replace_interests(group.id, change.interest_ids[1:])
            if change.avatar_changed:
                group.avatar_image = change.avatar_image
            group.version += 1
            change.status = "approved"
            await self._chats.group_changed(group.id)
        else:
            change.status = "rejected"
            change.reject_reason = reason or None
        change.resolved_by = moderator_id
        return self._change_out(change, group)

    async def close(self, group_id: int, user_id: int) -> None:
        await self._groups.lock_membership_users([user_id])
        group = await self._get(group_id, lock=True)
        user = await self._lock_user(user_id)
        member = await self._groups.member(group_id, user_id)
        if user.role == UserRole.USER and (member is None or member.role != GroupMemberRole.OWNER):
            raise ForbiddenError("owner_required", "Закрыть группу может владелец или модератор")
        if group.status == GroupStatus.CLOSED:
            return
        if group.status != GroupStatus.APPROVED:
            raise ConflictError("group_not_approved", "Можно закрыть только одобренную группу")
        await self._groups.lock_interests([group.interest_id])
        if self._notifications is not None:
            for recipient in await self._groups.active_member_ids(group_id):
                if recipient != user_id:
                    await self._notifications.record(
                        recipient,
                        NotificationKind.GROUP_CLOSED,
                        f"group:{group_id}:closed:{(group.version or 0) + 1}",
                        group_id=group_id,
                    )
        group.status = GroupStatus.CLOSED
        group.version = (group.version or 0) + 1
        await self._chats.group_changed(group_id, closed=True)

    async def image(self, group_id: int, user: User, change_id: int | None = None) -> bytes:
        self._viewer(user)
        group = await self._get(group_id)
        if group.status != GroupStatus.APPROVED:
            raise NotFoundError("avatar_not_found", "Фото не найдено")
        image = group.avatar_image
        if change_id is not None:
            member = await self._groups.member(group_id, user.id)
            if user.role == UserRole.USER and (
                member is None or member.role != GroupMemberRole.OWNER
            ):
                raise NotFoundError("avatar_not_found", "Фото не найдено")
            change = await self._groups.get_change(change_id)
            if change is None or change.group_id != group_id:
                raise NotFoundError("avatar_not_found", "Фото не найдено")
            image = change.avatar_image
        if image is None:
            raise NotFoundError("avatar_not_found", "Фото не найдено")
        return image

    async def moderation(
        self, user: User, status: GroupStatus, limit: int, before_id: int | None
    ) -> list[GroupOut]:
        require_moderator(user)
        groups = await self._groups.list_moderation(status, limit, before_id)
        return await self.get_cards(groups, user.id)
