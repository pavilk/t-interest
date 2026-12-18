from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from app.core.config import Settings
from app.core.errors import ConflictError, DomainValidationError, ForbiddenError, NotFoundError
from app.models import (
    AnswerOption,
    Group,
    GroupMember,
    GroupMemberRole,
    GroupStatus,
    Interest,
    Question,
    QuestionType,
    User,
    UserAnswer,
    UserRole,
)
from app.repositories.interfaces import GroupCardDetailsView
from app.schemas.group import CreateGroup, NewInterest
from app.services.chat import ChatService
from app.services.groups import GroupService
from app.services.identity import IdentityService
from app.services.notifier import ChatChanged, ChatCreated, ChatRemoved
from app.services.survey import SurveyService
from tests.fakes.repositories import (
    FakeChatEventSink,
    FakeChatRepository,
    FakeInterestRepository,
    FakeOfficeRepository,
    FakeRateLimiter,
    FakeSurveyRepository,
    FakeUserRepository,
)


class FakeGroupRepository:
    async def lock_interests(self, interest_ids: Sequence[int]) -> None:
        pass

    def __init__(self, interests: FakeInterestRepository, users: FakeUserRepository) -> None:
        self.interests = interests
        self.users = users
        self.items: dict[int, Group] = {}
        self.additional_interests: dict[int, list[int]] = {}
        self.members: dict[tuple[int, int], GroupMember] = {}
        self.recommendation_rows: list[Group] = []
        self.recommendation_args: tuple[int, set[int], set[int], int] | None = None
        self.lock_order: list[str] = []
        self.gated_users: set[int] = set()

    async def lock_membership_users(self, user_ids: Sequence[int]) -> None:
        self.gated_users.update(user_ids)
        self.lock_order.append("gate")

    async def get(self, group_id: int, *, for_update: bool = False) -> Group | None:
        if for_update:
            self.lock_order.append("group")
        return self.items.get(group_id)

    async def add(self, group: Group) -> Group:
        group.id = max(self.items, default=0) + 1
        group.created_at = datetime.now(UTC)
        self.items[group.id] = group
        return group

    async def get_active_by_interest(self, interest_id: int) -> Group | None:
        return next(
            (
                g
                for g in self.items.values()
                if g.interest_id == interest_id and g.status != GroupStatus.REJECTED
            ),
            None,
        )

    async def add_interests(self, group_id: int, interest_ids: Sequence[int]) -> None:
        self.additional_interests[group_id] = list(interest_ids)

    async def latest_request(self, interest_id: int) -> Group | None:
        return max(
            (g for g in self.items.values() if g.interest_id == interest_id),
            key=lambda g: g.id,
            default=None,
        )

    async def member(self, group_id: int, user_id: int) -> GroupMember | None:
        return self.members.get((group_id, user_id))

    async def add_member(self, group_id: int, user_id: int, role: GroupMemberRole) -> None:
        self.members[group_id, user_id] = GroupMember(group_id=group_id, user_id=user_id, role=role)

    async def remove_member(self, group_id: int, user_id: int) -> None:
        self.members.pop((group_id, user_id), None)

    async def has_owner(self, group_id: int) -> bool:
        return any(
            member.group_id == group_id and member.role == GroupMemberRole.OWNER
            for member in self.members.values()
        )

    async def card_details(
        self, group_ids: Sequence[int], user_id: int
    ) -> dict[int, GroupCardDetailsView]:
        return {
            group_id: GroupCardDetailsView(
                interest=self.interests.items[self.items[group_id].interest_id],
                members_count=sum(
                    member.group_id == group_id and not self.users.items[member.user_id].is_deleted
                    for member in self.members.values()
                ),
                is_member=(group_id, user_id) in self.members,
                additional_interests=[
                    self.interests.items[interest_id]
                    for interest_id in self.additional_interests.get(group_id, [])
                ],
            )
            for group_id in group_ids
        }

    async def count_members(self, group_id: int) -> int:
        return sum(member.group_id == group_id for member in self.members.values())

    async def list_moderation(
        self, status: GroupStatus, limit: int, before_id: int | None
    ) -> Sequence[Group]:
        return sorted(
            (
                group
                for group in self.items.values()
                if group.status == status and (before_id is None or group.id < before_id)
            ),
            key=lambda group: -group.id,
        )[:limit]

    async def recommend(
        self, user_id: int, interest_ids: set[int], category_ids: set[int], limit: int
    ) -> Sequence[Group]:
        self.recommendation_args = user_id, interest_ids, category_ids, limit
        return self.recommendation_rows

    async def membership_user_ids(self, group_id: int) -> Sequence[int]:
        return [uid for gid, uid in self.members if gid == group_id]

    async def reconcile_approval_members(
        self, group_id: int, author_id: int, active_ids: Sequence[int]
    ) -> dict[int, datetime]:
        for uid in active_ids:
            member = self.members.get((group_id, uid))
            if member is None:
                member = GroupMember(group_id=group_id, user_id=uid, joined_at=datetime.now(UTC))
                self.members[group_id, uid] = member
            member.role = GroupMemberRole.OWNER if uid == author_id else GroupMemberRole.MEMBER
            if member.joined_at is None:
                member.joined_at = datetime.now(UTC)
        return {uid: self.members[group_id, uid].joined_at for uid in active_ids}


@dataclass
class Context:
    service: GroupService
    groups: FakeGroupRepository
    users: FakeUserRepository
    interests: FakeInterestRepository
    surveys: FakeSurveyRepository
    chats: FakeChatRepository
    events: FakeChatEventSink


@pytest.fixture
def ctx(settings: Settings) -> Context:
    users = FakeUserRepository()
    for user_id, role in [(1, UserRole.USER), (2, UserRole.USER), (3, UserRole.MODERATOR)]:
        users.items[user_id] = User(
            id=user_id, name=f"Персона {user_id}", role=role, survey_completed=True
        )
    interests = FakeInterestRepository(
        [
            Interest(id=10, name="Направление", parent_id=None, is_approved=True),
            Interest(id=11, name="Бег", parent_id=10, is_approved=True),
            Interest(id=12, name="Скрытое", parent_id=10, is_approved=False),
            Interest(id=20, name="Другое направление", parent_id=None, is_approved=True),
        ]
    )
    surveys = FakeSurveyRepository(users=users, interests=interests)
    groups = FakeGroupRepository(interests, users)
    chats = FakeChatRepository()
    events = FakeChatEventSink()
    identity = IdentityService(users, FakeOfficeRepository(), settings)
    service = GroupService(
        groups,
        interests,
        users,
        ChatService(chats, events, FakeRateLimiter()),
        SurveyService(surveys, interests, identity),
    )
    return Context(service, groups, users, interests, surveys, chats, events)


async def pending(ctx: Context, *, interest_id: int = 11, author: int = 1) -> Group:
    return await ctx.groups.add(
        Group(
            name="Клуб",
            description="Описание",
            interest_id=interest_id,
            created_by=author,
            status=GroupStatus.PENDING,
        )
    )


@pytest.mark.parametrize("status", list(GroupStatus))
@pytest.mark.parametrize("viewer", [1, 2, 3])
async def test_visibility_hides_unapproved_groups_from_peers(
    ctx: Context, status: GroupStatus, viewer: int
) -> None:
    group = await pending(ctx)
    group.status = status
    if (status != GroupStatus.APPROVED and viewer == 2) or (
        status == GroupStatus.CLOSED and viewer == 1
    ):
        with pytest.raises(NotFoundError) as exc:
            await ctx.service.get(group.id, ctx.users.items[viewer])
        assert exc.value.code == "group_not_found"
    else:
        assert (await ctx.service.get(group.id, ctx.users.items[viewer])).status == status


async def test_create_existing_interest_is_pending_without_members_or_chat(ctx: Context) -> None:
    result = await ctx.service.create_request(1, CreateGroup(name="Клуб", interest_id=11))
    assert result.status == GroupStatus.PENDING
    assert result.interest.id == 11
    assert (result.created_by, result.members_count, result.is_member) == (1, 0, False)
    assert ctx.groups.members == {} and ctx.chats.chats == {} and ctx.events.events == []


@pytest.mark.parametrize("status", [GroupStatus.PENDING, GroupStatus.APPROVED])
async def test_create_rejects_duplicate_active_group(ctx: Context, status: GroupStatus) -> None:
    group = await pending(ctx)
    group.status = status
    with pytest.raises(ConflictError) as exc:
        await ctx.service.create_request(2, CreateGroup(name="Дубль", interest_id=11))
    assert exc.value.code == "group_exists_for_interest"
    assert list(ctx.groups.items) == [group.id]


@pytest.mark.parametrize("interest_id", [12, 999])
async def test_existing_hidden_or_missing_interest_is_not_available(
    ctx: Context, interest_id: int
) -> None:
    with pytest.raises(NotFoundError) as exc:
        await ctx.service.create_request(1, CreateGroup(name="Клуб", interest_id=interest_id))
    assert exc.value.code == "interest_not_found"
    assert ctx.groups.items == {}


async def test_new_interest_stays_hidden_until_approved(ctx: Context) -> None:
    result = await ctx.service.create_request(
        1, CreateGroup(name="Клуб", new_interest=NewInterest(name="Шахматы", parent_id=10))
    )
    assert result.interest.name == "Шахматы" and result.interest.parent_id == 10
    assert ctx.interests.items[result.interest.id].is_approved is False
    assert ctx.chats.chats == {}


@pytest.mark.parametrize("parent_id", [11, 12, 999])
async def test_new_interest_requires_approved_root(ctx: Context, parent_id: int) -> None:
    with pytest.raises(DomainValidationError) as exc:
        await ctx.service.create_request(
            1, CreateGroup(name="Клуб", new_interest=NewInterest(name="Новое", parent_id=parent_id))
        )
    assert exc.value.code == "parent_not_direction"
    assert ctx.groups.items == {} and len(ctx.interests.items) == 4


async def test_unapproved_root_cannot_be_used_for_new_interest(ctx: Context) -> None:
    ctx.interests.items[10].is_approved = False
    with pytest.raises(DomainValidationError):
        await ctx.service.create_request(
            1, CreateGroup(name="Клуб", new_interest=NewInterest(name="Новое", parent_id=10))
        )


@pytest.mark.parametrize("latest_author", [1, 2])
async def test_hidden_interest_retry_only_by_latest_rejected_author(
    ctx: Context, latest_author: int
) -> None:
    old = await pending(ctx, interest_id=12, author=1)
    old.status = GroupStatus.REJECTED
    latest = await pending(ctx, interest_id=12, author=latest_author)
    latest.status = GroupStatus.REJECTED
    data = CreateGroup(name="Новая заявка", new_interest=NewInterest(name="СКРЫТОЕ", parent_id=10))
    if latest_author == 1:
        result = await ctx.service.create_request(1, data)
        assert result.interest.id == 12 and result.id > latest.id
        assert ctx.interests.items[12].is_approved is False
    else:
        with pytest.raises(ConflictError) as exc:
            await ctx.service.create_request(1, data)
        assert exc.value.code == "interest_exists"
        assert len(ctx.groups.items) == 2


@pytest.mark.parametrize("name", ["БЕГ", "Скрытое"])
async def test_existing_interest_cannot_be_claimed_as_new(ctx: Context, name: str) -> None:
    with pytest.raises(ConflictError) as exc:
        await ctx.service.create_request(
            1, CreateGroup(name="Клуб", new_interest=NewInterest(name=name, parent_id=10))
        )
    assert exc.value.code == "interest_exists"


async def test_approval_publishes_interest_makes_author_owner_and_creates_chat(
    ctx: Context,
) -> None:
    group = await pending(ctx, interest_id=12)
    ctx.users.items[3].survey_completed = False
    result = await ctx.service.approve(group.id, 3)
    assert result.status == GroupStatus.APPROVED and result.members_count == 1
    assert result.is_member is False
    assert ctx.interests.items[12].is_approved is True
    assert ctx.groups.members[group.id, 1].role == GroupMemberRole.OWNER
    chat_id = await ctx.chats.get_group_chat_id(group.id)
    assert chat_id is not None
    assert await ctx.chats.list_member_ids(chat_id) == [1]
    assert ctx.events.events == [ChatCreated(chat_id=chat_id, user_ids=(1,))]


async def test_approval_announces_legacy_chat_to_existing_members(ctx: Context) -> None:
    group = await pending(ctx)
    for uid in (1, 2):
        await ctx.groups.add_member(group.id, uid, GroupMemberRole.MEMBER)
    chat_id, _ = await ctx.chats.get_or_create_group_chat(group.id)
    await ctx.chats.add_members(chat_id, [1, 2])

    await ctx.service.approve(group.id, 3)

    assert ctx.events.events == [ChatCreated(chat_id=chat_id, user_ids=(1, 2))]


@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_moderation_requires_role_before_changing_request(ctx: Context, action: str) -> None:
    group = await pending(ctx, interest_id=12)
    with pytest.raises(ForbiddenError) as exc:
        if action == "approve":
            await ctx.service.approve(group.id, 2)
        else:
            await ctx.service.reject(group.id, 2, "Причина")
    assert exc.value.code == "forbidden"
    assert group.status == GroupStatus.PENDING
    assert ctx.interests.items[12].is_approved is False
    assert ctx.groups.members == {} and ctx.chats.chats == {} and ctx.events.events == []


@pytest.mark.parametrize("deleted", [True, False])
async def test_approval_rejects_missing_or_deleted_author(ctx: Context, deleted: bool) -> None:
    group = await pending(ctx)
    if deleted:
        ctx.users.items[1].is_deleted = True
    else:
        del ctx.users.items[1]
    with pytest.raises(ConflictError) as exc:
        await ctx.service.approve(group.id, 3)
    assert exc.value.code == "author_deleted"
    assert group.status == GroupStatus.PENDING and ctx.chats.chats == {}


@pytest.mark.parametrize("reason", ["Уже есть похожий клуб", "", None])
async def test_rejection_preserves_hidden_interest_and_does_not_create_chat(
    ctx: Context, reason: str | None
) -> None:
    group = await pending(ctx, interest_id=12)
    ctx.users.items[3].survey_completed = False
    result = await ctx.service.reject(group.id, 3, reason)
    assert result.status == GroupStatus.REJECTED
    assert result.reject_reason == (reason or None)
    assert ctx.interests.items[12].is_approved is False
    assert ctx.groups.members == {} and ctx.chats.chats == {} and ctx.events.events == []


@pytest.mark.parametrize("status", [GroupStatus.APPROVED, GroupStatus.REJECTED])
@pytest.mark.parametrize("action", ["approve", "reject"])
async def test_reviewed_request_cannot_be_reviewed_again(
    ctx: Context, status: GroupStatus, action: str
) -> None:
    group = await pending(ctx)
    group.status = status
    with pytest.raises(ConflictError) as exc:
        if action == "approve":
            await ctx.service.approve(group.id, 3)
        else:
            await ctx.service.reject(group.id, 3, None)
    assert exc.value.code == "not_pending" and group.status == status
    assert ctx.chats.chats == {}


async def test_join_and_leave_sync_group_chat_membership_and_events(ctx: Context) -> None:
    group = await pending(ctx)
    await ctx.service.approve(group.id, 3)
    ctx.events.events.clear()
    chat_id = await ctx.service.join(group.id, 2)
    assert ctx.groups.members[group.id, 2].role == GroupMemberRole.MEMBER
    assert await ctx.chats.list_member_ids(chat_id) == [1, 2]
    card = await ctx.service.get(group.id, ctx.users.items[2])
    assert card.is_member is True and card.members_count == 2
    await ctx.service.leave(group.id, 2)
    assert (group.id, 2) not in ctx.groups.members
    assert await ctx.chats.list_member_ids(chat_id) == [1]
    assert ctx.events.events == [
        ChatCreated(chat_id=chat_id, user_ids=(2,)),
        ChatChanged(chat_id=chat_id, user_ids=(1, 2)),
        ChatRemoved(chat_id=chat_id, user_ids=(2,)),
        ChatChanged(chat_id=chat_id, user_ids=(1,)),
    ]


async def test_first_joiner_to_ownerless_group_becomes_owner(ctx: Context) -> None:
    group = await pending(ctx)
    await ctx.service.approve(group.id, 3)
    await ctx.groups.remove_member(group.id, 1)
    await ctx.service.join(group.id, 2)
    assert ctx.groups.members[group.id, 2].role == GroupMemberRole.OWNER


@pytest.mark.parametrize("action", ["join", "leave"])
@pytest.mark.parametrize("status", [GroupStatus.PENDING, GroupStatus.REJECTED])
async def test_unapproved_group_cannot_be_joined_or_left(
    ctx: Context, action: str, status: GroupStatus
) -> None:
    group = await pending(ctx)
    group.status = status
    with pytest.raises(NotFoundError) as exc:
        await getattr(ctx.service, action)(group.id, 2)
    assert exc.value.code == "group_not_found"
    assert ctx.groups.members == {} and ctx.events.events == []


async def test_owner_cannot_leave_and_duplicate_join_is_conflict(ctx: Context) -> None:
    group = await pending(ctx)
    await ctx.service.approve(group.id, 3)
    ctx.events.events.clear()
    for action, code in [("leave", "owner_cannot_leave"), ("join", "already_member")]:
        with pytest.raises(ConflictError) as exc:
            await getattr(ctx.service, action)(group.id, 1)
        assert exc.value.code == code
    assert ctx.groups.members[group.id, 1].role == GroupMemberRole.OWNER
    assert ctx.events.events == []


async def test_nonmember_cannot_leave(ctx: Context) -> None:
    group = await pending(ctx)
    await ctx.service.approve(group.id, 3)
    with pytest.raises(ConflictError) as exc:
        await ctx.service.leave(group.id, 2)
    assert exc.value.code == "not_member"


@pytest.mark.parametrize("action", ["create", "join", "leave"])
async def test_survey_required_for_mutations(ctx: Context, action: str) -> None:
    group = await pending(ctx)
    ctx.users.items[1].survey_completed = False
    with pytest.raises(ForbiddenError) as exc:
        if action == "create":
            await ctx.service.create_request(1, CreateGroup(name="Клуб", interest_id=20))
        else:
            await getattr(ctx.service, action)(group.id, 1)
    assert exc.value.code == "survey_required"
    assert group.status == GroupStatus.PENDING and ctx.events.events == []


async def test_recommendations_pass_only_explicit_categories_and_approved_leaves(
    ctx: Context,
) -> None:
    ctx.interests.user_interests[1] = {10, 11, 12}
    ctx.surveys.questions = [
        Question(id=1, code="v3_directions", type=QuestionType.MULTI, is_active=True)
    ]
    ctx.surveys.options = [AnswerOption(id=1, question_id=1, category_interest_id=20)]
    ctx.surveys.answers = [UserAnswer(user_id=1, question_id=1, option_id=1)]
    group = await pending(ctx)
    group.status = GroupStatus.APPROVED
    ctx.groups.recommendation_rows = [group]
    rows = await ctx.service.recommendations(1, 7)
    assert ctx.groups.recommendation_args == (1, {11}, {20}, 7)
    assert [row.id for row in rows] == [group.id]


async def test_moderation_queue_role_check_and_pagination(ctx: Context) -> None:
    first = await pending(ctx)
    second = await pending(ctx, interest_id=20)
    third = await pending(ctx, interest_id=12)
    with pytest.raises(ForbiddenError):
        await ctx.service.moderation(ctx.users.items[1], GroupStatus.PENDING, 20, None)
    rows = await ctx.service.moderation(ctx.users.items[3], GroupStatus.PENDING, 1, third.id)
    assert [row.id for row in rows] == [second.id]
    assert first.status == GroupStatus.PENDING


@pytest.mark.parametrize("action", ["create", "approve", "join"])
async def test_membership_gate_precedes_group_and_user_locks(
    ctx: Context, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    # Account deletion takes this same gate before scanning affected groups.
    # Taking it first prevents a new group/member from escaping that scan.
    group = await pending(ctx)
    if action == "join":
        await ctx.service.approve(group.id, 3)
    ctx.groups.lock_order.clear()
    ctx.groups.gated_users.clear()
    original = ctx.users.get_by_id_for_update

    async def lock_user(user_id: int, *, no_key_update: bool = False) -> User | None:
        ctx.groups.lock_order.append("user")
        return await original(user_id, no_key_update=no_key_update)

    monkeypatch.setattr(ctx.users, "get_by_id_for_update", lock_user)
    if action == "create":
        await ctx.service.create_request(2, CreateGroup(name="Новый клуб", interest_id=20))
        assert ctx.groups.gated_users == {2}
    elif action == "approve":
        await ctx.service.approve(group.id, 3)
        assert ctx.groups.gated_users == {1, 3}
    else:
        await ctx.service.join(group.id, 2)
        assert ctx.groups.gated_users == {2}
    assert ctx.groups.lock_order[0] == "gate"
    assert "user" in ctx.groups.lock_order
    if action != "create":
        assert ctx.groups.lock_order.index("group") < ctx.groups.lock_order.index("user")
