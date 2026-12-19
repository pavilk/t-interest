from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import ColumnElement, case, delete, exists, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import ConflictError
from app.models import (
    Chat,
    ChatMember,
    Group,
    GroupAdditionalInterest,
    GroupChange,
    GroupMember,
    GroupMemberRole,
    GroupStatus,
    Interest,
    User,
)
from app.repositories.interfaces import GroupCardDetailsView


def additional_interest_matches(condition: ColumnElement[bool]) -> ColumnElement[bool]:
    return (
        select(GroupAdditionalInterest.group_id)
        .join(Interest, Interest.id == GroupAdditionalInterest.interest_id)
        .where(
            GroupAdditionalInterest.group_id == Group.id,
            Interest.is_approved,
            condition,
        )
        .correlate(Group)
        .exists()
    )


class SqlGroupRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_interests(self, interest_ids: Sequence[int]) -> None:
        for interest_id in sorted(set(interest_ids)):
            await self._session.execute(select(func.pg_advisory_xact_lock(7623002, interest_id)))

    async def list_members(
        self, group_id: int, limit: int, after_id: int
    ) -> Sequence[tuple[int, GroupMemberRole]]:
        rows = await self._session.execute(
            select(GroupMember.user_id, GroupMember.role)
            .join(User, User.id == GroupMember.user_id)
            .where(
                GroupMember.group_id == group_id,
                User.is_deleted.is_(False),
                GroupMember.user_id > after_id,
            )
            .order_by(GroupMember.user_id)
            .limit(limit)
        )
        return [(uid, role) for uid, role in rows]

    async def add_change(self, change: GroupChange) -> GroupChange:
        self._session.add(change)
        await self._session.flush()
        return change

    async def get_change(self, change_id: int) -> GroupChange | None:
        return await self._session.scalar(
            select(GroupChange)
            .where(GroupChange.id == change_id)
            .execution_options(populate_existing=True)
        )

    async def latest_change(self, group_id: int) -> GroupChange | None:
        return await self._session.scalar(
            select(GroupChange)
            .where(GroupChange.group_id == group_id)
            .order_by(GroupChange.id.desc())
            .limit(1)
        )

    async def pending_changes(self, limit: int, before_id: int | None) -> Sequence[GroupChange]:
        stmt = (
            select(GroupChange)
            .join(Group)
            .where(GroupChange.status == "pending", Group.status == GroupStatus.APPROVED)
        )
        if before_id is not None:
            stmt = stmt.where(GroupChange.id < before_id)
        return (
            await self._session.scalars(stmt.order_by(GroupChange.id.desc()).limit(limit))
        ).all()

    async def replace_interests(self, group_id: int, ids: Sequence[int]) -> None:
        await self._session.execute(
            delete(GroupAdditionalInterest).where(GroupAdditionalInterest.group_id == group_id)
        )
        if ids:
            await self.add_interests(group_id, ids)

    async def lock_membership_users(self, user_ids: Sequence[int]) -> None:
        # Account deletion takes this same transaction gate before scanning groups.
        for user_id in sorted(set(user_ids)):
            await self._session.execute(select(func.pg_advisory_xact_lock(7623001, user_id)))

    async def get(self, group_id: int, *, for_update: bool = False) -> Group | None:
        query = select(Group).where(Group.id == group_id)
        if for_update:
            query = query.with_for_update().execution_options(populate_existing=True)
        return await self._session.scalar(query)

    async def add(self, group: Group) -> Group:
        saved: Group | None = await self._session.scalar(
            insert(Group)
            .values(
                name=group.name,
                description=group.description or "",
                interest_id=group.interest_id,
                created_by=group.created_by,
                status=group.status or GroupStatus.PENDING,
                reject_reason=group.reject_reason,
            )
            .on_conflict_do_nothing(
                index_elements=[Group.interest_id],
                index_where=text("status IN ('pending', 'approved')"),
            )
            .returning(Group)
        )
        if saved is None:
            raise ConflictError(
                "group_exists_for_interest", "Для интереса уже есть активная группа"
            )
        return saved

    async def add_interests(self, group_id: int, interest_ids: Sequence[int]) -> None:
        await self._session.execute(
            insert(GroupAdditionalInterest),
            [{"group_id": group_id, "interest_id": interest_id} for interest_id in interest_ids],
        )

    async def get_active_by_interest(self, interest_id: int) -> Group | None:
        return await self._session.scalar(
            select(Group).where(
                Group.interest_id == interest_id,
                Group.status.in_([GroupStatus.PENDING, GroupStatus.APPROVED]),
            )
        )

    async def latest_request(self, interest_id: int) -> Group | None:
        return await self._session.scalar(
            select(Group).where(Group.interest_id == interest_id).order_by(Group.id.desc()).limit(1)
        )

    async def membership_user_ids(self, group_id: int) -> Sequence[int]:
        return (
            await self._session.scalars(
                select(GroupMember.user_id)
                .where(GroupMember.group_id == group_id)
                .union(select(ChatMember.user_id).join(Chat).where(Chat.group_id == group_id))
            )
        ).all()

    async def reconcile_approval_members(
        self, group_id: int, author_id: int, active_ids: Sequence[int]
    ) -> dict[int, datetime]:
        # Preserve existing group join times; chat-only legacy members inherit theirs.
        chat_times = {
            uid: joined
            for uid, joined in await self._session.execute(
                select(ChatMember.user_id, ChatMember.joined_at)
                .join(Chat)
                .where(Chat.group_id == group_id, ChatMember.user_id.in_(active_ids))
            )
        }
        for user_id in active_ids:
            values: dict[str, object] = {
                "group_id": group_id,
                "user_id": user_id,
                "role": GroupMemberRole.OWNER if user_id == author_id else GroupMemberRole.MEMBER,
            }
            if user_id in chat_times:
                values["joined_at"] = chat_times[user_id]
            await self._session.execute(
                insert(GroupMember)
                .values(**values)
                .on_conflict_do_update(
                    index_elements=[GroupMember.group_id, GroupMember.user_id],
                    set_={"role": values["role"]},
                )
            )
        return {
            uid: joined
            for uid, joined in await self._session.execute(
                select(GroupMember.user_id, GroupMember.joined_at).where(
                    GroupMember.group_id == group_id, GroupMember.user_id.in_(active_ids)
                )
            )
        }

    async def member(self, group_id: int, user_id: int) -> GroupMember | None:
        return await self._session.get(GroupMember, (group_id, user_id))

    async def add_member(self, group_id: int, user_id: int, role: GroupMemberRole) -> None:
        await self._session.execute(
            insert(GroupMember)
            .values(group_id=group_id, user_id=user_id, role=role)
            .on_conflict_do_nothing(index_elements=[GroupMember.group_id, GroupMember.user_id])
        )

    async def remove_member(self, group_id: int, user_id: int) -> None:
        await self._session.execute(
            delete(GroupMember).where(
                GroupMember.group_id == group_id, GroupMember.user_id == user_id
            )
        )

    async def has_owner(self, group_id: int) -> bool:
        return bool(
            await self._session.scalar(
                select(
                    exists().where(
                        GroupMember.group_id == group_id,
                        GroupMember.role == GroupMemberRole.OWNER,
                        GroupMember.user_id == User.id,
                        User.is_deleted.is_(False),
                    )
                )
            )
        )

    async def card_details(
        self, group_ids: Sequence[int], user_id: int
    ) -> dict[int, GroupCardDetailsView]:
        if not group_ids:
            return {}
        counts = (
            select(GroupMember.group_id, func.count().label("members_count"))
            .join(User, User.id == GroupMember.user_id)
            .where(GroupMember.group_id.in_(group_ids), User.is_deleted.is_(False))
            .group_by(GroupMember.group_id)
            .subquery()
        )
        membership = exists().where(
            GroupMember.group_id == Group.id, GroupMember.user_id == user_id
        )
        additional = aliased(Interest)
        role = (
            select(GroupMember.role)
            .where(GroupMember.group_id == Group.id, GroupMember.user_id == user_id)
            .scalar_subquery()
        )
        chat_id = select(Chat.id).where(Chat.group_id == Group.id).scalar_subquery()
        rows = await self._session.execute(
            select(
                Group,
                Interest,
                func.coalesce(counts.c.members_count, 0),
                membership,
                additional,
                role,
                chat_id,
            )
            .join(Interest, Interest.id == Group.interest_id)
            .outerjoin(GroupAdditionalInterest, GroupAdditionalInterest.group_id == Group.id)
            .outerjoin(additional, additional.id == GroupAdditionalInterest.interest_id)
            .outerjoin(counts, counts.c.group_id == Group.id)
            .where(Group.id.in_(group_ids))
            .order_by(additional.id)
            .execution_options(populate_existing=True)
        )
        details: dict[int, GroupCardDetailsView] = {}
        for published, interest, count, is_member, extra, my_role, chat in rows:
            card = details.setdefault(
                published.id,
                GroupCardDetailsView(
                    interest, count, is_member, my_role=my_role, chat_id=chat, published=published
                ),
            )
            if extra is not None:
                card.additional_interests.append(extra)
        return details

    async def count_members(self, group_id: int) -> int:
        return int(
            await self._session.scalar(
                select(func.count())
                .select_from(GroupMember)
                .join(User, User.id == GroupMember.user_id)
                .where(GroupMember.group_id == group_id, User.is_deleted.is_(False))
            )
            or 0
        )

    async def list_moderation(
        self, status: GroupStatus, limit: int, before_id: int | None
    ) -> Sequence[Group]:
        query = select(Group).where(Group.status == status)
        if before_id is not None:
            query = query.where(Group.id < before_id)
        return (await self._session.scalars(query.order_by(Group.id.desc()).limit(limit))).all()

    async def recommend(
        self, user_id: int, interest_ids: set[int], category_ids: set[int], limit: int
    ) -> Sequence[Group]:
        direct_ids = interest_ids | category_ids
        member = exists().where(GroupMember.group_id == Group.id, GroupMember.user_id == user_id)
        parent = aliased(Interest)
        approved_roots = (
            select(Interest.id)
            .where(Interest.is_approved, Interest.parent_id.is_(None))
            .correlate(None)
        )
        extra_valid = or_(Interest.parent_id.is_(None), Interest.parent_id.in_(approved_roots))
        exact = or_(
            Group.interest_id.in_(direct_ids),
            additional_interest_matches(extra_valid & Interest.id.in_(direct_ids)),
        )
        category = or_(
            Interest.parent_id.in_(category_ids),
            additional_interest_matches(extra_valid & Interest.parent_id.in_(category_ids)),
        )
        query = (
            select(Group)
            .join(Interest, Interest.id == Group.interest_id)
            .outerjoin(parent, parent.id == Interest.parent_id)
            .where(
                Group.status == GroupStatus.APPROVED,
                Interest.is_approved,
                or_(Interest.parent_id.is_(None), parent.is_approved),
                ~member,
                or_(exact, category),
            )
            .order_by(case((exact, 0), else_=1), Group.id)
            .limit(limit)
        )
        return (await self._session.scalars(query)).all()
